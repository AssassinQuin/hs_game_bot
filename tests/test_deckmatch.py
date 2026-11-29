"""T-2 军师对战提示(2026-11-29 升级): deckmatch 纯函数算例 + candidates.yaml
解析/回退 + render 环冒烟 + watcher 批尾挂点。

算例覆盖(任务要求):
  * 奇迹德已见黑市拍卖师(JAIL_718) → 命中, 且 candidates[0].decklist 含
    id/cost/name/count/sideboard 与 seen_ids 标注;
  * 战士霍格(JAIL_384)膨胀场景不崩且带 inflated_hint(相似度只用已见牌特征);
  * 无候选 → 职业键降级(matchups 职业映射, 都没有就不出);
  * candidates.yaml 手动格式解析(单条坏跳过/整体坏回退/文件为准/40 卡组);
  * render @chain_renderer("matchup_advice") 冒烟 + watcher 批尾派发/去重。
候选卡表用 tmp_path 现造 deck code(经真实卡表 dbf 映射), 与
data/knowledge/archetypes、data/knowledge/candidates.yaml 数据解耦; 真实
数据另设 skipif 存活性冒烟(目录缺失自动跳过, 不做内容断言)。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from hearthstone.enums import CardType, FormatType, Zone

from hsbot import deckmatch as dm
from hsbot.carddb import CardDB
from hsbot.config import Config
from hsbot.render import chain_line
from hsbot.watcher import GameScope, Watcher

# 事件 kind 固定字面量(任务契约: render 事件 kind 固定 "matchup_advice";
# 不从 hsbot.overlay 导入 —— overlay 正被并行侧栏任务改造, 测试只钉契约值)
KIND_MATCHUP = "matchup_advice"

from .conftest import mk_full, mk_heroes, mk_store

# 真实奇迹德卡表(与 data/knowledge/archetypes/奇迹德.yaml 同一代码):
# 含黑市拍卖师 JAIL_718×2 与激活 EX1_169×2
MIRACLE_CODE = ("AAEBAfHGBwL9jQaluwYO/gHTA4/2AuC+A/DUA7ClBK7ABNXSBIHUBIDKBp"
                "D0BpX0BqqvB4LaBwAA")
JAIL_718 = "JAIL_718"      # 黑市拍卖师(奇迹德签名引擎)
JAIL_384 = "JAIL_384"      # 破链灾星霍格(战吼复制套牌所有其他传说 → 牌库膨胀)
EX1_169 = "EX1_169"        # 激活(德鲁伊泛用牌)

# payload 契约(2026-11-29 升级, 侧栏消费方并行对齐; 第1轮修复补 id):
# 四键 + 候选五键 + decklist 条目五键
PAYLOAD_KEYS = {"candidates", "opponent_class", "inflated_hint", "advice_lines"}
CAND_KEYS = {"archetype", "similarity", "deck_code", "decklist", "seen_ids"}
DL_KEYS = {"id", "cost", "name", "count", "sideboard"}


@pytest.fixture(scope="module")
def real_carddb() -> CardDB:
    return CardDB(Path(__file__).resolve().parents[1] / "data" / "cache"
                  / "cards.zh.json")


def _code(carddb: CardDB, hero_cid: str, pairs, sideboards=None) -> str:
    """(card_id, 张数) 列表 → deck code(测试造候选卡表; 不校验职业合规 ——
    识别算法只比对卡表内容)。sideboards = [(card_id, 张数, 归属卡id)]。"""
    from hearthstone.deckstrings import write_deckstring
    cards = [(carddb.raw(cid)["dbfId"], n) for cid, n in pairs]
    sb = None
    if sideboards:
        sb = [(carddb.raw(c)["dbfId"], n, carddb.raw(o)["dbfId"])
              for c, n, o in sideboards]
    return write_deckstring(cards, [carddb.raw(hero_cid)["dbfId"]],
                            FormatType.FT_WILD, sideboards=sb)


def _profile(path: Path, name: str, cls: str, code: str,
             matchups: dict | None = None) -> None:
    path.write_text(yaml.safe_dump(
        {"name": name, "class": cls, "deck_code": code,
         "matchups": matchups or {}}, allow_unicode=True), encoding="utf-8")


@pytest.fixture()
def cands_dir(tmp_path, real_carddb) -> Path:
    """标准画像卡目录: 奇迹德(真码, 含 WARRIOR/DRUID 对局策略) + 泛用德
    (与奇迹德共享激活, 造并列第一) + 战士样本(含 JAIL_384×1, 造膨胀算例)。
    路径 = tmp data_dir/knowledge/archetypes —— watcher 挂点的取卡路径。"""
    d = tmp_path / "knowledge" / "archetypes"
    d.mkdir(parents=True)
    _profile(d / "奇迹德.yaml", "奇迹德", "DRUID", MIRACLE_CODE,
             {"WARRIOR": {"play": "更早启动; 未查到专项攻略(调研空白)"},
              "DRUID": {"play": "内战比马速"}})
    generic = _code(real_carddb, "HERO_06a",
                    [(EX1_169, 2), ("CS2_023", 2), ("CS2_005", 2)])
    _profile(d / "泛用德.yaml", "泛用德", "DRUID", generic)
    warrior = _code(real_carddb, "HERO_01a",
                    [(JAIL_384, 1)] + [(c, 2) for c in
                                       ("CS2_103", "CS2_105", "CS2_106",
                                        "CS2_108", "CS2_118", "CS2_124",
                                        "CS2_131", "CS2_141", "CS2_146",
                                        "CS2_155", "CS2_162", "CS2_168",
                                        "CS2_179")])
    _profile(d / "战士样本.yaml", "战士样本", "WARRIOR", warrior)
    return d


def _cand_file(path: Path, entries) -> None:
    """按用户手动维护格式写 candidates.yaml(条目 = 流派名 + deck_code)。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump({"candidates": entries}, allow_unicode=True)
    path.write_text("# 手动维护候选库\n" + body, encoding="utf-8")


