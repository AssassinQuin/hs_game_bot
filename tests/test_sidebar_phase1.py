"""侧栏 phase2(2026-11-29 四点定版 T-3)定向测试: 格式化纯函数(第一行
管线格式/霍格膨胀 30+/40+ 不截断/tab≤3 截断/卡牌列表 seen 标注/折叠
状态) + 面板状态更新(tab 切换/复制/折叠流) + poll 路由冒烟。
测试纪律: withdraw 不弹 UI 不抢前台(沿既有 overlay 测试同款模式)。"""
import queue

import pytest

tk = pytest.importorskip("tkinter")

from hsbot.sidebar_format import (ADVICE_LINE_CAP, STYLE_PHASE_TURNS,  # noqa: E402
                                  TAB_CANDIDATE_CAP, StylePhase,
                                  advance_style_phase,
                                  card_rows, candidate_tab_label,
                                  candidates_rows, top_parts,
                                  matchup_advice_rows, parse_turn,
                                  similarity_sort_key, similarity_text,
                                  style_collapsed)

# matchup_advice 消费契约 mock(2026-11-29 与识别施工员并行约定, 设计文档
# §1②): payload={candidates:[≤3, 各含 archetype/similarity/deck_code/
# decklist/seen_ids], opponent_class, inflated_hint, advice_lines}
_DECKLIST = [
    {"id": "EX1_559", "cost": 1, "name": "鱼人袭击者", "count": 2},
    {"id": "CS2_066", "cost": 2, "name": "酸性沼泽软泥怪", "count": 2},
    {"id": "CS2_029", "cost": 4, "name": "火球术", "count": 2},
    {"id": "EX1_560", "cost": 8, "name": "格罗玛什·地狱咆哮", "count": 1,
     "legendary": True},
    {"id": "LOOT_998", "cost": None, "name": "未知牌", "count": 1,
     "sideboard": True},
]
_SEEN = {"CS2_066", "EX1_560"}
_CODE_A = "AAECAfHGBwL9jQaluwYO/gHTA4/2AuC+A/DUA7ClBK7ABNXSBIHUBIDKBgAA"
_CODE_B = "AAEBAcn1AgTX7QPlsATfggeF6wcN/A+NxwLnywL40AK1uQPT+QO4uAXT+gWEngAA"
_CARD_ROWS = [[(" 1 ", "cost"), (" 鱼人袭击者", "name"), (" ×2", "count")],
              [(" 2 ", "cost"), (" ✓酸性沼泽软泥怪", "seen"), (" ×2", "seen")],
              [(" 4 ", "cost"), (" 火球术", "name"), (" ×2", "count")],
              [(" 8 ", "cost"), (" ✓格罗玛什·地狱咆哮", "seen"),
               (" ★", "legend"), (" ×1", "seen")],
              [(" ? ", "cost"), (" 未知牌", "name"), (" ×1", "count"),
               (" ·备牌", "sb")]]


def _cand(arch, sim, code=_CODE_A, decklist=None, seen=None):
    return {"archetype": arch, "similarity": sim, "deck_code": code,
            "decklist": _DECKLIST if decklist is None else decklist,
            "seen_ids": _SEEN if seen is None else seen}


_MATCHUP = {"candidates": [_cand("快攻猎", 0.72),
                           _cand("奇迹德", 0.9, _CODE_B),
                           _cand("40-戴欧斯德", "65%"),
                           _cand("铺场瞎", None)],
            "opponent_class": "HUNTER", "inflated_hint": False,
            "advice_lines": ["优先留解场", "中期控场面", "注意对手斩杀线",
                             "多余第4行"]}

# KIND_STAT 机读字段 mock(stat_fields 恒全键, 缺数据以 None 值出现 ——
# 五格面板 update 按全键取值, mock 必须同构)
_STAT_CELLS = {"lethal": 14, "lethal_hand": 0, "lethal_deck": 14,
               "lethal_board": 0, "can_kill": False, "spellpower": 0,
               "ramp": 10, "ramp_hand": 2, "ramp_deck": 8,
               "cost_list": 45, "cost_deck": 33, "cost_hand": 12,
               "discount": {"cards": 1, "total": 2, "sources": []}}
