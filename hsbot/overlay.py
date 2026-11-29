"""输出层 —— 置顶悬浮窗(2026-11-29 四点定版布局) + 输出枢纽。

* OutputHub: watcher 每行输出的三路分发(控制台 / 会话记录文件 / overlay 队列),
  消息为 Msg 结构: 控制台收 ui 简洁版, 文件收 full 完整版。
  线程安全, 替代裸 print。
* OverlayWindow: tkinter 置顶窗, 需在主线程跑 mainloop
  (watcher 放后台线程, 经 Queue 传递)。炉石需以"无边框/窗口化"模式运行,
  独占全屏时覆盖窗不可见。窗口位置/大小自动记忆(data/overlay_state.json);
  信息按人物(我/对面)与事件类型分色(颜色表见 config.yaml overlay_colors)。
  布局(2026-11-29 用户四点定版, 整窗实底不透明):
    上区   = 信息面板: 第一行"血30|甲0 · 牌库40|剩31"(对手口径, 霍格膨胀
             不封顶, 常驻占位 空态—) + 规模/含复制注记小字; 原五格
             理论伤害/法力/回费/减费/法术费已整体下线(2026-11-29 用户
             追加令, KIND_STAT 机读字段仅取牌库/血甲相关键);
    中上部 = 推荐区(KIND_ADVICE 留牌建议 + KIND_STAT.plan 可斩/最优线
             +数据行, render.advice_rows/plan_rows 措辞, 推荐打法 top3 封顶,
             值常驻到局终; 2026-11-29 四点范围外, 零改动);
    侧栏   = 疑似卡组 tab 区(payload.candidates 相似度降序 ≤3, deck_code
             可复制 + 火石样式卡牌列表, 全程常驻) + 流派推荐区(advice_lines,
             "我方留牌窗口+前3回合"过后折叠成一行标题, 可展开);
    (底部日志展示区已随四点③移除 —— 控制台输出不受影响; 分色标签仍随
    Msg.tag 供会话文件/控制台使用。)
  侧栏 phase1(2026-11-28 T-3)在旧布局内"只加不改"的三区已按四点定版
  重排进本布局; 格式化纯函数归 sidebar_format.py, 设计/契约登记见
  docs/设计/2026-11-29-sidebar-phase1.md(霍格 30+/40+ 展示规则同 §3)。
"""
from __future__ import annotations

import json
import queue
import threading
import traceback
from dataclasses import dataclass
from pathlib import Path

from .persist import atomic_write_text
from .render import advice_rows, plan_rows, play_offer_rows
from .sidebar_format import (ADVICE_LINE_CAP, TAB_CANDIDATE_CAP, StylePhase,
                             advance_style_phase, candidate_tab_label,
                             card_rows, candidates_rows,
                             matchup_advice_rows, parse_turn, style_collapsed,
                             top_parts)

# 侧栏卡牌列表可视行数(②火石样式列表): 溢出走内部滚动, 窗口高度稳定
_DECK_LIST_LINES = 12

# 镂空底色(整窗唯一透明色; 取色远离全部前景/面板色, 防误镂) —— 日志展示区
# 已随 2026-11-29 四点③移除, 无面板再使用此色(=无镂空像素); 常量保留供
# _apply_opacity 沿用旧开关语义(overlay_log_transparent 只决定 alpha 取值)
_LOG_BG_MAGIC = "#010203"
_LOG_BG_FALLBACK = "#0d1117"   # 旧版日志底色(非镂空模式)
_ADVICE_PANEL_ROWS = 3         # 推荐区行数上限(用户: top3 打法)

# ---- Msg 协议常量(耦合#5: kind/tag 取值唯一在此, watcher/render/overlay 共用) ----
KIND_CHAIN = "chain"
KIND_SNAPSHOT = "snapshot"
KIND_GAME_END = "game_end"
KIND_NOTICE = "notice"          # 系统通知(新对局/监控会话)与未分类兜底
KIND_ERROR = "error"
KIND_ADVICE = "advice"          # 留牌建议(开局高亮; data=advice 机读字段)
KIND_STAT = "stat"              # 上部信息区(第一行 血|甲·牌库|剩, 整体替换)
KIND_MATCHUP = "matchup_advice"  # 侧栏区(疑似卡组 tab+流派推荐, T-3 消费
                                 # 契约 2026-11-29: payload={candidates:
                                 # [≤3, 各含 archetype/similarity/deck_code/
                                 # decklist/seen_ids], opponent_class,
                                 # inflated_hint, advice_lines}, 见设计
                                 # 文档 §1②④; 生产侧=识别施工员的 render
                                 # 事件, 本文件只消费)