# ================= candidates.yaml 装载(手动格式) =================

def test_load_candidates_file_parses_manual_format(tmp_path, real_carddb):
    """手动格式: 每条 流派名 + deck_code; 职业由 code 首英雄卡推导;
    单条坏(坏码/缺 name/非映射条目)只跳过该条。"""
    f = tmp_path / "knowledge" / "candidates.yaml"
    generic = _code(real_carddb, "HERO_06a", [(EX1_169, 2)])
    _cand_file(f, [
        {"name": "奇迹德", "deck_code": MIRACLE_CODE},
        {"name": "坏码流", "deck_code": "AAEBA!!!"},   # 解码必败
        {"deck_code": generic},                        # 缺 name
        "不是映射的条目",
        {"name": "泛用德", "deck_code": generic},
    ])
    cands = dm.load_candidates_file(f, real_carddb)
    assert cands is not None
    assert [(c.name, c.class_) for c in cands] == [("奇迹德", "DRUID"),
                                                   ("泛用德", "DRUID")]
    m = cands[0]
    assert m.deck_code == MIRACLE_CODE and m.decklist[JAIL_718] == 2
    assert m.size == 30


def test_load_candidates_file_structural_failures(tmp_path, real_carddb):
    """整体格式坏/缺失 → None(调用方回退画像卡); 合法空列表 → []
    (以文件为准=有意关闭识别)。"""
    assert dm.load_candidates_file(tmp_path / "不存在.yaml", real_carddb) is None
    bad = tmp_path / "knowledge"
    bad.mkdir(parents=True)
    (bad / "语法错.yaml").write_text("{oops: [", encoding="utf-8")
    assert dm.load_candidates_file(bad / "语法错.yaml", real_carddb) is None
    (bad / "顶层列表.yaml").write_text("- a\n- b\n", encoding="utf-8")
    assert dm.load_candidates_file(bad / "顶层列表.yaml", real_carddb) is None
    (bad / "无键.yaml").write_text("candidates_wrong: []\n", encoding="utf-8")
    assert dm.load_candidates_file(bad / "无键.yaml", real_carddb) is None
    (bad / "非列表.yaml").write_text("candidates: 42\n", encoding="utf-8")
    assert dm.load_candidates_file(bad / "非列表.yaml", real_carddb) is None
    ok_empty = bad / "空列表.yaml"
    _cand_file(ok_empty, [])
    assert dm.load_candidates_file(ok_empty, real_carddb) == []


def test_load_candidates_file_sideboard(tmp_path, real_carddb):
    """带 sideboard 的 deck code: sideboard 进匹配池与 size, decklist 投影
    sideboard=True。"""
    f = tmp_path / "knowledge" / "candidates.yaml"
    code = _code(real_carddb, "HERO_06a", [(EX1_169, 2), ("CS2_023", 2)],
                 sideboards=[(EX1_169, 1, EX1_169)])
    _cand_file(f, [{"name": "附随德", "deck_code": code}])
    (cands,) = [dm.load_candidates_file(f, real_carddb)]
    assert cands and cands[0].size == 4          # size=主卡组(膨胀baseline), sideboard 是牌库外随附牌
    assert cands[0].match_pool[EX1_169] == 3     # sideboard 进相似度匹配池(现出即证据)
    sb_entries = [e for e in cands[0].cards if e.sideboard]
    assert len(sb_entries) == 1 and sb_entries[0].count == 1