_STAT_40 = {**_STAT_CELLS, "enemy_total": 40, "enemy_hp": 40,
            "enemy_armor": 0, "opp_deck_total": 40, "opp_deck_left": 37}
_STAT_PLAIN = {**_STAT_CELLS, "enemy_total": 30, "enemy_hp": 30,
               "enemy_armor": 0, "opp_deck_total": 30, "opp_deck_left": 27}
_STAT_FULL = {**_STAT_40, "mana": 2, "mana_res": 3}


# ================= 纯函数: 顶部第一行(①) =================

def test_top_parts_format():
    """①顶栏部件(火石图标版): 键→显示文本, 键未出现=部件隐藏(分段数据
    到了才出, 无占位符); 空态 → {}; 甲随血, 剩随总数, 数字不封顶。"""
    assert top_parts(30, 0, 40, 31) == {"hp": "30", "armor": "+0",
                                        "deck": "40", "left": "剩 31"}
    assert top_parts(30, 0, None, None) == {"hp": "30", "armor": "+0"}
    assert top_parts(None, None, 40, 31) == {"deck": "40", "left": "剩 31"}
    assert top_parts(30, None, None, None) == {"hp": "30"}
    assert top_parts(None, 2, None, None) == {}
    assert top_parts(None, None, None, 31) == {}
    assert top_parts(None, None, None, None) == {}


def test_top_parts_hogg_uncapped():
    """霍格膨胀核心验收: 牌库/剩余原始活数字不封顶(30+/40+ 照显,
    绝不 clamp 到 30/40; 剩余>总数也照显)。"""
    assert top_parts(30, 0, 30, 38) == {"hp": "30", "armor": "+0",
                                        "deck": "30", "left": "剩 38"}
    assert top_parts(40, 0, 40, 42) == {"hp": "40", "armor": "+0",
                                        "deck": "40", "left": "剩 42"}
    assert top_parts(None, None, 45, 44) == {"deck": "45", "left": "剩 44"}


def test_similarity_text():
    assert similarity_text(0.72) == "72%"
    assert similarity_text(1) == "100%"
    assert similarity_text("72%") == "72%"     # 生产方已措辞字符串透传
    assert similarity_text(None) == ""
    assert similarity_text("") == ""


# ================= 纯函数: 疑似卡组 tab(②) =================

def test_candidates_rows_sorted_desc_and_cap3():
    """②候选按 similarity 降序(数值/"65%"字符串/None 沉底), 截取前
    TAB_CANDIDATE_CAP=3 —— 第4个(无匹配度)被截掉; tab 标签=名+匹配度。"""
    rows = candidates_rows(_MATCHUP)
    assert [r["archetype"] for r in rows] == \
        ["奇迹德", "快攻猎", "40-戴欧斯德"]        # 0.9 > 0.72 > "65%"
    assert len(rows) == TAB_CANDIDATE_CAP          # 最多 3 个候选
    assert [candidate_tab_label(r) for r in rows] == \
        ["奇迹德 90%", "快攻猎 72%", "40-戴欧斯德 65%"]
    assert rows[0]["deck_code"] == _CODE_B
    assert rows[0]["seen_ids"] == _SEEN            # seen_ids 归一化成集合


def test_candidates_rows_empty_or_invalid():
    """无 candidates/空列表 → [](区清空, 诚实); 非法条目(非 dict/名与
    代码双空)跳过, 合法条目照常。"""
    assert candidates_rows({}) == []
    assert candidates_rows({"candidates": []}) == []
    assert candidates_rows({"candidates": ["x", 3, {}, None]}) == []
    rows = candidates_rows({"candidates": [
        {}, {"archetype": "", "deck_code": ""},
        {"archetype": "唯一流", "similarity": 0.5}]})
    assert [r["archetype"] for r in rows] == ["唯一流"]


def test_similarity_sort_key_variants():
    """排序键: 数值原值; "72%"/"72"字符串 → 0.72; None/不可解析沉底。"""
    assert similarity_sort_key(0.9) == 0.9
    assert similarity_sort_key("72%") == 0.72
    assert similarity_sort_key("72") == 0.72
    assert similarity_sort_key(None) == -1.0
    assert similarity_sort_key("不可解析") == -1.0