TAG_MY = "my"
TAG_OPP = "opp"
TAG_UNKNOWN = "unknown"

# 信息分色默认表(可被 config.yaml 的 overlay_colors 覆盖)
_DEFAULT_COLORS = {
    "my": "#b8e6a0",       # 我方动作
    "opp": "#ffa477",      # 对面动作
    "unknown": "#9aa4ad",  # 未知方([T·?])
    "header": "#7ec8ff",   # 回合标题
    "snapshot": "#ffd479", # 快照
    "game_end": "#7ec8ff", # 终局
    "notice": "#8fb7d4",   # 系统通知(新对局/监控会话)
    "error": "#ff6b6b",    # 错误
    "advice": "#ffd700",   # 留牌建议/可斩线(推荐区主行高亮)
    "stat": "#e6edf3",     # 上部信息区数值
    "stat_panel": "#161d2b",  # 上/中上部面板底色(实底不透明)
    "stat_dim": "#7d8590",    # 面板标签/细节小字
    "stat_sep": "#2b3646",    # 面板分隔线
    "cost_badge": "#2d6da3",  # 火石样式费用徽标芯片底色(蓝)
    "legend": "#d4a017",      # 传说★金色
}


@dataclass
class Msg:
    """业务输出消息: ui 版进控制台/悬浮窗, full 版进会话 .log 文件。

    tag = 显示样式标签(my/opp/unknown/header/...), 由产生方显式给出;
    悬浮窗不再从行文本反推 —— render 格式变化不影响分色。
    data = 机读字段(可选): KIND_STAT 携带 render.stat_fields, KIND_ADVICE
    携带留牌建议事实 dict —— 上两区分格/推荐区直接渲染; 缺省时回退原文。"""

    kind: str                  # chain / snapshot / game_end / notice
    ui: str
    full: str = ""             # 缺省 = ui
    tag: str = ""              # 显示样式标签(缺省按 kind/文本兜底分类)
    data: dict | None = None   # 机读字段(KIND_STAT: stat_fields / KIND_ADVICE: advice)

    def __post_init__(self) -> None:
        if not self.full:
            self.full = self.ui


