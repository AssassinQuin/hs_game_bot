"""信息区(2026-11-29 视觉返工: 顶栏 对手口径单行, 分段数据到了才出,
空态等待小字; 五格已下线) + 中上部推荐区(推荐打法 top3) + 局终重置各区。
2026-11-29 ③: 底部日志展示区已移除(渲染面=面板, 控制台不受影响)。"""
import queue

import pytest

tk = pytest.importorskip("tkinter")

from .conftest import mk_full, mk_heroes, mk_store, mk_tag  # noqa: E402
from hearthstone.enums import Zone  # noqa: E402


@pytest.fixture()
def ensure_display():
    try:
        root = tk.Tk()
        root.withdraw()          # 探测窗不闪现桌面(测试不扰机器前台)
        root.destroy()
    except Exception as exc:  # noqa: BLE001  无显示环境
        pytest.skip(f"无可用显示: {exc}")

# 与 test_overlay_smoke 同款基础机读字段(+ mana 新键)
_BASE = {"enemy_total": 40, "enemy_hp": 40, "enemy_armor": 0,
         "lethal": 14, "lethal_hand": 0, "lethal_deck": 14,
         "lethal_board": 0, "can_kill": False, "spellpower": 0,
         "ramp": 10, "ramp_hand": 2, "ramp_deck": 8,
         "cost_list": 45, "cost_deck": 33, "cost_hand": 12,
         "discount": {"cards": 1, "total": 2, "sources": ["生命缚誓者的礼物"]},
         "mana": 2, "mana_res": 3}

_ADVICE = {"opp_class": "PRIEST", "coin": True, "keep": ["GOOD"],
           "drop": ["BAD"],
           "per_card": {"GOOD": {"name": "好牌", "gain": 0.2},
                        "BAD": {"name": "坏牌", "gain": None}},
           "deck_wr": 0.54, "version": "v001", "scorer": "table"}


# ================= render: 机读字段与措辞 =================

def test_stat_fields_exposes_mana(tmp_path):
    """信息区机读字段补 当前法力: mana=mana_now, mana_res=水晶上限。"""
    from hsbot.carddb import CardDB
    from hsbot.analysis import EffectAnalyzer
    from hsbot.render import stat_fields

    p = tmp_path / "cards.json"
    p.write_text("[]", encoding="utf-8")
    db = CardDB(p)
    st, _ = mk_store()
    mk_heroes(st)
    st.apply(mk_full(10, "CS2_029", ZONE=Zone.HAND.value, CONTROLLER=1,
                     ZONE_POSITION=1))
    f = stat_fields(st, knowledge=None, carddb=db, analyzer=EffectAnalyzer(db))
    assert f["mana"] == st.mana_now(st.friendly_key)
    assert f["mana_res"] == st.mana_fields(st.friendly_key)["res"]
    assert f["opp_deck_total"] is None           # 未捕获 → None(诚实)
    assert f["opp_deck_left"] is None            # 无牌库实体 → 剩余也不出(诚实)


def test_stat_fields_and_text_carry_opp_deck_total(tmp_path):
    """对面牌库总数(2026-09-17 用户拍板: 归上方信息区)走机读字段;
    stat_text 携带它 —— 它是信息区"变化才发"的去重键, 捕获后必须触发重发;
    未捕获(None) → 文本零变化。"""
    from hsbot.carddb import CardDB
    from hsbot.analysis import EffectAnalyzer
    from hsbot.render import stat_fields, stat_text

    p = tmp_path / "cards.json"
    p.write_text("[]", encoding="utf-8")
    db = CardDB(p)
    st, _ = mk_store()
    mk_heroes(st)
    kw = dict(knowledge=None, carddb=db, analyzer=EffectAnalyzer(db))
    f0 = stat_fields(st, **kw)
    t0 = stat_text(f0)
    assert "对面牌库" not in t0                   # 零变化钉子: 未捕获不出现
    st.opp_deck_total = 40
    f = stat_fields(st, **kw)
    assert f["opp_deck_total"] == 40
    assert "对面牌库40" in stat_text(f)