def test_resolve_candidates_file_wins(tmp_path, real_carddb, cands_dir):
    """双源决策: candidates.yaml 存在且格式合法 → 以文件为准; 画像卡列表
    恒返回(建议文本源, 与候选库两回事)。"""
    f = tmp_path / "knowledge" / "candidates.yaml"
    warrior = _code(real_carddb, "HERO_01a", [(JAIL_384, 1)])
    _cand_file(f, [{"name": "文件战士", "deck_code": warrior}])
    cands, profiles = dm.resolve_candidates(f, cands_dir, real_carddb)
    assert [c.name for c in cands] == ["文件战士"]
    assert {p.name for p in profiles} == {"奇迹德", "泛用德", "战士样本"}


def test_resolve_candidates_fallback(tmp_path, real_carddb, cands_dir):
    """文件缺失/整体格式坏 → 回退画像卡 codes; 合法空列表 → 以文件为准
    (候选库空, 识别关闭)。"""
    f = tmp_path / "knowledge" / "candidates.yaml"
    cands, profiles = dm.resolve_candidates(f, cands_dir, real_carddb)
    assert cands is profiles                     # 同一份画像卡列表
    assert {c.name for c in cands} == {"奇迹德", "泛用德", "战士样本"}
    (f.parent).mkdir(parents=True, exist_ok=True)
    f.write_text("{oops: [", encoding="utf-8")   # yaml 语法错
    cands2, _ = dm.resolve_candidates(f, cands_dir, real_carddb)
    assert {c.name for c in cands2} == {"奇迹德", "泛用德", "战士样本"}
    _cand_file(f, [])                            # 合法空列表: 不回退
    cands3, _ = dm.resolve_candidates(f, cands_dir, real_carddb)
    assert cands3 == []
    # 双源皆缺: 空表不崩(调用方走"未识别"降级)
    assert dm.resolve_candidates(tmp_path / "无", tmp_path / "无", real_carddb) \
        == ([], [])


# ================= 画像卡装载(建议文本源/回退源) =================

def test_load_candidates_tolerates_bad_files(tmp_path, real_carddb):
    d = tmp_path / "a"
    d.mkdir()
    _profile(d / "ok.yaml", "奇迹德", "DRUID", MIRACLE_CODE)
    _profile(d / "坏码.yaml", "戴欧斯德", "DRUID", "AAEBA!!!")   # 解码必败
    (d / "坏yaml.yaml").write_text("{oops: [", encoding="utf-8")
    (d / "README.txt").write_text("not yaml", encoding="utf-8")
    (d / "空壳.yaml").write_text(yaml.safe_dump({"name": "X"}),
                                 encoding="utf-8")               # 缺 class/code
    cands = dm.load_candidates(d, real_carddb)
    assert [c.name for c in cands] == ["奇迹德"]
    assert dm.load_candidates(tmp_path / "不存在", real_carddb) == []
    assert dm.load_candidates(tmp_path, real_carddb) == []       # 无 yaml 视为空


def test_candidate_size_is_decoded_truth(real_carddb, cands_dir):
    """size = deck_code 解码实测张数, 不是 yaml 手写声明(30/40 谎报防呆)。"""
    cands = dm.load_candidates(cands_dir, real_carddb)
    miracle = next(c for c in cands if c.name == "奇迹德")
    assert miracle.size == 30 and miracle.class_ == "DRUID"
    assert miracle.decklist[JAIL_718] == 2


# ================= 识别(HDT Advisor 同构, top-3) =================

def test_identify_miracle_druid_hits_on_auctioneer(real_carddb, cands_dir):
    """任务算例①: 奇迹德已见黑市拍卖师 → 命中(单张签名牌即可到 1.0)。"""
    hit = dm.identify("DRUID", [JAIL_718],
                      dm.load_candidates(cands_dir, real_carddb))
    assert hit is not None
    assert hit["candidate"].name == "奇迹德"
    assert hit["similarity"] == pytest.approx(1.0)


def test_identify_shared_generic_cards_is_ambiguous(real_carddb, cands_dir):
    """并列第一(已见牌两张候选卡表都全含)→ 不判流派: 说"疑似X"会误导。"""
    cands = dm.load_candidates(cands_dir, real_carddb)
    assert dm.identify("DRUID", [EX1_169], cands) is None


def test_identify_gates(real_carddb, cands_dir):
    cands = dm.load_candidates(cands_dir, real_carddb)
    assert dm.identify("DRUID", [], cands) is None               # 无已见牌
    assert dm.identify("", [JAIL_718], cands) is None            # 职业未知
    assert dm.identify("DRUID", ["UNKNOWN_XYZ"], cands) is None  # 零命中
    assert dm.identify("PRIEST", [EX1_169], cands) is None       # 无该职业候选
    # 已见牌大半不在候选卡表内 → 低于开口线, 诚实不判
    seen = [JAIL_718] + ["UNKNOWN_XYZ"] * 4
    assert dm.identify("DRUID", seen, cands) is None