class _StatPanel:
    """上区顶栏(2026-11-29 视觉返工 v3, 火石图标版): 图标+数值部件行
    (hp/armor/deck, PNG 资产 hsbot/assets/icons/ — scripts/gen_ui_icons.py
    生成; 缺资产时图标格留空, 数值照显优雅降级), 部件文本 =
    sidebar_format.top_parts 纯函数, 分段数据到了才显示(无占位符);
    空态 = 小字"等待对局开始…"。原五格已整体下线(用户追加令); 规模/含
    复制注记行已下线(用户"不要疑似什么什么"定稿); 无机读字段的原生文本
    兜底行(set_raw)保留。"""

    _IDLE_TEXT = "等待对局开始…"
    _PARTS = ("hp", "armor", "deck")     # 图标部件(assets/icons/<k>.png)

    def __init__(self, tk, parent, colors: dict, font_size: int) -> None:
        self._colors = colors
        bg = colors["stat_panel"]
        cjk = "Microsoft YaHei UI"
        self._font_v = (cjk, font_size + 1, "bold")   # 数值
        self._font_idle = (cjk, font_size - 1)        # 空态小字
        self._font_l = (cjk, font_size - 2)           # "剩 X" 标签
        frame = tk.Frame(parent, bg=bg)
        frame.pack(side="top", fill="x")
        self._frame = frame
        self._idle = tk.Label(frame, text=self._IDLE_TEXT, bg=bg,
                              fg=colors["stat_dim"], font=self._font_idle,
                              anchor="w")
        self._idle.grid(row=0, column=0, sticky="we", padx=8, pady=(6, 0))
        # 图标部件行(空态隐藏): ❤40 +盾0 · 牌库40 剩37
        self._icons: dict[str, tk.PhotoImage] = {}
        self._load_icons(tk, parent)
        top = tk.Frame(frame, bg=bg)
        top.grid(row=0, column=0, sticky="w", padx=6, pady=(3, 0))
        self._top = top
        self._cells: dict[str, tuple] = {}
        for col, key in enumerate(self._PARTS):
            cell = tk.Frame(top, bg=bg)
            cell.grid(row=0, column=col, padx=(8 if col else 0, 0))
            ic = tk.Label(cell, bg=bg)
            ic.pack(side="left")
            val = tk.Label(cell, text="", bg=bg, fg=colors["stat"],
                           font=self._font_v)
            val.pack(side="left")
            self._cells[key] = (cell, ic, val)
        self._sep = tk.Label(top, text="·", bg=bg, fg=colors["stat_dim"],
                             font=self._font_l)
        self._sep.grid(row=0, column=3, padx=2)
        self._left = tk.Label(top, text="", bg=bg, fg=colors["stat_dim"],
                              font=self._font_l, anchor="w")
        self._left.grid(row=0, column=4, padx=(0, 4))
        self._show_idle()
        frame.bind("<Configure>", self._rewrap)
        self._raw = tk.Label(frame, text="", bg=bg, fg=colors["stat"],
                             font=("Consolas", font_size), justify="left",
                             anchor="w")
        self._raw.grid(row=2, column=0, sticky="we", padx=8, pady=(0, 4))
        self._raw.grid_remove()                    # 兜底行: 默认隐藏

    def _load_icons(self, tk, parent) -> None:
        """assets/icons/<k>.png → PhotoImage(引用存 self._icons 防 GC);
        缺文件/解码失败 → 对应图标格留空(数值照显, 优雅降级不致命)。"""
        root = Path(__file__).resolve().parent / "assets" / "icons"
        for key in self._PARTS:
            p = root / f"{key}.png"
            if not p.is_file():
                continue
            try:
                self._icons[key] = tk.PhotoImage(file=str(p), master=parent)
            except Exception:  # noqa: BLE001  资产坏损不致命
                continue

    def _rewrap(self, _event=None) -> None:
        pass                                       # 部件行单行不折行(预留)

    def _show_idle(self) -> None:
        """空态: 部件行隐藏, 等待小字显示。"""
        self._idle.grid()
        self._top.grid_remove()

    def update(self, f: dict) -> None:
        """机读字段 → 顶栏部件。每次全量覆写, 无残留状态; 牌库/剩余数字
        原样不封顶(霍格膨胀 40+/剩42 照显)。"""
        parts = top_parts(f.get("enemy_hp"), f.get("enemy_armor"),
                          f.get("opp_deck_total"), f.get("opp_deck_left"))
        if not parts:
            self._show_idle()
        else:
            self._idle.grid_remove()
            self._top.grid()
        for key, (cell, ic, val) in self._cells.items():
            if key in parts:
                if key in self._icons:
                    ic.configure(image=self._icons[key])
                val.configure(text=parts[key])
                cell.grid()
            else:
                cell.grid_remove()
        if "hp" in parts and "deck" in parts:
            self._sep.grid()
        else:
            self._sep.grid_remove()
        self._left.configure(text=parts.get("left", ""))
        if "left" in parts:
            self._left.grid()
        else:
            self._left.grid_remove()
        self._raw.grid_remove()

    def reset(self) -> None:
        """局终重置: 顶栏回等待态(新局规模/含复制重新取证)。"""
        self._show_idle()
        self._raw.grid_remove()

    def set_raw(self, text: str) -> None:
        """无机读字段的原生文本兜底(旧消息形态)。"""
        self._raw.configure(text=text)
        self._raw.grid()