def test_stat_fields_and_text_opp_deck_total_and_left(tmp_path):
    """总数+剩余双显示(2026-11-28 用户拍板): 剩余=实时 deck_count(机读事实),
    随对面抽牌下降、总数(开局捕获先验)不变; 对手未解析/0 张(夹具无牌库)
    → None 诚实不出; 只剩无总(未捕获)降级为"对面牌库剩N"。"""
    from hearthstone.enums import CardType, GameTag
    from hsbot.carddb import CardDB
    from hsbot.analysis import EffectAnalyzer
    from hsbot.render import stat_fields, stat_text

    p = tmp_path / "cards.json"
    p.write_text("[]", encoding="utf-8")
    db = CardDB(p)
    st, _ = mk_store()
    mk_heroes(st)
    for i in range(3):
        st.apply(mk_full(100 + i, "CS2_066", CARDTYPE=CardType.MINION.value,
                         ZONE=Zone.DECK.value, CONTROLLER=2))
    kw = dict(knowledge=None, carddb=db, analyzer=EffectAnalyzer(db))
    f0 = stat_fields(st, **kw)
    assert f0["opp_deck_left"] == 3
    assert "对面牌库剩3" in stat_text(f0)         # 未捕获总数 → 只出剩余
    st.opp_deck_total = 40
    f = stat_fields(st, **kw)
    assert "对面牌库40·剩3" in stat_text(f)
    # 对面抽一张(DECK→HAND) → 剩余下降, 总数不变
    st.apply(mk_tag(100, GameTag.ZONE, Zone.HAND.value))
    assert "对面牌库40·剩2" in stat_text(stat_fields(st, **kw))


def test_stat_panel_headline_first_line():
    """顶栏(2026-11-29 视觉返工 v3 图标版): 部件行分段到了才显示, 全缺回
    等待态; 五格已下线。"""
    root = tk.Tk()
    root.withdraw()
    try:
        from hsbot.overlay import _DEFAULT_COLORS, _StatPanel
        p = _StatPanel(tk, root, dict(_DEFAULT_COLORS), 10)
        assert not hasattr(p, "cells")              # 五格下线(用户追加令)
        assert p._idle.winfo_manager() == "grid"    # 初始空态
        assert p._top.winfo_manager() == ""
        p.update(dict(_BASE))
        assert p._top.winfo_manager() == "grid"
        assert p._cells["hp"][2].cget("text") == "40"
        assert p._cells["armor"][2].cget("text") == "+0"
        assert p._cells["deck"][0].winfo_manager() == ""   # 无牌库字段: 隐藏
        p.update({**_BASE, "opp_deck_total": 40, "opp_deck_left": 37})
        assert p._cells["deck"][2].cget("text") == "40"
        assert p._left.cget("text") == "剩 37"
        p.update({**{k: v for k, v in _BASE.items() if k != "enemy_total"},
                  "enemy_total": None, "opp_deck_total": 40,
                  "opp_deck_left": None})
        assert p._cells["deck"][2].cget("text") == "40"
        assert p._left.winfo_manager() == ""        # 剩缺 → 隐藏(不出孤段)
        p.update({**{k: v for k, v in _BASE.items() if k != "enemy_total"},
                  "enemy_total": None, "opp_deck_total": None,
                  "opp_deck_left": 37})
        assert p._cells["deck"][0].winfo_manager() == ""   # 总数缺: 整段隐藏
        assert p._cells["hp"][2].cget("text") == "40"
    finally:
        root.destroy()


def test_advice_rows_wording():
    """留牌建议事实 → 推荐区行: 主行(留/换, 与链路行同源措辞)+胜率证据行;
    无建议 → []; 缺 deck_wr → 只有主行。结论词/措辞归 render。"""
    from hsbot.render import advice_rows

    rows = advice_rows(_ADVICE)
    assert rows[0][0] == "【留牌建议·vs牧师·后手】留 好牌(+20.0%) │ 换 坏牌"
    assert rows[0][1] == "advice"
    assert rows[1][0] == "卡组胜率 54% · 依据 统计表 v001"
    assert rows[1][1] == "dim"
    assert advice_rows({k: v for k, v in _ADVICE.items()
                        if k not in ("deck_wr", "version", "scorer")}) \
        == rows[:1]
    assert advice_rows(None) == []