# ================= 核心纯函数: 恒四键契约 + top-3 =================

def test_matchup_payload_contract(real_carddb, cands_dir):
    """payload 字段固定四键(侧栏消费方契约), 任一场景齐备; 候选/卡表条目
    键结构齐备。"""
    cands = dm.load_candidates(cands_dir, real_carddb)
    for opp_class, seen, my, dt in [
            ("DRUID", [JAIL_718], "奇迹德", 30),
            ("WARRIOR", [], "奇迹德", None),
            ("WARRIOR", [JAIL_384] * 31, "奇迹德", 30),
            ("PRIEST", ["X"], "", 30),
            ("DRUID", [], "不存在的流派", 30)]:
        p = dm.matchup(opp_class, seen, my, cands, deck_total=dt)
        assert set(p) == PAYLOAD_KEYS, (opp_class, seen)
        assert p["opponent_class"] == opp_class
        for c in p["candidates"]:
            assert set(c) == CAND_KEYS and c["deck_code"]
            for e in c["decklist"]:
                assert set(e) == DL_KEYS and e["count"] >= 1 and e["id"]


def test_matchup_miracle_auctioneer_decklist_details(real_carddb, cands_dir):
    """任务算例①(升级版): 奇迹德已见黑市拍卖师 → 命中且 decklist 含
    cost/name/count/seen 标注(费用/卡名取 cards.zh.json 真值)。"""
    profiles = dm.load_candidates(cands_dir, real_carddb)
    p = dm.matchup("DRUID", [JAIL_718], "奇迹德", profiles,
                   profiles=profiles)
    assert p["opponent_class"] == "DRUID"
    assert p["advice_lines"] == ["内战比马速"]     # 我方画像卡 matchups 职业键
    assert len(p["candidates"]) == 1
    c = p["candidates"][0]
    assert c["archetype"] == "奇迹德" and c["deck_code"] == MIRACLE_CODE
    assert c["similarity"] == pytest.approx(1.0)
    assert c["seen_ids"] == [JAIL_718]
    entries = {e["name"]: e for e in c["decklist"]}
    assert len(c["decklist"]) == len(profiles[0].decklist)   # 每张主卡组牌一条
    auctioneer = [e for e in c["decklist"]
                  if e["name"] == real_carddb.name(JAIL_718)]
    assert auctioneer and auctioneer[0]["count"] == 2 \
        and auctioneer[0]["sideboard"] is False \
        and auctioneer[0]["cost"] == real_carddb.cost(JAIL_718)
    assert auctioneer[0]["id"] == JAIL_718       # 条目 id 随投影(供侧栏 seen 判定)
    for e in entries.values():                   # 排序定型(费用缺失在后)
        assert isinstance(e["name"], str) and e["name"]


def test_candidate_view_decklist_ids_reach_sidebar_card_rows(real_carddb,
                                                             cands_dir):
    """生产→消费接缝(第1轮修复回归钉子): _candidate_view 投影的 decklist
    条目带 id, 侧栏 card_rows 的"已现身✓置灰"判定(条目 id ∈ seen_ids)
    在生产链路真实数据上可触发 —— 此前生产端只投影 cost/name/count/
    sideboard, 消费端无 id 不判 seen, 两端 mock 各自为政把断缝盖住
    (生产端 seen_ids 因此成为消费不到的死数据)。"""
    from hsbot.sidebar_format import card_rows
    profiles = dm.load_candidates(cands_dir, real_carddb)
    p = dm.matchup("DRUID", [JAIL_718], "奇迹德", profiles, profiles=profiles)
    cand = p["candidates"][0]
    rows = card_rows(cand["decklist"], cand["seen_ids"])
    name = real_carddb.name(JAIL_718)            # 黑市拍卖师
    # 卡牌行 v2 分段契约(2026-11-29 火石样式): seen tag = 已见置灰
    hits = [row for row in rows
            if any(name in text for text, _tag in row)
            and any(tag == "seen" for _text, tag in row)]
    assert hits, "生产链路 seen 标注未触发(生产端 decklist 条目缺 id?)"