class _AdvicePanel:
    """中上部推荐区(三区布局中上部): 推荐打法 top3 行, 实底不透明。

    行来源全部是机读事实, 措辞归 render(悬浮窗不二次格式化):
      * KIND_STAT.plan → render.plan_rows(可斩/最优线首行 + 支撑数据行);
      * KIND_ADVICE.data(kind="play_offer") → render.play_offer_rows
        (出牌建议主行 + 语料/版本证据行, T2);
      * KIND_ADVICE.data(其余=留牌建议) → render.advice_rows
        (留牌主行 + 胜率证据行)。
    行集按 线行 > play_offer 行 > 留牌行 > 数据行 优先级封顶
    _ADVICE_PANEL_ROWS(用户: top3)。定版依据(2026-09-14 T2): 线行是确定性
    引擎(可证明、当拍可执行)必须居首; play_offer 主行是本回合的统计最优,
    时效以回合为限, 优先于早已过期的开局留牌行(留牌只服务 T1, 之后是陈旧
    事实); 数据行是支撑小字, 恒殿后 —— 恰好 top3 = 线行/play/留牌。
    常驻语义(2026-09-14 用户实测反馈: 中局推荐区别空着): 线行/play 行/
    数据行值驻留 —— plan=None / play 空更新的更新不出新行也不清旧值, 持续
    显示到被新事实替换或局终重置(留牌建议同理, 不闪烁);
    诚实口径: 没算出过线/建议时本来就空, 绝不编造。"""

    _TONE_FG = {"advice": "advice", "dim": "stat_dim"}   # 色调 → 颜色表键

    def __init__(self, tk, parent, colors: dict, font_size: int) -> None:
        self._colors = colors
        bg = colors["stat_panel"]
        cjk = "Microsoft YaHei UI"
        frame = tk.Frame(parent, bg=bg)
        frame.pack(side="top", fill="x")
        self._frame = frame
        tk.Frame(frame, height=1, bg=colors["stat_sep"]).pack(fill="x")
        tk.Label(frame, text="推荐打法", bg=bg, fg=colors["stat_dim"],
                 font=(cjk, font_size - 2), anchor="w") \
            .pack(fill="x", padx=8, pady=(2, 0))
        self._plan_rows: list[tuple[str, str]] = []
        self._play: list[tuple[str, str]] = []
        self._advice: list[tuple[str, str]] = []
        self._labels = [tk.Label(frame, text="", bg=bg, fg=colors["stat_dim"],
                                 font=(cjk, font_size - 1), justify="left",
                                 anchor="w")
                        for _ in range(_ADVICE_PANEL_ROWS)]
        frame.bind("<Configure>", self._rewrap)

    def _rewrap(self, _event=None) -> None:
        w = max(60, self._frame.winfo_width() - 20)
        for lab in self._labels:
            lab.configure(wraplength=w)

    def set_plan(self, rows: list[tuple[str, str]]) -> None:
        """线行+数据行(plan_rows 产物: (文本, 色调) 列表); 空行集 = 本次
        更新未携带 plan(对手回合/未解析/无手牌) → 值驻留, 不清旧行。"""
        if rows:
            self._plan_rows = list(rows)
            self._render()

    def set_play(self, rows: list[tuple[str, str]]) -> None:
        """出牌建议行(play_offer_rows 产物); 空行集 = 本次更新未携带建议
        (无模型/门槛未达/无候选) → 值驻留, 不清旧行。"""
        if rows:
            self._play = list(rows)
            self._render()

    def set_advice(self, rows: list[tuple[str, str]]) -> None:
        """留牌建议行(advice_rows 产物: (文本, 色调) 列表)。"""
        self._advice = list(rows or [])
        self._render()

    def reset(self) -> None:
        """局终重置: 清空全部推荐行。"""
        self._plan_rows = []
        self._play = []
        self._advice = []
        self._render()

    def _render(self) -> None:
        # 截断优先级(T2 定版): 线行 > play_offer 主行 > 留牌行 > 数据行
        # (play 证据行与 plan 数据行同为 dim 支撑行, 恒在主行之后让位);
        # _labels 恰为 _ADVICE_PANEL_ROWS 个, 超出的行自然不渲染(封顶三行内)
        rows = (self._plan_rows[:1] + self._play[:1] + self._advice
                + self._play[1:] + self._plan_rows[1:])
        for i, lab in enumerate(self._labels):
            if i < len(rows):
                text, tone = rows[i]
                lab.configure(text=text,
                              fg=self._colors[self._TONE_FG.get(tone, "stat")])
                lab.pack(fill="x", padx=8, pady=1)
            else:
                lab.configure(text="")    # 隐藏行一并清文本, 无残留措辞
                lab.pack_forget()


