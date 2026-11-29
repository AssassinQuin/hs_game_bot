"""侧栏格式化纯函数 —— tk 无关、全可测(2026-11-28 T-3 phase1;
2026-11-29 四点定版 phase2 重写, 设计见 docs/设计/2026-11-29-sidebar-phase1.md)。

职责边界(分层纪律): 本模块只做 数值/布局格式化 与 状态推进;
matchup 载荷里的 advice_lines 是 payload 契约字段(产地 = 推理层
deckmatch), 逐字透传不二次措辞(结论词归生产方)。overlay 的
_StatPanel/_SidebarPanel 只做: 存状态 → 调纯函数 → 写控件。

四点定版阈值/上限(任务书④要求写在格式化模块顶部, 不动 consts.py
—— 并行领地; 依据逐条随常量注明)。

霍格上游约束(战士 JAIL_384): 对战开始复制套牌所有其他传说牌 → 对手牌库
计数可超 30/40。展示规则(2026-11-29 用户令简化):
  * 原始活数字不封顶: 总数/剩余照实显示, 绝不 clamp;
  * 规模/含复制注记行已整体下线(用户"不要疑似什么什么"定稿)——检测
    逻辑保留在生产侧 deckmatch(inflated_hint 机读字段), UI 不再文字
    注释; 规模证据可从顶栏"牌库 40"直接读出。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# ---- 2026-11-29 四点定版阈值/上限(依据=任务书原文, 见各常量注) ----
STYLE_PHASE_TURNS = 3   # ④ 流派阶段=我方留牌窗口+前3回合 → 观测到回合号
                        # >3(即 T4 起)折叠; 留牌窗口无独立机读信号, 回合号
                        # 未出现(T1 前)恒展开, 语义等价。
TAB_CANDIDATE_CAP = 3   # ② tab 分页最多 3 个候选。
ADVICE_LINE_CAP = 3     # ④ 流派信息行上限(沿 phase1 top3 用户定版)。

_TURN_CHAIN_RE = re.compile(r"^\[T(\d+)·")   # 链路行 "[T3·我] ..."
_TURN_HEADER_RE = re.compile(r"\(T(\d+)\)")  # 回合开始标题 "... (T3) ────"


@dataclass(frozen=True)
class StylePhase:
    """流派阶段折叠状态(④, 局作用域, game_end 重置; 纯值对象)。
    max_turn = 已观测到的最大回合号; None = 留牌窗口/未观测到回合号。"""

    max_turn: int | None = None


# ================= 状态推进: 流派阶段 =================

def advance_style_phase(prev: StylePhase, turn: int | None) -> StylePhase:
    """一条 poll 行解析出的回合号 → 下一状态(纯函数); None(非回合行)
    不动状态; 回合号只增不减(乱序/重放行不回退)。"""
    if turn is None:
        return prev
    t = turn if prev.max_turn is None else max(prev.max_turn, turn)
    return StylePhase(t)


def style_collapsed(phase: StylePhase) -> bool:
    """④默认折叠态: 回合号越过 STYLE_PHASE_TURNS(T4 起) → 折叠;
    留牌窗口/前3回合(含未观测到回合号) → 展开。手动展开覆盖在面板侧
    (_SidebarPanel._user_toggle), 本函数只回答"默认态"。"""
    return phase.max_turn is not None and phase.max_turn > STYLE_PHASE_TURNS


# ================= 顶栏部件(①, 火石图标版) =================

def top_parts(enemy_hp, enemy_armor, opp_deck_total, opp_deck_left) -> dict[str, str]:
    """顶栏部件(2026-11-29 视觉返工 v3 图标版): 键→显示文本, 键未出现 =
    该部件隐藏(分段数据到了才出, 无占位符); 空态 → {}(面板示等待态)。
    部件: hp=❤数值(图标另挂), armor=盾+X(随血, 缺甲不出), deck=牌库总数,
    left="剩 X"(随总数)。数字原样不封顶(霍格膨胀 40+/剩42 照显)。
    规模/含复制注记行已随用户令下线(见模块头)。"""
    parts: dict[str, str] = {}
    if enemy_hp is not None:
        parts["hp"] = str(enemy_hp)
        if enemy_armor is not None:
            parts["armor"] = f"+{enemy_armor}"
    if opp_deck_total is not None:
        parts["deck"] = str(opp_deck_total)
        if opp_deck_left is not None:
            parts["left"] = f"剩 {opp_deck_left}"
    return parts


# ================= 疑似卡组 tab(②) =================

def similarity_text(sim) -> str:
    """匹配度: 0..1 数值 → 整数百分比(0.72→"72%"); 字符串原样(生产方
    已措辞时透传); 缺/空 → ""(不拼进标签)。"""
    if sim is None or sim == "":
        return ""
    if isinstance(sim, str):
        return sim
    try:
        v = float(sim)
    except (TypeError, ValueError):
        return str(sim)
    return f"{round(v * 100)}%"


def similarity_sort_key(sim) -> float:
    """②候选降序排序键: 0..1 数值原值; "72%"/"72"字符串 → 0.72;
    None/不可解析 → -1.0 沉底(同值保持输入相对次序, sorted 稳定)。"""
    if sim is None or sim == "":
        return -1.0
    if isinstance(sim, str):
        try:
            v = float(sim.strip().rstrip("%"))
        except ValueError:
            return -1.0
        return v / 100.0 if v > 1 else v
    try:
        return float(sim)
    except (TypeError, ValueError):
        return -1.0


def candidates_rows(payload: dict) -> list[dict]:
    """②候选列表: payload.candidates 按 similarity 降序, 截取前
    TAB_CANDIDATE_CAP 个; 条目归一化(archetype/deck_code/similarity 原值/
    decklist 原值/seen_ids 集)。非法条目(非 dict / 名与代码双空)跳过,
    宁缺勿错; payload 无 candidates → [](区清空, 诚实)。"""
    rows: list[dict] = []
    for c in (payload.get("candidates") or []):
        if not isinstance(c, dict):
            continue
        arch = str(c.get("archetype") or "").strip()
        code = str(c.get("deck_code") or "").strip()
        if not arch and not code:
            continue
        rows.append({"archetype": arch, "deck_code": code,
                     "similarity": c.get("similarity"),
                     "decklist": c.get("decklist"),
                     "seen_ids": set(c.get("seen_ids") or [])})
    rows.sort(key=lambda r: similarity_sort_key(r["similarity"]), reverse=True)
    return rows[:TAB_CANDIDATE_CAP]


def candidate_tab_label(cand: dict) -> str:
    """②tab 标签: "快攻猎 72%"(similarity_text); 无匹配度 → 仅名。"""
    sim = similarity_text(cand.get("similarity"))
    return f"{cand.get('archetype', '')} {sim}".rstrip()


def _int_or(v, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def card_rows(decklist, seen_ids) -> list[list[tuple[str, str]]]:
    """②卡牌列表行(火石样式 v2): 每行 = 分段列表 [(text, tag)], 渲染端按
    tag 上色 —— cost=费用徽标(蓝底白字芯片), name=卡名, legend=传说★(金),
    count=×数量, seen=已见置灰(✓前缀), sb=备牌注记; 按费用升序(缺费用
    殿后, 同费用按名序)。条目容错契约(设计文档 §1②): dict{name 必有;
    cost/count/legendary 或 rarity=="LEGENDARY"/sideboard/id 或 card_id
    可缺}; 缺 name/非 dict 条目跳过; seen 判定 = 条目 id ∈ seen_ids
    (无 id 不判)。数量/费用原样不封顶。"""
    seen = set(seen_ids or [])
    entries = []
    for e in (decklist or []):
        if not isinstance(e, dict):
            continue                     # 未知形态宁缺勿错
        name = str(e.get("name") or "").strip()
        if not name:
            continue
        cid = e.get("id") or e.get("card_id")
        entries.append({
            "cost": e.get("cost"),
            "name": name,
            "count": _int_or(e.get("count"), 1),
            "legendary": bool(e.get("legendary"))
                         or str(e.get("rarity") or "") == "LEGENDARY",
            "sideboard": bool(e.get("sideboard")),
            "seen": cid is not None and cid in seen,
        })
    entries.sort(key=lambda x: (x["cost"] is None,
                                x["cost"] if x["cost"] is not None else 0,
                                x["name"]))
    rows: list[list[tuple[str, str]]] = []
    for e in entries:
        cost = "?" if e["cost"] is None else e["cost"]
        name_tag = "seen" if e["seen"] else "name"
        row = [(f" {cost} ", "cost"),
               ((" ✓" if e["seen"] else " ") + e["name"], name_tag)]
        if e["legendary"]:
            row.append((" ★", "legend"))
        row.append((f" ×{e['count']}", "seen" if e["seen"] else "count"))
        if e["sideboard"]:
            row.append((" ·备牌", "sb"))
        rows.append(row)
    return rows


# ================= 流派推荐行(④) =================

def matchup_advice_rows(payload: dict) -> list[tuple[str, str]]:
    """④流派推荐行: advice_lines(payload 契约字段, 生产方措辞逐字透传),
    首个非空行 advice 色(主行高亮沿留牌/可斩先例), 其余 dim; 封顶
    ADVICE_LINE_CAP(top3 定版)。"""
    rows: list[tuple[str, str]] = []
    for line in (payload.get("advice_lines") or [])[:ADVICE_LINE_CAP]:
        if line:
            rows.append((str(line), "advice" if not rows else "dim"))
    return rows


# ================= 回合观测(④折叠触发) =================

def parse_turn(text) -> int | None:
    """一条 poll 行 → 回合号(④): 链路行前缀 "[T3·我/对面/?]" 或 回合开始
    标题 "... (T3) ────"(实测形态见 test_overlay_smoke/_classify 例 与
    watcher 集成会话行); 其余(快照/通知/无号) → None。纯文本解析,
    不依赖任何生产模块键名。"""
    if not isinstance(text, str) or not text:
        return None
    m = _TURN_CHAIN_RE.match(text) or _TURN_HEADER_RE.search(text)
    return int(m.group(1)) if m else None