def test_matchup_top3_ranked_desc(real_carddb):
    """top-3: 按相似度降序 ≤3 个(零命中不入榜); 第4名被截断。"""
    from hearthstone.deckstrings import parse_deckstring
    hero = "HERO_06a"

    def mk(name, pairs):
        code = _code(real_carddb, hero, pairs)
        cards, _h, _f, _sb = parse_deckstring(code)
        decklist = dm._map_cards(cards, real_carddb)
        return dm.Candidate(name, "DRUID", code, decklist, (),
                            dm._deck_view(decklist, (), real_carddb))

    cands = [mk("候A", [("CS2_023", 1), ("CS2_005", 1), ("CS2_108", 1)]),  # 3/4
             mk("候B", [("CS2_023", 1), ("CS2_005", 1), ("CS2_201", 1)]),  # 2/4
             mk("候C", [("CS2_023", 1), ("CS2_105", 1)]),                  # 1/4
             mk("候D", [("CS2_023", 1), ("CS2_106", 1)])]                  # 1/4 截断
    seen = ["CS2_023", "CS2_005", "CS2_108", "UNKNOWN_XYZ"]     # 4 张已见
    p = dm.matchup("DRUID", seen, "", cands)
    top = p["candidates"]
    assert [c["archetype"] for c in top] == ["候A", "候B", "候C"]
    sims = [c["similarity"] for c in top]
    assert sims == sorted(sims, reverse=True)                    # 降序
    assert sims[0] == pytest.approx(0.75) and sims[-1] == pytest.approx(0.25)
    assert top[0]["seen_ids"] == ["CS2_005", "CS2_023", "CS2_108"]
    assert top[-1]["seen_ids"] == ["CS2_023"]                    # 未全命中也带标注


def test_matchup_warrior_hogger_inflation(real_carddb, cands_dir):
    """任务算例②: 战士霍格膨胀场景不崩且带 inflated_hint。"""
    cands = dm.load_candidates(cands_dir, real_carddb)
    p = dm.matchup("WARRIOR", [JAIL_384] * 31, "奇迹德", cands, deck_total=30)
    assert p["inflated_hint"] is True
    assert p["candidates"] == []             # 31 张同名牌只命中 1 张 → 低于开口线
    assert p["opponent_class"] == "WARRIOR"
    # 抽穿膨胀牌库(候选卡表 14 张不同卡逐张×3=42 张已见): 相似度只用已见
    # 牌特征照样命中, 且已见 42 > 原始 30 → 膨胀标注兜住 "剩余=原始-已见"
    # 的不可靠算术
    warrior = next(c for c in cands if c.class_ == "WARRIOR")
    drained = [cid for cid, _n in warrior.decklist.items() for _ in range(3)]
    p2 = dm.matchup("WARRIOR", drained, "奇迹德", cands, deck_total=30)
    assert p2["candidates"] and p2["candidates"][0]["archetype"] == "战士样本"
    assert p2["candidates"][0]["similarity"] >= dm.SIM_MIN
    assert p2["inflated_hint"] is True


def test_matchup_no_matching_candidate_degrades_to_class_key(real_carddb,
                                                             cands_dir):
    """任务算例③: 无该职业候选 → 职业键降级(策略文本来自我方画像卡 matchups)。"""
    cands = [c for c in dm.load_candidates(cands_dir, real_carddb)
             if c.class_ == "DRUID"]
    profiles = dm.load_candidates(cands_dir, real_carddb)
    p = dm.matchup("WARRIOR", [], "奇迹德", cands, profiles=profiles)
    assert p["candidates"] == [] and p["opponent_class"] == "WARRIOR"
    assert p["advice_lines"] == ["更早启动; 未查到专项攻略(调研空白)"]
    # 我方画像卡也没有该职业键 → 无建议不硬编
    p2 = dm.matchup("DEMONHUNTER", [], "奇迹德", cands, profiles=profiles)
    assert p2["advice_lines"] == []
    # 我方流派名缺失(画像卡集也空) → 无画像无建议, 恒四键
    p3 = dm.matchup("WARRIOR", [], "", cands)
    assert set(p3) == PAYLOAD_KEYS and p3["advice_lines"] == [] \
        and p3["candidates"] == []


def test_matchup_identified_without_strategy_keeps_candidates(real_carddb,
                                                              cands_dir):
    """识别成立但我方画像卡缺/无职业键 → 候选事实照出(侧栏区2 原料),
    advice_lines 空(诚实, 不硬编策略)。"""
    p = dm.matchup("DRUID", [JAIL_718], "奇迹德", 
                   dm.load_candidates(cands_dir, real_carddb), profiles=[])
    assert p["candidates"] and p["candidates"][0]["archetype"] == "奇迹德"
    assert p["advice_lines"] == []


# ================= 对手已见牌采集(store 只读) =================

@pytest.fixture()
def st_and_more():
    st, _log = mk_store()
    mk_heroes(st)

    def mk_opp_ent(eid, cid, zone, ctype=CardType.MINION, creator=None,
                   steal=False):
        kw = dict(CARDTYPE=ctype.value, ZONE=zone.value, CONTROLLER=2)
        if creator is not None:
            kw["CREATOR"] = creator
        st.apply(mk_full(eid, cid, **kw))
        if steal:
            st.stolen_eids.add(eid)

    return st, mk_opp_ent