class _SidebarPanel:
    """侧栏(2026-11-29 四点定版②④, 由 phase1 三区改造), pack 于推荐区
    之后(日志区已移除, 见 docs/设计/2026-11-29-sidebar-phase1.md):

      * 疑似卡组区(②, 全程常驻): kind='matchup_advice' payload.candidates
        按 similarity 降序 tab 分页(≤TAB_CANDIDATE_CAP); 每 tab = tab 标签
        "流派名 匹配度%" + deck_code 行(点击复制剪贴板) + 火石样式卡牌列表
        (Text 滚动, _DECK_LIST_LINES 可视行): 费用徽标+卡名+数量, 传说★,
        已见牌✓置灰, sideboard 附注。
      * 流派推荐区(④, =2026-11-28 终态"推荐打法区"): 仅 advice_lines 行;
        "流派阶段"(我方留牌窗口+前3回合, 观测=parse_turn 回合号,
        STYLE_PHASE_TURNS 见 sidebar_format 顶部注)过后折叠成一行标题
        "流派推荐 ▸", 点击展开/收起("▾"); 对手卡组区不折叠。

    中上部推荐区(可斩/出牌/留牌, _AdvicePanel)不在四点范围, 零改动。
    数据与措辞边界: candidates/advice_lines 是 payload 契约字段, 归一化/
    排序/卡牌行格式化全在 sidebar_format 纯函数(本类只存状态写控件);
    opponent_class/inflated_hint 不消费(bool 不出行, 沿第1轮审计口径);
    每事件全量覆写(最新事实), 载荷无 candidates → 区清空(诚实);
    局终 reset 清空(含回合观测/手动展开/复制回执, 新局重新取证)。
    布局契约(2026-11-29 用户定稿): 全 grid 固定行序 —— 区内控件曾用
    pack, 隐藏/恢复后 pack 顺序错位(实测 流派标题跑到 tab 上方), grid
    _remove/grid 恒保原位。deck_code 不展示原文(火石式紧凑): "复制代码"
    点击行, 代码存 _code_val。"""

    _TONE_FG = {"advice": "advice", "dim": "stat_dim",
                "stat": "stat"}   # 色调 → 颜色表键

    def __init__(self, tk, parent, colors: dict, font_size: int) -> None:
        self._colors = colors
        bg = colors["stat_panel"]
        cjk = "Microsoft YaHei UI"
        f_head = (cjk, font_size - 2)              # 区头/注记小字
        f_val = (cjk, font_size - 1)               # 内容行(沿推荐区行字号)
        frame = tk.Frame(parent, bg=bg)
        frame.pack(side="top", fill="x")
        self._frame = frame
        tk.Frame(frame, height=1, bg=colors["stat_sep"]).grid(
            row=0, column=0, sticky="we")
        self._phase = StylePhase()
        self._candidates: list[dict] = []
        self._selected = 0
        self._user_toggle: bool | None = None      # 手动展开覆盖(见④)
        self._style_rows: list[tuple[str, str]] = []
        self._code_val = ""                        # 当前候选 deck_code(不展示)

        # ---- 区② 对手卡组(全程常驻) ----
        tk.Label(frame, text="对手卡组", bg=bg, fg=colors["stat_dim"],
                 font=f_head, anchor="w").grid(row=1, column=0, sticky="we",
                                               padx=8, pady=(3, 0))
        tabs = tk.Frame(frame, bg=bg)
        tabs.grid(row=2, column=0, sticky="we", padx=8)
        self._tabs_frame = tabs
        self._tab_labels = [tk.Label(tabs, text="", bg=bg,
                                     fg=colors["stat_dim"], font=f_val,
                                     padx=4, cursor="hand2")
                            for _ in range(TAB_CANDIDATE_CAP)]
        for i, lab in enumerate(self._tab_labels):
            lab.pack(side="left")
            lab.bind("<Button-1>", lambda _e, i=i: self.select_tab(i))
        self._code = tk.Label(frame, text="", bg=bg, fg=colors["stat_dim"],
                              font=f_val, anchor="w", cursor="hand2")
        self._code.grid(row=3, column=0, sticky="we", padx=8)
        self._code.bind("<Button-1>", self._copy_code)
        self._copy_status = tk.Label(frame, text="", bg=bg,
                                     fg=colors["stat_dim"], font=f_head,
                                     anchor="w")
        self._copy_status.grid(row=4, column=0, sticky="we", padx=8)
        body = tk.Frame(frame, bg=bg)
        body.grid(row=5, column=0, sticky="we", padx=8, pady=(0, 2))
        self._body = body
        self._list_txt = tk.Text(body, height=_DECK_LIST_LINES, wrap="char",
                                 bg=bg, fg=colors["stat"], relief="flat",
                                 borderwidth=0, highlightthickness=0,
                                 font=f_val, state="disabled",
                                 insertbackground=colors["stat"],
                                 selectbackground="#264f78")
        # 火石样式 v2 分段配色(2026-11-29 视觉返工): cost=蓝底白字费用芯片,
        # legend=金★, name/count=正文/dim, seen=已见置灰, sb=备牌注记
        self._list_txt.tag_configure("cost", foreground="#ffffff",
                                     background=colors.get("cost_badge",
                                                           "#2d6da3"))
        self._list_txt.tag_configure("name", foreground=colors["stat"])
        self._list_txt.tag_configure("legend", foreground=colors.get(
            "legend", "#d4a017"))
        self._list_txt.tag_configure("count", foreground=colors["stat_dim"])
        self._list_txt.tag_configure("seen", foreground=colors["stat_dim"])
        self._list_txt.tag_configure("sb", foreground=colors["stat_dim"])
        try:                               # 滚动条融入面板底色(拇指仍可见)
            sb = tk.Scrollbar(body, command=self._list_txt.yview, bg=bg,
                              troughcolor=bg, activebackground="#30363d")
        except Exception:  # noqa: BLE001  选项不受支持: 朴素滚动条
            sb = tk.Scrollbar(body, command=self._list_txt.yview)
        self._list_txt.configure(yscrollcommand=sb.set)
        self._list_txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self._set_suspect_visible(False)           # 空态塌缩(视觉返工)

        # ---- 区④ 流派推荐(可折叠) ----
        self._style_title = tk.Label(frame, text="流派推荐 ▾", bg=bg,
                                     fg=colors["stat_dim"], font=f_head,
                                     anchor="w", cursor="hand2")
        self._style_title.grid(row=6, column=0, sticky="we", padx=8,
                               pady=(3, 0))
        self._style_title.bind("<Button-1>", self._toggle_style)
        self._style_labels = []
        for i in range(ADVICE_LINE_CAP):
            lab = tk.Label(frame, text="", bg=bg, fg=colors["stat"],
                           font=f_val, justify="left", anchor="w")
            lab.grid(row=7 + i, column=0, sticky="we", padx=8, pady=1)
            self._style_labels.append(lab)
        frame.bind("<Configure>", self._rewrap)

    def _rewrap(self, _event=None) -> None:
        w = max(60, self._frame.winfo_width() - 20)
        for lab in self._style_labels:
            lab.configure(wraplength=w)

    # ---- 区② 对手卡组: 候选 tab + 代码复制 + 卡牌列表 ----
    def update_matchup(self, payload: dict) -> None:
        """②④: kind='matchup_advice' 载荷 → 候选 tab + 流派行, 每事件
        全量覆写(最新事实); 选中序号夹取到合法范围(候选收敛时不错位);
        复制回执随之复位(旧 code 已失效); 载荷无候选/行 → 区清空(诚实)。"""
        self._candidates = candidates_rows(payload)
        if self._selected >= len(self._candidates):
            self._selected = 0
        self._copy_status.configure(text="")
        self._style_rows = matchup_advice_rows(payload)
        self._render_tabs()
        self._render_body()
        self._set_suspect_visible(bool(self._candidates))
        self._render_style()

    def _render_tabs(self) -> None:
        """②tab 芯片(火石样式 v3): 选中=亮蓝底白字, 未选=暗底灰字。"""
        for i, lab in enumerate(self._tab_labels):
            if i < len(self._candidates):
                sel = i == self._selected
                lab.configure(
                    text=candidate_tab_label(self._candidates[i]),
                    bg=self._colors.get("cost_badge", "#2d6da3") if sel
                    else self._colors["stat_sep"],
                    fg="#ffffff" if sel else self._colors["stat_dim"])
                lab.pack(side="left", padx=(0, 4), pady=1,
                         ipadx=5, ipady=1)
            else:
                lab.configure(text="")
                lab.pack_forget()

    def _render_body(self) -> None:
        """当前选中候选 → "复制代码"行(deck_code 存 _code_val 不展示原文,
        火石式紧凑 2026-11-29 用户定稿) + 卡牌列表(card_rows 分段纯函数,
        本端按 tag 上色); 无候选 → 双清(宁缺勿错)。"""
        cand = self._candidates[self._selected] if self._candidates else None
        code = (cand or {}).get("deck_code") or ""
        self._code_val = code
        self._code.configure(text="复制代码" if code else "",
                             cursor="hand2" if code else "arrow")
        rows = card_rows((cand or {}).get("decklist"),
                         (cand or {}).get("seen_ids")) if cand else []
        txt = self._list_txt
        txt.configure(state="normal")
        txt.delete("1.0", "end")
        for i, row in enumerate(rows):
            for text, tag in row:
                txt.insert("end", text, tag)
            if i < len(rows) - 1:                # 末行不补换行: tk 自带结尾符
                txt.insert("end", "\n")
        txt.configure(state="disabled")

    def _set_suspect_visible(self, on: bool) -> None:
        """②空态塌缩(2026-11-29 视觉返工): 无候选 → tab/代码/卡表整体
        隐藏(区头"对手卡组"保留, 不留大段空白); 有候选 → 恢复(grid 固定
        行序恒不错位)。复制回执仅在有候选且回执非空时显示。"""
        for w in (self._tabs_frame, self._code, self._body):
            if on:
                w.grid()
            else:
                w.grid_remove()
        receipt = self._copy_status
        if on and receipt.cget("text"):
            receipt.grid()
        else:
            receipt.grid_remove()

    def select_tab(self, i: int) -> None:
        """点击第 i 个 tab: 选中并重渲染 tab 行/体(序号非法忽略); 复制
        回执复位(换候选即失效)。"""
        if not 0 <= i < len(self._candidates) or i == self._selected:
            return
        self._selected = i
        self._copy_status.configure(text="")
        self._render_tabs()
        self._render_body()

    def _copy_code(self, _event=None) -> None:
        """②deck_code 可复制: 点击 → 剪贴板, dim 小字回执"已复制 ✓"
        (不弹窗不抢前台); 无 code 时不动作。"""
        if not self._code_val:
            return
        self._frame.clipboard_clear()
        self._frame.clipboard_append(self._code_val)
        self._copy_status.configure(text="已复制 ✓")
        self._copy_status.grid()

    # ---- 区④ 流派推荐: 折叠态渲染 + 回合观测 ----
    def _render_style(self) -> None:
        """④: 折叠 = 只剩标题"流派推荐 ▸", 展开 = 标题"▾"+advice 行。
        手动覆盖优先于默认折叠态(用户点开后不再被后续回合自动收起)。"""
        collapsed = (self._user_toggle if self._user_toggle is not None
                     else style_collapsed(self._phase))
        self._style_title.configure(text="流派推荐 ▸" if collapsed
                                    else "流派推荐 ▾")
        for i, lab in enumerate(self._style_labels):
            if not collapsed and i < len(self._style_rows):
                text, tone = self._style_rows[i]
                lab.configure(text=text,
                              fg=self._colors[self._TONE_FG.get(tone,
                                                                "stat")])
                lab.grid()
            else:
                lab.configure(text="")
                lab.grid_remove()

    def _toggle_style(self, _event=None) -> None:
        """点击标题展开/收起: 记录手动覆盖(布尔), 覆盖默认折叠态。"""
        collapsed = (self._user_toggle if self._user_toggle is not None
                     else style_collapsed(self._phase))
        self._user_toggle = not collapsed
        self._render_style()

    def observe_line(self, text: str) -> None:
        """④回合观测: 每条 poll 行喂 parse_turn 纯文本解析; 回合号推进
        (只增不减)且首次越过 STYLE_PHASE_TURNS 时清除手动覆盖并折叠
        (新折叠触发点压过旧手动展开, 此后用户仍可再点开)。"""
        t = parse_turn(text)
        if t is None:
            return
        prev = self._phase
        self._phase = advance_style_phase(prev, t)
        if not style_collapsed(prev) and style_collapsed(self._phase):
            self._user_toggle = None
            self._render_style()

    def reset(self) -> None:
        """局终重置: 候选/流派行/复制回执/回合观测/手动展开全部归零
        (新局重新取证; 流派区回默认展开态 = 留牌窗口+前3回合)。"""
        self._phase = StylePhase()
        self._user_toggle = None
        self._style_rows = []
        self._candidates = []
        self._selected = 0
        self._copy_status.configure(text="")
        self._render_tabs()
        self._render_body()
        self._set_suspect_visible(False)
        self._render_style()