# ================= overlay: 面板 =================

def test_stat_panel_cells_removed():
    """五格整体下线(2026-11-29 用户追加令): 面板无 cells; stat 更新携带
    lethal/mana 等多余键被忽略不崩; reset 顶栏回等待态。"""
    root = tk.Tk()
    root.withdraw()                    # 测试不显示 UI
    try:
        from hsbot.overlay import _DEFAULT_COLORS, _StatPanel
        p = _StatPanel(tk, root, dict(_DEFAULT_COLORS), 10)
        p.update(dict(_BASE))                       # 含 lethal/mana 等键: 忽略
        assert not hasattr(p, "cells")
        assert p._cells["hp"][2].cget("text") == "40"
        p.reset()
        assert p._idle.winfo_manager() == "grid"
        assert p._top.winfo_manager() == ""
    finally:
        root.destroy()


def test_advice_panel_top3():
    """推荐区: 线行(plan)占首行(可斩金/advice 色), 留牌行其后的 dim 证据行;
    总行数封顶 3; reset 清空。行值驻留: plan 空更新不清线(对手回合),
    仅局终 reset 清空。"""
    root = tk.Tk()
    root.withdraw()
    try:
        from hsbot.overlay import _ADVICE_PANEL_ROWS, _DEFAULT_COLORS, \
            _AdvicePanel
        p = _AdvicePanel(tk, root, dict(_DEFAULT_COLORS), 10)
        p.set_advice([("留 好牌", "advice"), ("卡组胜率 54%", "dim"),
                      ("多余行", "dim")])
        assert [l.cget("text") for l in p._labels] == \
            ["留 好牌", "卡组胜率 54%", "多余行"]
        p.set_plan([("可斩: 火球术(4费) 伤6 ≥ 2", "advice")])
        texts = [l.cget("text") for l in p._labels]
        assert texts[0] == "可斩: 火球术(4费) 伤6 ≥ 2"
        assert len(texts) == _ADVICE_PANEL_ROWS          # 封顶 3(用户 top3)
        assert texts[1:] == ["留 好牌", "卡组胜率 54%"]   # 多余行被截断
        assert p._labels[0].cget("foreground") == _DEFAULT_COLORS["advice"]
        p.set_plan([])                       # 对手回合/未解析: 值驻留不清线
        assert p._labels[0].cget("text") == "可斩: 火球术(4费) 伤6 ≥ 2"
        p.reset()
        assert all(l.cget("text") == "" for l in p._labels)
    finally:
        root.destroy()


def test_advice_panel_line_data_advice_priority():
    """共存截断优先级(用户定版): 线行 > 留牌行 > 数据行, 保持三行内 ——
    线行+留牌行×2 时数据行让位; 线行+留牌行×1 时数据行保留;
    非可斩最优线用常规 stat 色(金只给可斩, 语义两级)。"""
    root = tk.Tk()
    root.withdraw()
    try:
        from hsbot.overlay import _DEFAULT_COLORS, _AdvicePanel
        p = _AdvicePanel(tk, root, dict(_DEFAULT_COLORS), 10)
        opt = [("最优: 火球术(4费) 伤6+场0 vs 敌22", "stat"),
               ("剩费3 · 未覆盖2张", "dim")]
        p.set_plan(opt)
        assert [l.cget("text") for l in p._labels[:2]] == \
            ["最优: 火球术(4费) 伤6+场0 vs 敌22", "剩费3 · 未覆盖2张"]
        assert p._labels[0].cget("foreground") == _DEFAULT_COLORS["stat"]
        assert p._labels[1].cget("foreground") == _DEFAULT_COLORS["stat_dim"]
        p.set_advice([("留 好牌", "advice"), ("卡组胜率 54%", "dim")])
        assert [l.cget("text") for l in p._labels] == \
            ["最优: 火球术(4费) 伤6+场0 vs 敌22",
             "留 好牌", "卡组胜率 54%"]          # 数据行让位(留牌行优先)
        p.set_advice([("留 好牌", "advice")])
        assert [l.cget("text") for l in p._labels] == \
            ["最优: 火球术(4费) 伤6+场0 vs 敌22",
             "留 好牌", "剩费3 · 未覆盖2张"]       # 三行内全容纳
    finally:
        root.destroy()