def test_card_rows_firestone_formatting():
    """②火石样式卡牌列表(v2 分段): 费用徽标芯片+卡名+×数量, 传说★,
    已见牌(id ∈ seen_ids)✓前缀+置灰(seen tag), 备牌附注; 按费用升序,
    缺费用殿后; 数量/费用原样不封顶。"""
    assert card_rows(_DECKLIST, _SEEN) == _CARD_ROWS


def test_card_rows_tolerant_contract():
    """条目容错契约: 缺 name 跳过; 字符串条目跳过; count 缺省 1;
    rarity=="LEGENDARY" 与 legendary 键等价; card_id 备用键也参与
    seen 判定; 缺费用殿后(" ? " 芯片); 空 decklist → []。"""
    rows = card_rows([
        {"card_id": "X1", "cost": 3, "name": "备用键牌"},
        {"cost": 5, "name": "无名不设"},            # 无 id → 不判 seen
        {"id": "S1", "name": "稀有传说", "rarity": "LEGENDARY"},  # 缺费用
        {"id": "C9", "cost": 0, "name": "零费", "count": 3},
        "字符串条目", {"name": ""},
    ], seen_ids={"S1", "C9"})
    assert rows == [[(" 0 ", "cost"), (" ✓零费", "seen"), (" ×3", "seen")],
                    [(" 3 ", "cost"), (" 备用键牌", "name"), (" ×1", "count")],
                    [(" 5 ", "cost"), (" 无名不设", "name"), (" ×1", "count")],
                    [(" ? ", "cost"), (" ✓稀有传说", "seen"),
                     (" ★", "legend"), (" ×1", "seen")]]   # 缺费用殿后
    assert card_rows([], set()) == []
    assert card_rows(None, None) == []


# ================= 纯函数: 流派推荐行(④) =================

def test_matchup_advice_rows_cap_top3():
    """流派推荐行: 首行 advice 色主行, 余行 dim; 封顶 3(top3 定版)。"""
    rows = matchup_advice_rows(_MATCHUP)
    assert rows == [("优先留解场", "advice"), ("中期控场面", "dim"),
                    ("注意对手斩杀线", "dim")]
    assert len(rows) == ADVICE_LINE_CAP
    assert matchup_advice_rows({}) == []
    assert matchup_advice_rows({"advice_lines": []}) == []


# ================= 纯函数: 回合观测与折叠(④) =================

def test_parse_turn_variants():
    """回合号解析: 链路行 "[Tn·我/对面/?]" 前缀与 回合开始标题 "(Tn)";
    其余(快照/通知/无号/非字符串) → None。"""
    assert parse_turn("[T1·我] 起手可留: X") == 1
    assert parse_turn("[T12·对面] 打出 X") == 12
    assert parse_turn("[T9·?] 攻击 X → Y") == 9
    assert parse_turn("──── 第1局 · 我的第1回合开始 (T3) ────") == 3
    assert parse_turn("[T·?]") is None
    assert parse_turn("敌 40 │ 斩杀 0") is None
    assert parse_turn("──── 对局结束 ────") is None
    assert parse_turn("") is None
    assert parse_turn(None) is None


def test_style_phase_collapse_at_turn4():
    """④折叠状态机: 留牌窗口(无回合号)与前3回合恒展开; 观测到 T4
    (>STYLE_PHASE_TURNS=3)起折叠; 回合号只增不减(乱序行不回退)。"""
    assert STYLE_PHASE_TURNS == 3                 # 阈值定版钉子(任务书④)
    phase = StylePhase()
    assert not style_collapsed(phase)             # 留牌窗口: 展开
    for t in (1, 2, 3):
        phase = advance_style_phase(phase, t)
        assert not style_collapsed(phase)         # 前3回合: 展开
    phase = advance_style_phase(phase, 4)
    assert style_collapsed(phase)                 # T4 起: 折叠
    phase = advance_style_phase(phase, 2)         # 乱序/重放行: 不回退
    assert style_collapsed(phase)
    phase = advance_style_phase(phase, None)      # 非回合行: 不动状态
    assert style_collapsed(phase)
    assert advance_style_phase(phase, 9).max_turn == 9


