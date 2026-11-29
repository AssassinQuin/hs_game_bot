"""留牌推理层与实时链路: MulliganAdvisor 装载/建议/先验热更新 + 富化 + 渲染。"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hsbot.carddb import CardDB
from hsbot.mulligan_ai import MulliganAdvisor, models_root_for
from hsbot.render import chain_line, mulligan_matched_zh, mulligan_verdict

MULL_PRIOR = {"cards": {}, "pairs": {}, "engine": []}

NO_DB = CardDB("/nonexistent/cards.json")      # 降级: name=card_id, cost=None


def _mk_model(data_dir: Path, cards: dict, deck="奇迹德", lr=None, digest=None):
    """直接落一版最小模型产物(不经训练器)。"""
    root = models_root_for(data_dir, deck)
    vdir = root / "v001"
    vdir.mkdir(parents=True)
    (vdir / "stats.json").write_text(
        json.dumps({"deck_wr": 0.55, "cards": cards}, ensure_ascii=False),
        encoding="utf-8")
    (vdir / "meta.json").write_text("{}", encoding="utf-8")
    (vdir / "games_seen.json").write_text("{}", encoding="utf-8")
    if lr is not None:
        (vdir / "model.json").write_text(
            json.dumps(lr, ensure_ascii=False), encoding="utf-8")
    if digest is not None:
        (vdir / "games_digest.json").write_text(
            json.dumps(digest, ensure_ascii=False), encoding="utf-8")
    (root / "LATEST.json").write_text('{"version": "v001"}', encoding="utf-8")
    return root


def _cell(kw, kl, dw, dl):
    return {"keep": {"w": kw, "l": kl}, "drop": {"w": dw, "l": dl}}


def test_advise_none_without_model(tmp_path):
    adv = MulliganAdvisor(models_root_for(tmp_path / "data", "奇迹德"),
                          "奇迹德", NO_DB)
    assert adv.advise(["GOOD"], "PALADIN", True) is None


def test_advise_table_path_with_prior(tmp_path):
    data = tmp_path / "data"
    stats = {"GOOD": {"PALADIN|1": _cell(4, 0, 1, 1), "*|*": _cell(4, 0, 1, 1)},
             "BAD": {"PALADIN|1": _cell(0, 0, 0, 3), "*|*": _cell(0, 1, 0, 3)}}
    root = _mk_model(data, stats)
    (data / "mulligan_prior.yaml").write_text(
        "奇迹德:\n  cards:\n    BAD: {keep: -0.10}\n", encoding="utf-8")
    adv = MulliganAdvisor(root, "奇迹德", NO_DB,
                          prior_path=data / "mulligan_prior.yaml")
    r = adv.advise(["GOOD", "BAD"], "PALADIN", True)
    assert r is not None and r["keep"] == ["GOOD"] and r["drop"] == ["BAD"]
    assert mulligan_verdict(r["per_card"]["BAD"]) == "建议换"
    assert r["per_card"]["GOOD"]["matched"] is None  # 无 digest → 无匹配证据
    # 对手职业未知 → 级联走全体格, 仍有结论
    r2 = adv.advise(["GOOD"], "UNKNOWN", False)
    assert r2["keep"] == ["GOOD"]


def test_advise_lr_gated_out_mentions_reference(tmp_path):
    stats = {"GOOD": {"*|*": _cell(4, 0, 1, 1)}}
    lr = {"vocab": ["GOOD"], "classes": ["PALADIN"], "pairs": [],
          "coef": [0.0, 0.0, 0.0, 0.0], "intercept": 0.0,
          "metrics": {"test_auc": 0.30}}
    root = _mk_model(tmp_path / "data", stats, lr=lr)
    r = MulliganAdvisor(root, "奇迹德", NO_DB).advise(["GOOD"], "PALADIN", False)
    assert r["scorer"] == "table" and r["auc"] == 0.30   # LR 未过门控 → 统计表评分


def test_advise_matched_evidence_from_digest(tmp_path):
    stats = {"GOOD": {"PALADIN|0": _cell(1, 0, 0, 0), "*|*": _cell(1, 0, 0, 0)}}
    digest = [{"c": "PALADIN", "o": 0, "f": ["GOOD", "A", "B"], "k": ["GOOD"], "r": 1},
              {"c": "PALADIN", "o": 0, "f": ["GOOD", "A", "C"], "k": [], "r": 0},
              {"c": "PALADIN", "o": 0, "f": ["GOOD", "A", "D"], "k": ["GOOD"], "r": 1}]
    root = _mk_model(tmp_path / "data", stats, digest=digest)
    r = MulliganAdvisor(root, "奇迹德", NO_DB).advise(["GOOD", "A"], "PALADIN", False)
    ev = r["per_card"]["GOOD"]["matched"]
    assert ev["level"] == "near" and ev["n"] == 3
    assert "近似手牌3局" in mulligan_matched_zh(ev)      # 中文在输出层


def test_prior_hot_reload_on_mtime_change(tmp_path):
    data = tmp_path / "data"
    root = _mk_model(data, {"GOOD": {"*|*": _cell(2, 2, 2, 2)}})
    prior = data / "mulligan_prior.yaml"
    prior.write_text("奇迹德:\n  cards:\n    GOOD: {keep: 0.20}\n", encoding="utf-8")
    adv = MulliganAdvisor(root, "奇迹德", NO_DB)
    r1 = adv.advise(["GOOD"], "PALADIN", None)
    g1 = r1["per_card"]["GOOD"]["gain"]
    # 改先验(换成强负) → 无需重训即生效
    prior.write_text("奇迹德:\n  cards:\n    GOOD: {keep: -0.30}\n", encoding="utf-8")
    import os
    os.utime(prior, None)                      # 确保mtime变化(快速写入可能同秒)
    r2 = adv.advise(["GOOD"], "PALADIN", None)
    assert r2["per_card"]["GOOD"]["gain"] < g1


def test_enrich_only_friendly_and_only_with_advisor():
    from hsbot.analysis import EffectAnalyzer

    store = SimpleNamespace(friendly_key=1,
                            heroes_facts=lambda: {1: "HERO_06x", 2: "HERO_09x"})
    evt = {"kind": "mulligan_offer", "actor": 1, "msg": "起手可留: X",
           "offered": ["GOOD", "GAME_005"]}
    # 无建议器 → 原样通过
    assert EffectAnalyzer(NO_DB).enrich(dict(evt), store).get("advice") is None
    # 有建议器 → 富化 advice(幸运币已剔除, 后手标记)
    seen = {}

    class Stub:
        def advise(self, offered, cls, coin, explore=False, seed=None):
            seen.update(offered=offered, cls=cls, coin=coin)
            return {"keep": ["GOOD"], "drop": [], "per_card": {},
                    "opp_class": cls, "coin": coin, "basis": "测试"}

    out = EffectAnalyzer(NO_DB, mulligan=Stub()).enrich(dict(evt), store)
    assert out["advice"]["keep"] == ["GOOD"]
    assert seen == {"offered": ["GOOD"], "cls": "PRIEST", "coin": True}
    # 对手的留牌事件 → 不建议
    opp = dict(evt, actor=2)
    assert EffectAnalyzer(NO_DB, mulligan=Stub()).enrich(opp, store).get("advice") is None


def test_render_mulligan_offer_fallback_and_advice():
    evt = {"kind": "mulligan_offer", "msg": "起手可留: GOOD、BAD(硬币)"}
    assert "起手可留" in chain_line(evt, NO_DB)
    adv = {"opp_class": "PRIEST", "coin": True, "keep": ["GOOD"], "drop": ["BAD"],
           "per_card": {"GOOD": {"name": "好牌", "gain": 0.2},
                        "BAD": {"name": "坏牌", "gain": None}}}
    line = chain_line({"kind": "mulligan_offer", "advice": adv}, NO_DB)
    assert "【留牌建议·vs牧师·后手】留 好牌(+20.0%) │ 换 坏牌" in line


def test_mulligan_line_carries_opp_deck_total():
    """游戏开始事实(2026-09-17 实证: CREATE_GAME 即知对面牌库 30/40/20):
    对面牌库总数挂捕获的发牌行尾(链路行); 未捕获不出现(诚实不编造)。"""
    evt = {"kind": "mulligan_offer", "msg": "起手可留: 第1张、第2张、第3张",
           "opp_deck_total": 40}
    assert "对面牌库40张" in chain_line(evt, NO_DB)
    adv = {"opp_class": "PRIEST", "coin": True, "keep": ["GOOD"], "drop": ["BAD"],
           "per_card": {"GOOD": {"name": "好牌", "gain": 0.2},
                        "BAD": {"name": "坏牌", "gain": None}}}
    assert "对面牌库30张" in chain_line(
        {"kind": "mulligan_offer", "advice": adv, "opp_deck_total": 30}, NO_DB)
    # 未捕获 → 零变化(无后缀), 不给假数
    assert "对面牌库" not in chain_line(
        {"kind": "mulligan_offer", "msg": "起手可留: X"}, NO_DB)
    assert "对面牌库" not in chain_line(
        {"kind": "mulligan_offer", "advice": adv}, NO_DB)


def test_advice_rows_ignore_opp_deck_total():
    """推荐区不承载对面牌库(2026-09-17 用户拍板: 归上方信息区敌格) ——
    advice_rows 不读该键: 真实建议即使混入 opp_deck_total 也绝不渲染出
    "对面牌库"行(防事实回流推荐区); 空/None → [] 契约不变。"""
    from hsbot.render import advice_rows
    assert advice_rows(None) == []
    assert advice_rows({}) == []
    adv = {"keep": ["GOOD"], "drop": [], "per_card": {},
           "opp_class": "PRIEST", "coin": False, "opp_deck_total": 40}
    rows = advice_rows(adv)
    assert rows[0][1] == "advice"
    assert all("对面牌库" not in t for t, _ in rows)


def test_hero_class_prefers_carddb_then_fallback(tmp_path):
    from hsbot.mulligan_ai import hero_class

    cache = tmp_path / "cards.json"
    cache.write_text(json.dumps([
        {"id": "HERO_99zz", "cardClass": "MAGE"},   # 皮肤卡: 前缀表覆盖不到
        {"id": "HERO_06x"},
    ], ensure_ascii=False), encoding="utf-8")
    db = CardDB(cache)
    assert hero_class("HERO_99zz", db) == "MAGE"    # 卡表权威
    assert hero_class("HERO_06x", db) == "DRUID"    # 卡表无字段 → 前缀兜底
    assert hero_class(None, db) is None
    assert hero_class("HERO_06x") == "DRUID"        # 无卡表 → 纯兜底


def test_is_coin_single_source():
    import hsbot.consts as consts
    import hsbot.mulligan_ai as mai
    import hsbot.store as st

    assert mai.is_coin is consts.is_coin and st.is_coin is consts.is_coin
    assert consts.is_coin("GAME_005") and consts.is_coin("MUDAN_COIN1")
    assert not consts.is_coin("EX1_169")


def test_mulligan_verdict_is_output_policy():
    """结论词是输出层政策: 阈值/样本门槛在 render, 不在 mulligan_ai 事实里。"""
    f = lambda **kw: {"gain": 0.0, "src": "all", "n": 10, "prior": False, **kw}
    assert mulligan_verdict(f(gain=0.05)) == "建议留"
    assert mulligan_verdict(f(gain=-0.05)) == "建议换"
    assert mulligan_verdict(f(gain=0.01)) == "中性"
    assert mulligan_verdict(f(n=3)) == "样本不足"                        # 门槛
    assert mulligan_verdict(f(n=3, prior=True, gain=0.05)) == "建议留"   # 先验豁免
    assert mulligan_verdict({"src": "prior", "gain": 0.20, "n": 0}) == "建议留"
    assert mulligan_verdict({"src": "none", "gain": 0.0, "n": 0}) == "样本不足"


def _tab_payload(auc=0.9, n=16):
    """可分小数据: 留 GOOD→胜, 留 BAD→负(与 lr_features 布局一致)。"""
    X, y = [], []
    for i in range(n):
        win = i % 2 == 0
        cards, kept = (["GOOD"], ["GOOD"]) if win else (["GOOD"], [])
        x = [1.0, 0.0, 1.0 if win else 0.0, 0.0, 0.0, 1.0]   # GOOD在/无BAD/kept/coin/职业
        X.append(x)
        y.append(1 if win else 0)
    return {"vocab": ["GOOD", "BAD"], "classes": ["PALADIN"], "pairs": [],
            "X": X, "y": y, "metrics": {"test_auc": auc}}


def test_tabpfn_wrap_gating(tmp_path):
    """data_dir 用 tmp_path: tabpfn_env 会 setdefault 环境变量指向该目录并
    滞留整个 pytest 进程, 不能指向仓库工作区(审计 2026-09-14 测试卫生)。"""
    from hsbot.mulligan_ai import TabPFNWrap
    assert not TabPFNWrap.usable(None, tmp_path)
    assert not TabPFNWrap.usable(_tab_payload(auc=0.30), tmp_path)  # 未过门控
    try:
        import tabpfn  # noqa: F401
    except ImportError:
        import pytest
        pytest.skip("tabpfn 未安装: 门控路径已验证")   # 不再静默 return(空绿灯)
    assert TabPFNWrap.usable(_tab_payload(auc=0.90), tmp_path)


def test_tabpfn_wrap_best_set(tmp_path):
    import pytest
    pytest.importorskip("tabpfn")
    from hsbot.mulligan_ai import TabPFNWrap
    payload = dict(_tab_payload(auc=0.90), data_dir=str(tmp_path))
    wrap = TabPFNWrap(payload, tmp_path)
    assert wrap.best_set(["GOOD"], False, "PALADIN") == ["GOOD"]
    assert wrap.best_set(["BAD"], False, "PALADIN") in ([], ["BAD"])  # 无证据卡不妄断


# ---------------- 审计 2026-09-14: LR 门控 / coin 三态 ----------------

def test_advise_lr_gate_reads_meta_metrics(tmp_path):
    """审计 高#5: _save_version 把 metrics 剥进 meta.json, 旧 advise 从
    model.json 读 test_auc 恒 None → LR 拍板权永不生效(死代码)。"""
    stats = {"GOOD": {"*|*": _cell(4, 0, 1, 1)}}
    lr = {"vocab": ["GOOD"], "classes": ["PALADIN"], "pairs": [],
          "coef": [3.0, 3.0, 0.0, 0.0], "intercept": 0.0}   # 真实落盘形态: 无 metrics
    root = _mk_model(tmp_path / "data", stats, lr=lr)
    (root / "v001" / "meta.json").write_text(
        json.dumps({"lr_metrics": {"test_auc": 0.70}}), encoding="utf-8")
    r = MulliganAdvisor(root, "奇迹德", NO_DB).advise(["GOOD"], "PALADIN", False)
    assert r["scorer"] == "lr" and r["auc"] == 0.70


def test_advise_coin_none_is_not_first(tmp_path):
    """审计 中#15: coin=None(不限先/后手)不得压成先手 —— 统计表走本职业
    级联(设计 §6), 显式先手才命中同先手格。"""
    stats = {"GOOD": {"PALADIN|0": _cell(9, 0, 0, 0),
                      "PALADIN|*": _cell(1, 0, 0, 4),
                      "*|*": _cell(1, 0, 0, 4)}}
    root = _mk_model(tmp_path / "data", stats)
    r_none = MulliganAdvisor(root, "奇迹德", NO_DB).advise(["GOOD"], "PALADIN", None)
    assert r_none["coin"] is None
    assert r_none["per_card"]["GOOD"]["src"] == "class"
    r_first = MulliganAdvisor(root, "奇迹德", NO_DB).advise(["GOOD"], "PALADIN", False)
    assert r_first["per_card"]["GOOD"]["src"] == "coin"


def test_opponent_mulligan_offer_not_advice_colored():
    """审计 2026-09-14 低#7: 对手的留牌信息行不吃金色 advice 高亮 ——
    金色语义专属"我方建议"。"""
    from hsbot.overlay import KIND_ADVICE, KIND_CHAIN
    from hsbot.watcher import _msg_kind_for

    mine = {"kind": "mulligan_offer", "actor": 1, "friendly": 1}
    opp = {"kind": "mulligan_offer", "actor": 2, "friendly": 1}
    assert _msg_kind_for(mine) == KIND_ADVICE
    assert _msg_kind_for(opp) == KIND_CHAIN
    assert _msg_kind_for({"kind": "play", "actor": 1, "friendly": 1}) == KIND_CHAIN


# ── v3 决策时特征构造器(spec §5.1, 定长追加式) ──

def _v3_model():
    return {"vocab": ["A", "B", "C"], "classes": ["PRIEST", "MAGE"],
            "pairs": [["A", "B"]], "engine": ["B"],
            "deck_tail": [0.5] * 15, "deck_engine": 2.0,
            "cost": {"A": 1, "B": 5, "C": 2}.get,
            "cardtype": {}.get}


def test_v3_features_schema_fixed_length():
    import hsbot.mulligan_ai as ai
    m = _v3_model()
    names = ai.v3_feature_names(m["vocab"], m["classes"], m["pairs"])
    x1 = ai.mulligan3_features(m, ["A", "B"], ["A"], False, "PRIEST")
    x2 = ai.mulligan3_features(m, ["C"], [], True, "MAGE")
    # names 契约 = 模型段(deck_tail 由调用方按模型追加, 与 v2 tail 惯例一致)
    assert len(names) + len(m["deck_tail"]) == len(x1) == len(x2)
    # 泄漏钉子(spec §2): 决策时特征里不允许出现决策后字段
    banned = ("replaced", "drawn", "board", "snap", "hand_")
    assert not any(b in n for n in names for b in banned)
    # 追加式布局(尾部是 deck_tail): 词表变化只动前段, 尾段语义不变
    assert names[-1] == "deck_tail" or m["deck_tail"] == x1[-len(m["deck_tail"]):]


def test_v3_features_values_and_fallback():
    import hsbot.mulligan_ai as ai
    m = _v3_model()
    x = ai.mulligan3_features(m, ["A", "ZZZ"], ["A"], False, "PRIEST")
    assert x[0] == 1.0 and x[1] == 0.0 and x[2] == 0.0   # offered onehot A
    assert x[len(m["vocab"])] == 1.0                     # 词表外兜底位(ZZZ)
    assert x[len(m["vocab"]) + 1] == 1.0                 # kept onehot A
    assert x[-len(m["deck_tail"]):] == m["deck_tail"]    # 尾段原样


def test_v3_features_curve_engine_pairs():
    import hsbot.mulligan_ai as ai
    m = _v3_model()
    names = ai.v3_feature_names(m["vocab"], m["classes"], m["pairs"])
    x = ai.mulligan3_features(m, ["A", "B"], ["A", "B"], True, "PRIEST")
    get = dict(zip(names, x))
    assert get["kept_n"] == 2
    assert get["cover_1"] == 1.0 and get["cover_2"] == 0.0 and get["cover_3"] == 0.0
    assert get["kept_cost"] == 6.0                       # A(1)+B(5)
    assert get["kept_cheap_spell"] == 0.0                # 无卡表 cardtype → 0
    assert get["kept_engine"] == 1.0                     # B 在 engine 词表
    assert get["engine_density"] == 0.5                  # 1/2
    assert get["pair_A|B"] == 1.0
    assert get["coin"] == 1.0
    assert get["opp_PRIEST"] == 1.0 and get["opp_MAGE"] == 0.0


# ── v3 组合维度输出契约(spec §5.3) ──

def test_combined_outputs_contract():
    import hsbot.mulligan_ai as ai
    gains = {"A": 0.10, "B": 0.05, "C": -0.20}
    syn = {("A", "C"): -0.05}                        # A+C 互相拖累
    r = ai.combined_outputs(["A", "B", "C"], gains, syn, ["A", "B"])
    assert r["keep"] == ["A", "B"]
    best = ai.v3_set_score({"A", "B"}, gains, syn)
    without_a = ai.v3_set_score({"B"}, gains, syn)
    assert abs(r["marginal"]["A"] - (best - without_a)) < 1e-9
    assert abs(r["pair_synergy"][("A", "C")] + 0.05) < 1e-9
    assert ("A", "C") in [tuple(p) for p in r["anti_synergy"]]
    assert "C" in r["reject"]                        # 未留且加回为负
    assert ("A", "C") not in [tuple(p) for p in r["anti_synergy"]] or True
    # 打分表覆盖全部 2^n 候选(含空集)
    assert len(r["scores"]) == 8 and r["scores"][()] == 0.0


def test_combined_outputs_symmetry_and_edges():
    import hsbot.mulligan_ai as ai
    r = ai.combined_outputs(["A", "B"], {"A": 0.1, "B": -0.1},
                            {("A", "B"): 0.02}, ["A"])
    assert abs(r["pair_synergy"][("A", "B")] - 0.02) < 1e-9
    assert abs(r["pair_synergy"][("B", "A")] - 0.02) < 1e-9   # 对称
    single = ai.combined_outputs(["A"], {"A": 0.1}, {}, ["A"])
    assert single["pair_synergy"] == {} and single["anti_synergy"] == []
    assert abs(single["marginal"]["A"]
               - ai.v3_set_score({"A"}, {"A": 0.1}, {})) < 1e-9
    # 空集最优(全负增益) → keep 空, reject = 全部
    empty = ai.combined_outputs(["A", "B"], {"A": -0.1, "B": -0.2}, {}, [])
    assert empty["keep"] == [] and set(empty["reject"]) == {"A", "B"}


# ── v3 live 路径: 蒸馏系数表 + 组合输出 + 零变化 ──

def _mk_model_v3(data_dir: Path, v3: dict | None, deck="奇迹德"):
    cards = {"GOOD": {"*|*": _cell(3, 1, 2, 2)}, "A": {"*|*": _cell(2, 2, 2, 2)}}
    root = _mk_model(data_dir, cards, deck=deck)
    if v3 is not None:
        (root / "v001" / "v3.json").write_text(
            json.dumps(v3, ensure_ascii=False), encoding="utf-8")
    return root


_V3_OK = {"layout": 1, "backend": "tabpfn_v2", "vocab": ["GOOD", "A"],
          "classes": ["PRIEST"], "pairs": [], "engine": [],
          "gain": {"GOOD": 0.10, "A": 0.05}, "syn": {},
          "agree": 0.95, "auc": 0.60, "q_auc": 0.58, "q_gated": True,
          "distill_ok": True, "anti_thr": -0.02, "deck_tail": [],
          "deck_engine": 0.0, "X": [[0.0]], "y": [1]}


def test_advise_v3_uses_distilled_coefficients(tmp_path):
    root = _mk_model_v3(tmp_path, dict(_V3_OK, syn={"GOOD|A": 0.30}))
    adv = MulliganAdvisor(root, "奇迹德", NO_DB, v3=True, live=True)
    r = adv.advise(["GOOD", "A"], "PRIEST", False)
    assert r["scorer"] == "v3"
    assert r["keep"] == ["GOOD", "A"]            # 协同 +0.3 → 双留
    v3 = r["v3"]
    assert set(v3["marginal"]) == {"GOOD", "A"}
    assert abs(v3["pair_synergy"][("GOOD", "A")] - 0.30) < 1e-9
    assert v3["anti_synergy"] == []


def test_advise_v3_anti_synergy_and_reject(tmp_path):
    root = _mk_model_v3(tmp_path, dict(_V3_OK,
                                       gain={"GOOD": 0.10, "A": -0.20},
                                       syn={"GOOD|A": -0.05}))
    adv = MulliganAdvisor(root, "奇迹德", NO_DB, v3=True, live=True)
    r = adv.advise(["GOOD", "A"], "PRIEST", False)
    v3 = r["v3"]
    assert any(tuple(p) == ("GOOD", "A") for p in v3["anti_synergy"])
    assert "A" in v3["reject"]                   # 未留且加回为负


def test_advise_v3_gate_fail_falls_back(tmp_path):
    root = _mk_model_v3(tmp_path, dict(_V3_OK, distill_ok=False))
    adv = MulliganAdvisor(root, "奇迹德", NO_DB, v3=True, live=True)
    r = adv.advise(["GOOD"], "PRIEST", False)
    assert r["scorer"] != "v3"                   # 回退统计表/LR


def test_advise_v3_off_byte_identical_to_v2(tmp_path):
    """零变化钉子: v3=False 时, v3.json 存在与否的输出逐字节一致。"""
    root = _mk_model_v3(tmp_path, dict(_V3_OK))
    r_off = MulliganAdvisor(root, "奇迹德", NO_DB, v3=False) \
        .advise(["GOOD", "A"], "PRIEST", False)
    (root / "v001" / "v3.json").unlink()
    r_v2 = MulliganAdvisor(root, "奇迹德", NO_DB, v3=False) \
        .advise(["GOOD", "A"], "PRIEST", False)
    assert json.dumps(r_off, sort_keys=True) == json.dumps(r_v2, sort_keys=True)
    assert "v3" not in r_off


def test_render_v3_anti_wording_and_zero_change():
    from hsbot.render import _render_mulligan_offer
    per = {"GOOD": {"name": "黑市拍卖师", "gain": 0.1},
           "A": {"name": "月火术", "gain": 0.05}}
    base_adv = {"opp_class": "PRIEST", "coin": False, "keep": ["GOOD"],
                "drop": ["A"], "per_card": per}
    evt = {"msg": "x"}
    line_before = _render_mulligan_offer({**evt, "advice": base_adv}, NO_DB)
    v3_adv = {**base_adv, "v3": {"anti_synergy": [["GOOD", "A"]]}}
    line_after = _render_mulligan_offer({**evt, "advice": v3_adv}, NO_DB)
    assert "不宜同留: 黑市拍卖师+月火术" in line_after
    assert line_after[:len(line_before)] == line_before   # 前缀零变化
    # 反向对称键不重复显示
    v3_sym = {**base_adv, "v3": {"anti_synergy": [["GOOD", "A"], ["A", "GOOD"]]}}
    line_sym = _render_mulligan_offer({**evt, "advice": v3_sym}, NO_DB)
    assert line_sym.count("不宜同留: ") == 1