# ================= overlay: 整窗行为 =================

def _run_capture(monkeypatch, q, data_dir, cfg_extra=None, after_ms=800):
    """冒烟跑完整窗(mainloop 定时销毁, withdraw 不扰前台), 关窗前抓取
    面板第一行/推荐区终态(2026-11-29 ③: 日志展示区已移除, 无日志面)。"""
    from hsbot.config import Config
    from hsbot.overlay import OverlayWindow

    cfg = Config.load({"overlay_enabled": True, "overlay_topmost": False,
                       "data_dir": data_dir, **(cfg_extra or {})})
    orig = tk.Tk.mainloop
    holder: dict = {}

    def mainloop_with_close(self, n=0):
        self.withdraw()

        def _close():
            win = holder.get("win")
            if win is not None:
                holder["top"] = ({} if win._panel._top.winfo_manager() == ""
                                 else {**{k: win._panel._cells[k][2].cget("text")
                                          for k in win._panel._cells
                                          if win._panel._cells[k][0].winfo_manager() == "grid"},
                                       **({"left": win._panel._left.cget("text")}
                                          if win._panel._left.winfo_manager() == "grid"
                                          else {})})
                holder["idle"] = win._panel._idle.cget("text")
                holder["advice"] = [l.cget("text") for l in win._advice._labels]
            self.destroy()

        self.after(after_ms, _close)
        orig(self, n)

    monkeypatch.setattr(tk.Tk, "mainloop", mainloop_with_close)
    import time
    last = None
    for i in range(3):                 # tk DLL 初始化偶发抖动重试(同冒烟测试)
        if i:
            time.sleep(0.5)
        try:
            win = OverlayWindow(cfg, q)
            holder["win"] = win
            win.run()
            return holder
        except tk.TclError as exc:
            last = exc
    raise last


def test_game_end_resets_panels(ensure_display, monkeypatch, tmp_path):
    """局终(打完一局): 重置上区面板(首行回常驻占位, 注记清空) + 清空
    推荐区 —— 2026-09-14 定版; 日志清空动作随 2026-11-29 ③ 移除(无日志面)。"""
    q = queue.Queue()
    q.put(("chain", "[T1·我] 起手可留: X"))
    q.put(("stat", "敌 40 │ 斩杀 14", "stat", dict(_BASE)))
    q.put(("advice", "【留牌建议·vs牧师·后手】留 好牌 │ 换 坏牌", "advice",
           dict(_ADVICE)))
    end_text = "── T3 g(终局) ──\n──── 对局结束 ──── a=WON / b=LOST"
    q.put(("game_end", end_text))
    h = _run_capture(monkeypatch, q, str(tmp_path))
    assert q.empty()
    assert h["idle"] == "等待对局开始…", "上区顶栏未回等待态"
    assert h["top"] == {}, "上区部件行未隐藏"
    assert h["advice"] == ["", "", ""], "推荐区未清空"