# ================= 面板: 状态更新(withdraw 纪律) =================

@pytest.fixture()
def ensure_display():
    try:
        root = tk.Tk()
        root.withdraw()          # 探测窗不闪现桌面(测试不扰机器前台)
        root.destroy()
    except Exception as exc:  # noqa: BLE001  无显示环境
        pytest.skip(f"无可用显示: {exc}")


def _mk_root():
    """Tk 解释器偶发抖动重试(同既有冒烟模式), withdraw 不扰前台。"""
    import time
    last = None
    for i in range(3):
        if i:
            time.sleep(0.5)
        try:
            root = tk.Tk()
            root.withdraw()
            return root
        except tk.TclError as exc:
            last = exc
    raise last


def _mk_panel(root, cls):
    from hsbot.overlay import _DEFAULT_COLORS
    return cls(tk, root, dict(_DEFAULT_COLORS), 10)


def _stat_cls():
    from hsbot.overlay import _StatPanel
    return _StatPanel


def _sidebar_cls():
    from hsbot.overlay import _SidebarPanel
    return _SidebarPanel


def _visible(w) -> bool:
    return w.winfo_manager() == "grid"


def test_stat_panel_headline_and_cells(ensure_display):
    """①顶栏(火石图标版): 部件行=图标+数值, 分段到了才显示(键隐藏=
    winfo_manager 空), 空态=等待小字+部件行隐藏; 五格已下线(cells 不复
    存在); 40 规模注记挂行下 dim 小字; 局终 reset 回等待态。"""
    root = _mk_root()
    try:
        p = _mk_panel(root, _stat_cls())
        assert not hasattr(p, "cells")               # 五格下线(用户追加令)
        assert p._idle.winfo_manager() == "grid"     # 初始空态: 等待小字
        assert p._top.winfo_manager() == ""          # 部件行隐藏
        p.update(dict(_STAT_FULL))
        assert p._idle.winfo_manager() == ""         # 等待小字隐藏
        assert p._top.winfo_manager() == "grid"
        assert p._cells["hp"][2].cget("text") == "40"
        assert p._cells["armor"][2].cget("text") == "+0"
        assert p._cells["deck"][2].cget("text") == "40"
        assert p._left.cget("text") == "剩 37"
        assert p._left.winfo_manager() == "grid"
        if "hp" in p._icons:                         # 图标已挂(资产在仓)
            assert p._cells["hp"][1].cget("image") != ""
        p.update({**_STAT_FULL, "enemy_hp": None})   # 血段缺 → 血/甲格隐藏
        assert p._cells["hp"][0].winfo_manager() == ""
        assert p._cells["armor"][0].winfo_manager() == ""
        assert p._cells["deck"][2].cget("text") == "40"
        assert p._left.cget("text") == "剩 37"
        p.update({"enemy_total": None, "enemy_hp": None, "enemy_armor": None,
                  "opp_deck_total": None, "opp_deck_left": None})
        assert p._idle.winfo_manager() == "grid"     # 全缺 → 等待态
        assert p._top.winfo_manager() == ""
        p.update(dict(_STAT_PLAIN))                  # 中局敌血 30 不改写规模
        assert p._cells["hp"][2].cget("text") == "30"
        assert p._cells["deck"][2].cget("text") == "30"
        assert p._left.cget("text") == "剩 27"
        p.reset()
        assert p._idle.winfo_manager() == "grid"
        assert p._top.winfo_manager() == ""
    finally:
        root.destroy()