def test_opponent_seen_cards_filters(st_and_more):
    st, mk_opp_ent = st_and_more
    mk_opp_ent(20, JAIL_718, Zone.PLAY)               # 对手打出(已揭示)
    mk_opp_ent(21, EX1_169, Zone.HAND)                # 对手手牌被揭示(留牌/偷看)
    mk_opp_ent(22, "GEN_001", Zone.HAND, creator=5)   # 衍生牌 → 剔
    mk_opp_ent(23, "MY_LOST", Zone.PLAY, steal=True)  # 我方被偷本体 → 剔
    mk_opp_ent(24, "HEROPOWER_X", Zone.PLAY, ctype=CardType.HERO_POWER)
    seen = dm.opponent_seen_cards(st)
    assert seen.count(JAIL_718) == 1 and seen.count(EX1_169) == 1
    assert "GEN_001" not in seen and "MY_LOST" not in seen
    assert "HEROPOWER_X" not in seen
    assert "HERO_02a" not in seen                     # 英雄永不进已见牌


def test_opponent_class_from_hero(st_and_more):
    st, _ = st_and_more
    db = CardDB("/nonexistent/cards.json")            # 降级卡表 → 前缀表兜底
    assert dm.opponent_class(st, db) == "SHAMAN"      # HERO_02a


# ================= render 环冒烟 =================

def _evt(data):
    return {"kind": "matchup_advice", "actor": 2, "friendly": 1, "turn": 3,
            "data": data}


def _payload(**kw):
    base = {"candidates": [], "opponent_class": "", "inflated_hint": False,
            "advice_lines": []}
    base.update(kw)
    return base


def _cand(name, sim=1.0, code="AAEB"):
    return {"archetype": name, "similarity": sim, "deck_code": code,
            "decklist": [{"cost": 3, "name": "黑市拍卖师", "count": 2,
                          "sideboard": False}],
            "seen_ids": ["JAIL_718"]}


def test_render_matchup_advice_identified():
    line = chain_line(_evt(_payload(candidates=[_cand("奇迹德", 1.0)],
                                    opponent_class="DRUID",
                                    advice_lines=["内战比马速"])), None)
    assert line is not None
    assert "奇迹德: 内战比马速" in line and "[T3·对面]" in line


def test_render_matchup_advice_bare_line_without_strategy():
    """识别成立但无策略文本 → 裸行"疑似<流派>"(只陈述识别事实, 不编造建议;
    payload 是侧栏区2/3 原料, 判弃会连带断供侧栏)。"""
    line = chain_line(_evt(_payload(candidates=[_cand("奇迹德")],
                                    opponent_class="DRUID")), None)
    assert line is not None and "奇迹德" in line
    assert "策略" not in line.split("奇迹德", 1)[1]


def test_render_matchup_advice_degrades_to_class():
    line = chain_line(_evt(_payload(opponent_class="WARRIOR",
                                    advice_lines=["更早启动"])), None)
    assert "vs战士: 更早启动" in line


def test_render_matchup_advice_silent_without_anything():
    """未识别且无策略 → None 判弃: 事实已入 rich_events 不硬编。"""
    assert chain_line(_evt(_payload()), None) is None


# ================= watcher 批尾挂点(端到端) =================

def _watcher(tmp_path, real_carddb) -> tuple:
    cfg = Config.load({"overlay_enabled": False, "auto_training": False,
                       "data_dir": str(tmp_path)})
    msgs: list = []
    w = Watcher(cfg, real_carddb, out=msgs.append)
    w.match = GameScope(no=1)
    st, _log = mk_store()
    mk_heroes(st)
    w.match.gs = st
    w.state = "IN_GAME"
    return w, st, msgs


def _matchup_msgs(msgs) -> list:
    return [m for m in msgs if getattr(m, "kind", "") == KIND_MATCHUP and m.data]


def _druid_opp(st) -> None:
    """对手换德鲁伊英雄(HERO_06a → DRUID), 我方默认战士。"""
    st.apply(mk_full(5, "HERO_06a", CARDTYPE=CardType.HERO.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2, HEALTH=30))


def test_watcher_emits_matchup_advice_at_batch_tail(tmp_path, real_carddb,
                                                    cands_dir):
    """tmp data_dir 无 candidates.yaml → 回退画像卡目录(回退路径端到端);
    对手回合批尾派发, payload 四键契约+候选五键齐备。"""
    w, st, msgs = _watcher(tmp_path, real_carddb)
    _druid_opp(st)
    st.apply(mk_full(20, JAIL_718, CARDTYPE=CardType.MINION.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2))
    w._after_batch()                             # 对手回合批尾
    ms = _matchup_msgs(msgs)
    assert ms, "批尾未派发对战提示"
    m = ms[0]
    assert "奇迹德" in m.ui and "内战比马速" in m.ui   # <流派>: <策略>
    d = m.data
    assert set(d) == PAYLOAD_KEYS
    assert d["opponent_class"] == "DRUID" and d["inflated_hint"] is False
    assert d["advice_lines"] == ["内战比马速"]
    assert d["candidates"] and d["candidates"][0]["archetype"] == "奇迹德"
    assert d["candidates"][0]["similarity"] == pytest.approx(1.0)
    assert JAIL_718 in d["candidates"][0]["seen_ids"]
    for e in d["candidates"][0]["decklist"]:
        assert set(e) == DL_KEYS