_PLAN_STAT = {"enemy_total": 22, "enemy_hp": 22, "enemy_armor": 0,
              "lethal": 11, "lethal_hand": 8, "lethal_deck": None,
              "lethal_board": 3, "can_kill": False, "spellpower": 0,
              "ramp": 0, "ramp_hand": 0, "ramp_deck": None,
              "cost_list": None, "cost_deck": None, "cost_hand": 4,
              "discount": {"cards": 0, "total": 0, "sources": []},
              "mana": 3, "mana_res": 4,
              # analysis.lethal_plan 同构(非可斩): 最优线 + 数据行事实
              "plan": {"actions": [("CS2_029", 4)], "total": 11,
                       "face_det": 8, "face_exp": 0, "lethal": False,
                       "enemy_total": 22, "board_atk": 3,
                       "uncovered_n": 2, "mana_trace": (4, 3)}}

_OPT_LINE = "最优: CS2_029(4费) 伤8+场3 vs 敌22"
_DATA_ROW = "剩费3 · 未覆盖2张"


def test_advice_line_persists_through_opp_turn(ensure_display, monkeypatch,
                                               tmp_path):
    """常驻语义(2026-09-14 用户实测反馈): 我方回合算出的 最优线+数据行
    在后续 stat 更新(plan=None, 对手回合)后持续显示, 不被中途清掉;
    推荐区值只被新事实替换或局终 reset 清空。"""
    q = queue.Queue()
    q.put(("stat", "敌 22 │ 斩杀 11", "stat", dict(_PLAN_STAT)))
    q.put(("stat", "敌 22 │ 斩杀 11", "stat",
           {**_PLAN_STAT, "plan": None}))       # 对手回合: 不携带 plan
    h = _run_capture(monkeypatch, q, str(tmp_path))
    assert q.empty()
    assert h["advice"][:2] == [_OPT_LINE, _DATA_ROW], "推荐区被中途清掉"


def test_advice_line_cleared_on_game_end(ensure_display, monkeypatch,
                                         tmp_path):
    """常驻的唯一出口是局终: game_end 重置推荐区(含线行/数据行),
    绝不残留上一局的建议。"""
    q = queue.Queue()
    q.put(("stat", "敌 22 │ 斩杀 11", "stat", dict(_PLAN_STAT)))
    end_text = "──── 对局结束 ──── a=WON / b=LOST"
    q.put(("game_end", end_text))
    h = _run_capture(monkeypatch, q, str(tmp_path))
    assert q.empty()
    assert h["advice"] == ["", "", ""], "局终推荐区未清空"


def test_transparent_log_and_opaque_panels(ensure_display, monkeypatch,
                                           tmp_path):
    """整窗实底(2026-11-29 ③ 日志展示区已移除): 开关沿旧语义 ——
    默认 alpha=1.0 全不透明(transparentcolor 镂空色仍设置, 但已无面板
    使用该色=无镂空像素); 关闭开关回退旧行为(整窗 overlay_alpha);
    窗口不再有日志 Text 面。"""
    from hsbot.overlay import OverlayWindow, _LOG_BG_MAGIC

    def run_once(cfg_extra):
        cfg_extra = {"overlay_enabled": True, "overlay_topmost": False,
                     "data_dir": str(tmp_path), **cfg_extra}
        from hsbot.config import Config
        cfg = Config.load(cfg_extra)
        holder: dict = {}

        def mainloop_probe(self, n=0):
            self.withdraw()
            win = holder["win"]
            holder["tc"] = self.attributes("-transparentcolor")
            holder["alpha"] = float(self.attributes("-alpha"))
            holder["has_txt"] = hasattr(win, "_txt")   # 日志面已移除
            self.destroy()

        monkeypatch.setattr(tk.Tk, "mainloop", mainloop_probe)
        win = OverlayWindow(cfg, queue.Queue())
        holder["win"] = win
        win.run()
        return holder

    h = run_once({})
    assert h["tc"] == _LOG_BG_MAGIC, "镂空色未设置(开关沿旧语义)"
    assert h["alpha"] == 1.0, "不透明模式下整窗应为全不透明"
    assert h["has_txt"] is False, "日志展示区应已移除"
    h = run_once({"overlay_log_transparent": False, "overlay_alpha": 0.72})
    assert h["tc"] in ("", "transparent")           # 未设置镂空色
    assert h["alpha"] == 0.72
    assert h["has_txt"] is False