def test_stat_panel_hogg_inflation_scenario(ensure_display):
    """霍格膨胀端到端(面板侧, 注记挂顶栏): 30 规模开局 → 剩余跳增
    27→38 → 注记"30规模 · 疑似含复制(破链灾星霍格)", 顶栏照显 剩38
    不截断; 局终 reset 后 40 血开局同理。"""
    root = _mk_root()
    try:
        p = _mk_panel(root, _stat_cls())
        p.update(dict(_STAT_PLAIN))                  # 开局: 30规模不常驻
        assert p._cells["hp"][2].cget("text") == "30"
        assert p._left.cget("text") == "剩 27"
        p.update({**_STAT_PLAIN, "opp_deck_left": 38})   # 霍格复制落库
        assert p._cells["deck"][2].cget("text") == "30"
        assert p._left.cget("text") == "剩 38"       # 不封顶
        p.update({**_STAT_PLAIN, "opp_deck_left": 37})   # 抽牌不解除
        p.reset()
        p.update(dict(_STAT_40))
        p.update({**_STAT_40, "opp_deck_left": 42})
        assert p._left.cget("text") == "剩 42"
    finally:
        root.destroy()


def test_sidebar_panel_tabs_and_switch(ensure_display):
    """②候选 tab: 降序 3 个(第4个截掉), 选中 tab advice 金色/未选 dim;
    体随选中切(deck_code 行+卡牌列表); 选中序号越界/重复点击忽略;
    每事件全量覆写; 空载荷 → 区清空(诚实)。"""
    root = _mk_root()
    try:
        from hsbot.overlay import _DEFAULT_COLORS
        p = _mk_panel(root, _sidebar_cls())
        p.update_matchup(dict(_MATCHUP))
        assert [l.cget("text") for l in p._tab_labels] == \
            ["奇迹德 90%", "快攻猎 72%", "40-戴欧斯德 65%"]
        assert p._tab_labels[0].cget("background") == \
            _DEFAULT_COLORS["cost_badge"]            # 选中芯片亮蓝底
        assert p._tab_labels[0].cget("foreground") == "#ffffff"
        assert p._tab_labels[1].cget("background") == \
            _DEFAULT_COLORS["stat_sep"]              # 未选暗底
        assert p._tab_labels[1].cget("foreground") == \
            _DEFAULT_COLORS["stat_dim"]
        assert p._code_val == _CODE_B                # 默认选中相似度最高
        assert p._list_txt.get("1.0", "end-1c") == \
            "\n".join("".join(t for t, _tag in row) for row in _CARD_ROWS)
        p.select_tab(1)
        assert p._code_val == _CODE_A
        assert p._tab_labels[1].cget("background") == \
            _DEFAULT_COLORS["cost_badge"]            # 切换后芯片随选移动
        assert p._tab_labels[1].cget("foreground") == "#ffffff"
        assert p._tab_labels[0].cget("background") == \
            _DEFAULT_COLORS["stat_sep"]
        assert p._tab_labels[0].cget("foreground") == \
            _DEFAULT_COLORS["stat_dim"]
        p.select_tab(5)                              # 越界忽略
        assert p._code_val == _CODE_A
        p.select_tab(1)                              # 重复点击忽略
        assert p._code_val == _CODE_A
        p.update_matchup({})                         # 撤回 → 区清空+空态塌缩
        assert all(l.cget("text") == "" for l in p._tab_labels)
        assert p._code.cget("text") == ""
        assert p._list_txt.get("1.0", "end").strip() == ""
        assert p._body.winfo_manager() == ""         # 无候选: tab/卡表隐藏
        assert [l.cget("text") for l in p._style_labels] == ["", "", ""]
    finally:
        root.destroy()


def test_sidebar_panel_list_tags_seen_dimmed(ensure_display):
    """②火石样式 v2 分段配色: cost 徽标/legend★/seen 置灰/sb 注记各自
    tag 命中(行结构见 card_rows), 旧整行 tone tag 已退役。"""
    root = _mk_root()
    try:
        p = _mk_panel(root, _sidebar_cls())
        p.update_matchup(dict(_MATCHUP))
        ranges = p._list_txt.tag_ranges
        assert ranges("cost") and ranges("name")     # 费用芯片/卡名
        assert ranges("seen")                        # 已见牌置灰
        assert ranges("legend")                      # 传说★金色
        assert ranges("sb")                          # 备牌注记
        assert not ranges("dim") and not ranges("stat")   # 旧 tone 已退役
    finally:
        root.destroy()