class OutputHub:
    """可调用对象: watcher 每行输出走这里。"""

    def __init__(self, console: bool = True, to_overlay: bool = False) -> None:
        self.console = console
        self.q: queue.Queue | None = queue.Queue() if to_overlay else None
        self._file: Path | None = None
        self._lock = threading.Lock()

    def set_file(self, path: str | Path | None) -> None:
        with self._lock:
            self._file = Path(path) if path else None

    def __call__(self, msg: Msg) -> None:
        with self._lock:
            if self._file is not None:
                try:
                    with self._file.open("a", encoding="utf-8") as fp:
                        fp.write(msg.full + "\n")
                except OSError:
                    pass
        if self.q is not None:
            self.q.put((msg.kind, msg.ui, msg.tag, msg.data))
        if self.console:
            print(msg.ui)


class OverlayWindow:
    def __init__(self, cfg, q: queue.Queue) -> None:
        import tkinter as tk
        self._tk = tk
        self.cfg = cfg
        self.q = q
        self._colors = {**_DEFAULT_COLORS,
                        **(getattr(cfg, "overlay_colors", None) or {})}
        self._state_path = Path(cfg.data_dir) / "overlay_state.json"
        self.root = None
        self._save_job = None
        self._last_geom = None

    # ---------- 窗口位置/大小记忆 ----------
    def _load_state(self) -> dict:
        try:
            return json.loads(self._state_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001  缺文件/坏 JSON: 用默认几何
            return {}

    def _save_state(self) -> None:
        if not self._last_geom:
            return
        try:
            atomic_write_text(self._state_path,
                              json.dumps({"geometry": self._last_geom},
                                         ensure_ascii=False))
        except OSError:
            pass

    def _on_configure(self, event) -> None:
        if self.root is None or event.widget is not self.root:
            return
        geom = self.root.geometry()
        if geom and geom != self._last_geom:
            self._last_geom = geom
            if self._save_job:
                try:
                    self.root.after_cancel(self._save_job)
                except Exception:  # noqa: BLE001
                    pass
            self._save_job = self.root.after(800, self._save_state)  # 防抖

    # ---------- 不透明/半透明模式 ----------
    def _apply_opacity(self, root) -> str:
        """整窗实底(2026-11-29 四点③ 日志展示区已移除, 全窗皆面板):
        沿用旧开关语义 —— overlay_log_transparent=true → alpha=1.0 全不透明
        (并设 transparentcolor 镂空色; 已无面板使用该色 = 无镂空像素,
        保留调用是为开关行为与回退路径零改动); false → 整窗 overlay_alpha
        半透明(旧行为)。返回值仅旧签名兼容(无人消费)。"""
        log_bg = _LOG_BG_FALLBACK
        if bool(getattr(self.cfg, "overlay_log_transparent", True)):
            try:
                root.attributes("-transparentcolor", _LOG_BG_MAGIC)
                log_bg = _LOG_BG_MAGIC
            except Exception:  # noqa: BLE001  非 Windows/老 tk: 回退
                pass
        alpha = 1.0 if log_bg == _LOG_BG_MAGIC else float(self.cfg.overlay_alpha)
        try:
            root.attributes("-alpha", alpha)
        except Exception:  # noqa: BLE001  部分平台不支持透明
            pass
        return log_bg

    def run(self) -> None:
        tk = self._tk
        root = tk.Tk()
        self.root = root
        root.title("hsbot")
        if self.cfg.overlay_topmost:
            # 置顶只应真实运行开启; 测试/回放关掉, 不抢机器前台
            root.attributes("-topmost", True)
        self._apply_opacity(root)
        # 底色实底(③: 原日志区占位不再存在, 面板外空隙与面板同色)
        root.configure(bg=self._colors["stat_panel"])
        state = self._load_state()
        root.geometry(state.get("geometry") or self.cfg.overlay_geometry)
        if self.cfg.overlay_borderless:
            root.overrideredirect(True)
        root.bind("<Configure>", self._on_configure)

        self._panel = _StatPanel(tk, root, self._colors,
                                 self.cfg.overlay_font_size)
        self._advice = _AdvicePanel(tk, root, self._colors,
                                    self.cfg.overlay_font_size)
        self._sidebar = _SidebarPanel(tk, root, self._colors,
                                      self.cfg.overlay_font_size)

        def poll() -> None:
            try:
                items = []
                while len(items) < 400:
                    try:
                        items.append(self.q.get_nowait())
                    except queue.Empty:
                        break
                for item in items:
                    try:
                        kind, text = item[0], item[1]
                        data = item[3] if len(item) > 3 else None
                        if kind == KIND_STAT:      # 上区: 整体替换,
                            if data:               # 线行+数据行进推荐区
                                self._panel.update(data)
                                self._advice.set_plan(plan_rows(data))
                            else:                  # 旧形态无机读字段
                                self._panel.set_raw(text)
                            continue
                        if kind == KIND_ADVICE and data:
                            # 推荐区: 机读字段驱动, 按 data.kind 分流
                            # (play_offer=出牌建议; 其余=留牌建议)
                            if data.get("kind") == "play_offer":
                                self._advice.set_play(
                                    play_offer_rows(data))
                            else:
                                self._advice.set_advice(
                                    advice_rows(data))
                        if kind == KIND_MATCHUP and data:
                            # 侧栏②④(疑似卡组 tab + 流派行, T-3 消费契约
                            # 2026-11-29, 见设计文档 §1)
                            self._sidebar.update_matchup(data)
                        if kind == KIND_GAME_END:
                            # 局终(打完一局): 重置各区; 日志展示区已移除(③),
                            # 终局行仅走控制台/会话文件(OutputHub)
                            self._panel.reset()
                            self._advice.reset()
                            self._sidebar.reset()
                        # ④回合观测: 每行喂侧栏纯文本解析(只认 "[Tn·"/"(Tn)"
                        # 形态; 非回合行原样透传 parse_turn → None 不动状态)
                        self._sidebar.observe_line(text)
                    except Exception:  # noqa: BLE001  单条坏消息只丢自己,
                        traceback.print_exc()     # 不拖累同批其余行(2026-09-14)
            except Exception:  # noqa: BLE001  单次刷新失败不让 120ms 刷新链断掉
                traceback.print_exc()
            finally:
                try:
                    root.after(120, poll)
                except Exception:  # noqa: BLE001  窗口已销毁: 刷新链自然终止
                    pass

        poll()
        try:
            root.mainloop()
        except Exception:  # noqa: BLE001  mainloop 抛异常=窗口异常退出, 打全堆栈便于排查
            traceback.print_exc()
            print("! 悬浮窗主循环异常退出(堆栈见上), 监控随之停止。")
        finally:
            self._save_state()