def test_watcher_matchup_dedup_and_myturn_gate(tmp_path, real_carddb,
                                               cands_dir):
    w, st, msgs = _watcher(tmp_path, real_carddb)
    _druid_opp(st)
    st.apply(mk_full(20, JAIL_718, CARDTYPE=CardType.MINION.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2))
    w._after_batch()
    assert len(_matchup_msgs(msgs)) == 1
    # 全签名不变(同卡第二份现身: 相似度仍 1.0, top-3 榜不变)→ 零流量不重发
    st.apply(mk_full(21, JAIL_718, CARDTYPE=CardType.MINION.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2))
    w._after_batch()
    assert len(_matchup_msgs(msgs)) == 1
    # 我方回合批尾不派发(挂点=对手回合批尾/对手出牌批尾)
    st.current = st.friendly_key
    st.apply(mk_full(22, "CS2_029", CARDTYPE=CardType.MINION.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2))
    w._after_batch()
    assert len(_matchup_msgs(msgs)) == 1


def test_watcher_matchup_similarity_change_reemits(tmp_path, real_carddb,
                                                   cands_dir):
    """相似度变化(1.0 → 2/3: 新见一张卡表内+一张卡表外)→ 新签名重发:
    payload 无 remaining_hint 后, 匹配度/seen 标注的更新靠它。"""
    w, st, msgs = _watcher(tmp_path, real_carddb)
    _druid_opp(st)
    st.apply(mk_full(20, JAIL_718, CARDTYPE=CardType.MINION.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2))
    w._after_batch()
    assert len(_matchup_msgs(msgs)) == 1
    st.apply(mk_full(21, EX1_169, CARDTYPE=CardType.MINION.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2))
    st.apply(mk_full(22, "NOT_IN_ANY_DECK", CARDTYPE=CardType.MINION.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2))
    w._after_batch()
    ms = _matchup_msgs(msgs)
    assert len(ms) == 2
    assert ms[-1].data["candidates"][0]["similarity"] \
        == pytest.approx(2 / 3, abs=1e-4)          # 仍过开口线, 匹配度已变


def test_watcher_matchup_inflation_flip_reemits(tmp_path, real_carddb,
                                                cands_dir):
    """膨胀翻转(已见超出开局总数)→ 新签名重发一次, 不崩且带标注。"""
    w, st, msgs = _watcher(tmp_path, real_carddb)
    _druid_opp(st)
    st.opp_deck_total = 30
    st.apply(mk_full(20, JAIL_718, CARDTYPE=CardType.MINION.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2))
    w._after_batch()
    ms = _matchup_msgs(msgs)
    assert ms and ms[0].data["inflated_hint"] is False
    # 31 张额外黑市拍卖师 = 霍格式膨胀拷贝已现身(共 32 > 原 30)
    for i in range(21, 52):
        st.apply(mk_full(i, JAIL_718, CARDTYPE=CardType.MINION.value,
                         ZONE=Zone.PLAY.value, CONTROLLER=2))
    w._after_batch()
    ms2 = _matchup_msgs(msgs)
    assert len(ms2) == 2                          # 膨胀翻转 → 重发
    assert ms2[-1].data["inflated_hint"] is True
    assert ms2[-1].data["candidates"] == []       # 32 同名只命中 2 张 → 不判流派
    assert "vs德鲁伊: 内战比马速" in ms2[-1].ui   # 降级走职业键(画像卡有该键)


def test_watcher_matchup_degrade_class_line(tmp_path, real_carddb, cands_dir):
    """对手流派未识别(战士, 已见牌不在战士候选)→ 职业键降级 "vs战士: 策略"。"""
    w, st, msgs = _watcher(tmp_path, real_carddb)
    # 对手换成战士(镜像英雄): 默认 mk_heroes 对手是萨满(走无职业键静默用例)
    st.apply(mk_full(5, "HERO_01a", CARDTYPE=CardType.HERO.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2, HEALTH=30))
    st.apply(mk_full(20, "EX1_607", CARDTYPE=CardType.MINION.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2))   # 不在战士样本卡表
    w._after_batch()
    ms = _matchup_msgs(msgs)
    assert ms and "vs战士: 更早启动" in ms[0].ui
    assert ms[0].data["candidates"] == []
    assert ms[0].data["opponent_class"] == "WARRIOR"