def test_sidebar_panel_copy_deck_code(ensure_display):
    """②deck_code 可复制: 点击 → 剪贴板+dim 回执"已复制, 可粘贴";
    切 tab/换事件回执复位; 无候选时点击不动作不报错。"""
    root = _mk_root()
    try:
        p = _mk_panel(root, _sidebar_cls())
        p.update_matchup(dict(_MATCHUP))
        root.clipboard_clear()
        p._copy_code()
        assert root.clipboard_get() == _CODE_B
        assert p._copy_status.cget("text") == "已复制 ✓"
        p.select_tab(1)
        assert p._copy_status.cget("text") == ""     # 换候选回执复位
        p._copy_code()
        assert root.clipboard_get() == _CODE_A
        p.update_matchup({})                         # 新事件回执复位
        assert p._copy_status.cget("text") == ""
        p._copy_code()                               # 无候选: 不动作
        assert p._copy_status.cget("text") == ""
    finally:
        root.destroy()


def test_sidebar_panel_style_collapse_flow(ensure_display):
    """④折叠流: 流派阶段(无回合号/前3回合)展开; T4 起折叠成一行标题
    (advice 行隐藏, 疑似卡组 tab 不受影响); 点击展开后手动覆盖(后续回合
    不再自动收起); 局终 reset 回默认展开+清行。"""
    root = _mk_root()
    try:
        p = _mk_panel(root, _sidebar_cls())
        p.update_matchup(dict(_MATCHUP))
        assert p._style_title.cget("text") == "流派推荐 ▾"   # 留牌窗口: 展开
        assert all(_visible(l) for l in p._style_labels)
        p.observe_line("[T3·我] 打出 X")             # 前3回合: 仍展开
        assert p._style_title.cget("text") == "流派推荐 ▾"
        p.observe_line("[T4·对面] 打出 Y")           # T4 起: 折叠
        assert p._style_title.cget("text") == "流派推荐 ▸"
        assert not any(_visible(l) for l in p._style_labels)
        assert p._tab_labels[0].cget("text") == "奇迹德 90%"  # tab 常驻
        p._toggle_style()                            # 点击展开: 手动覆盖
        assert p._style_title.cget("text") == "流派推荐 ▾"
        assert all(_visible(l) for l in p._style_labels)
        p.observe_line("[T5·我] 打出 Z")             # 后续回合不再自动收起
        assert p._style_title.cget("text") == "流派推荐 ▾"
        p._toggle_style()                            # 再点收起
        assert p._style_title.cget("text") == "流派推荐 ▸"
        p.observe_line("[T2·我] x")                  # 无新折叠触发点: 不打扰
        assert p._style_title.cget("text") == "流派推荐 ▸"
        p.reset()
        assert p._style_title.cget("text") == "流派推荐 ▾"   # 回默认展开
        assert not any(_visible(l) for l in p._style_labels)
        p.update_matchup(dict(_MATCHUP))             # 新局(留牌窗口): 展开
        assert all(_visible(l) for l in p._style_labels)
        assert [l.cget("text") for l in p._style_labels] == \
            ["优先留解场", "中期控场面", "注意对手斩杀线"]
    finally:
        root.destroy()


def test_sidebar_panel_matchup_atomic_overwrite(ensure_display):
    """每事件全量覆写(最新事实): 换载荷即整体替换候选与流派行, 无残留。"""
    root = _mk_root()
    try:
        p = _mk_panel(root, _sidebar_cls())
        p.update_matchup(dict(_MATCHUP))
        p.update_matchup({"candidates": [
            {"archetype": "新流派", "similarity": 0.8, "deck_code": "NEW"}],
            "advice_lines": ["新打法"]})
        assert [l.cget("text") for l in p._tab_labels] == \
            ["新流派 80%", "", ""]
        assert p._code_val == "NEW"            # 代码存 _code_val 不展示
        assert [l.cget("text") for l in p._style_labels] == \
            ["新打法", "", ""]
    finally:
        root.destroy()


# ================= 整窗冒烟: poll 路由(withdraw, 定时销毁) =================

def _run_capture(monkeypatch, q, data_dir, after_ms=800):
    """冒烟跑完整窗(mainloop 定时销毁, withdraw 不扰前台), 关窗前抓取
    上区第一行/侧栏/流派区终态(沿 test_overlay_layout 同款模式)。"""
    from hsbot.config import Config
    from hsbot.overlay import OverlayWindow

    cfg = Config.load({"overlay_enabled": True, "overlay_topmost": False,
                       "data_dir": data_dir})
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
                holder["tabs"] = [l.cget("text")
                                  for l in win._sidebar._tab_labels]
                holder["code"] = win._sidebar._code_val
                holder["style_title"] = win._sidebar._style_title.cget("text")
                holder["style"] = [l.cget("text")
                                   for l in win._sidebar._style_labels]
            self.destroy()

        self.after(after_ms, _close)
        orig(self, n)

    monkeypatch.setattr(tk.Tk, "mainloop", mainloop_with_close)
    import time
    last = None
    for i in range(3):                 # tk DLL 初始化偶发抖动重试(同既有冒烟)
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


def test_poll_routes_stat_and_matchup(ensure_display, monkeypatch, tmp_path):
    """poll 路由: KIND_STAT → 顶部第一行+注记, kind='matchup_advice' →
    疑似卡组 tab+流派行; 队列排空(日志展示区已移除, 无行渲染面)。"""
    q = queue.Queue()
    q.put(("stat", "敌 40 │ 斩杀 0", "stat", dict(_STAT_FULL)))
    q.put(("matchup_advice", "疑似卡组: 奇迹德 90%", "", dict(_MATCHUP)))
    h = _run_capture(monkeypatch, q, str(tmp_path))
    assert q.empty()
    assert h["top"] == {"hp": "40", "armor": "+0", "deck": "40",
                        "left": "剩 37"}
    assert h["tabs"] == ["奇迹德 90%", "快攻猎 72%", "40-戴欧斯德 65%"]
    assert h["code"] == _CODE_B
    assert h["style_title"] == "流派推荐 ▾"
    assert h["style"] == ["优先留解场", "中期控场面", "注意对手斩杀线"]


def test_poll_turn_line_collapses_style_keeps_tabs(ensure_display, monkeypatch,
                                                   tmp_path):
    """④poll 路由: 链路行 "[T4·我]" 被回合观测解析 → 流派区折叠成一行
    标题; 疑似卡组 tab 全程常驻(不随折叠消失)。"""
    q = queue.Queue()
    q.put(("stat", "敌 40 │ 斩杀 0", "stat", dict(_STAT_FULL)))
    q.put(("matchup_advice", "疑似卡组: 奇迹德 90%", "", dict(_MATCHUP)))
    q.put(("chain", "[T4·我] 打出 火球术"))
    h = _run_capture(monkeypatch, q, str(tmp_path))
    assert q.empty()
    assert h["style_title"] == "流派推荐 ▸"
    assert h["style"] == ["", "", ""]
    assert h["tabs"] == ["奇迹德 90%", "快攻猎 72%", "40-戴欧斯德 65%"]


def test_poll_game_end_clears_all(ensure_display, monkeypatch, tmp_path):
    """局终: 顶部第一行/注记 + 侧栏(候选/流派/回合观测/手动展开)全部
    清空, 不残留上一局事实。"""
    q = queue.Queue()
    q.put(("stat", "敌 40 │ 斩杀 0", "stat", dict(_STAT_FULL)))
    q.put(("matchup_advice", "疑似卡组: 奇迹德 90%", "", dict(_MATCHUP)))
    q.put(("chain", "[T4·我] 打出 火球术"))
    q.put(("game_end", "──── 对局结束 ──── a=WON / b=LOST", "header"))
    h = _run_capture(monkeypatch, q, str(tmp_path))
    assert q.empty()
    assert h["idle"] == "等待对局开始…" and h["top"] == {}
    assert h["tabs"] == ["", "", ""] and h["code"] == ""
    assert h["style_title"] == "流派推荐 ▾"   # 新局默认展开态
    assert h["style"] == ["", "", ""]