def test_watcher_matchup_silent_without_class_key(tmp_path, real_carddb,
                                                  cands_dir):
    """我方画像卡无该职业键(萨满) → 事件静默(渲染判弃), 不硬编。"""
    w, st, msgs = _watcher(tmp_path, real_carddb)
    st.apply(mk_full(20, "CS2_103", CARDTYPE=CardType.MINION.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2))
    w._after_batch()
    assert _matchup_msgs(msgs) == []


def test_watcher_candidates_file_wins(tmp_path, real_carddb, cands_dir):
    """candidates.yaml 存在且合法 → 以文件为准(画像卡里的德鲁伊候选被
    文件覆盖): 德鲁伊对手不再识别, 降级走职业键。"""
    f = tmp_path / "knowledge" / "candidates.yaml"
    warrior = _code(real_carddb, "HERO_01a", [(JAIL_384, 1)])
    _cand_file(f, [{"name": "文件战士", "deck_code": warrior}])
    w, st, msgs = _watcher(tmp_path, real_carddb)
    _druid_opp(st)
    st.apply(mk_full(20, JAIL_718, CARDTYPE=CardType.MINION.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2))
    w._after_batch()
    ms = _matchup_msgs(msgs)
    assert ms and "vs德鲁伊: 内战比马速" in ms[0].ui
    assert ms[0].data["candidates"] == []         # 文件无德鲁伊候选 → 未识别


def test_my_archetype_falls_back_to_decklist_json(tmp_path, real_carddb,
                                                  cands_dir):
    """cfg.deck_name 缺失 → 回退 decklist.json 的 name(缺失返回 "", 不硬编)。"""
    w, st, msgs = _watcher(tmp_path, real_carddb)
    w.match.knowledge = None
    assert w._my_archetype_name() == "奇迹德"     # cfg 默认仍生效
    w.cfg.deck_name = ""
    assert w._my_archetype_name() == ""           # 无落盘 → 空串
    decks = tmp_path / "decks"
    decks.mkdir()
    (decks / "decklist.json").write_text(
        json.dumps({"name": "boarlock", "code": "AAEB", "cards": {}}),
        encoding="utf-8")
    assert w._my_archetype_name() == "boarlock"   # 上局落盘名兜底


# ================= 真实数据存活冒烟(缺失自动跳过) =================

def test_real_archetype_dir_smoke(real_carddb):
    root = Path(__file__).resolve().parents[1]
    d = root / "data" / "knowledge" / "archetypes"
    if not d.is_dir():
        pytest.skip("data/knowledge/archetypes 未就绪")
    cands = dm.load_candidates(d, real_carddb)
    assert cands, "真实画像卡目录一张都没装载"
    for c in cands:
        assert c.name and c.class_ and c.decklist
    hit = dm.identify("DRUID", [JAIL_718], cands)
    assert hit is not None and hit["candidate"].name == "奇迹德"


def test_real_candidates_file_smoke(real_carddb):
    """真实 candidates.yaml(预填4画像卡 code): 手动格式解析、职业推导、
    40 卡组支持、文件为准双源决策。"""
    root = Path(__file__).resolve().parents[1]
    f = root / "data" / "knowledge" / "candidates.yaml"
    d = root / "data" / "knowledge" / "archetypes"
    if not f.is_file():
        pytest.skip("data/knowledge/candidates.yaml 未就绪")
    cands, profiles = dm.resolve_candidates(f, d, real_carddb)
    by_name = {c.name: c for c in cands}
    assert {"奇迹德", "40-戴欧斯德", "boarlock", "铺场瞎"} <= set(by_name)
    assert by_name["奇迹德"].class_ == "DRUID"
    assert by_name["boarlock"].class_ == "WARLOCK"
    assert by_name["铺场瞎"].class_ == "DEMONHUNTER"
    assert by_name["40-戴欧斯德"].size == 40      # 40 卡组同样支持
    assert by_name["奇迹德"].size == 30
    for c in cands:                               # decklist 投影契约齐备
        assert c.deck_code and c.cards
        assert all(e.cost is not None or e.name == e.card_id
                   for e in c.cards)
    hit = dm.identify("DRUID", [JAIL_718], cands)  # 文件候选照样识别
    assert hit is not None and hit["candidate"].name == "奇迹德"
    # 画像卡目录仍为建议文本源(第1轮修复: 40-戴欧斯德 deck_code 已按
    # candidates.yaml 同源完整码补全, 4 张画像卡全部装载, 不再有
    # "Incorrect padding" 跳卡 —— 我方流派策略行恢复供给)
    assert {p.name for p in profiles} >= {"奇迹德", "40-戴欧斯德",
                                          "boarlock", "铺场瞎"}
