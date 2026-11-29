"""对手流派识别(top-3)+ 流派对战提示(T-2 军师新能力, 2026-11-29 升级)—— 纯函数模块。

职责边界(2026-09-13 分层纪律的延伸):
  deckmatch(本层)  候选库装载(candidates.yaml 双源决策)+ 已见牌×候选卡表
                   相似度识别 + 对战建议事实编排;
  analysis         enrich 编排入口(何时富化/装载缓存), 不实现流派逻辑;
  render           @chain_renderer("matchup_advice") 措辞, 结论词归 render;
  store            只读(采集对手已见牌走 store 查询, 本层不写任何状态)。

算法(HDT Advisor 同构): 已见牌与每张候选卡表求相似度, 取相似度 top-3
(≤3 个, 降序)展示, top-1 过门控后作"疑似<流派>"判定。
相似度 = 已见牌落入该卡表的张数 / 已见总张数 —— 分母只吃已见牌特征,
与候选规模/剩余算术完全无关。

霍格约束(JAIL_384 破链灾星霍格: 战吼复制套牌中所有其他传说牌 → 对手牌库
可膨胀到 30+/40+, "剩余 = 原始 − 已见" 算术不可靠):
  * 相似度只用已见牌特征(上式分母), 牌库膨胀不进公式;
  * "剩余=原始−已见"算术不进 payload —— 膨胀只出 inflated_hint 标注,
    判据 = 已见张数超出"应有张数"这类物理不可能信号(应有张数取开局牌库
    总数事实 / 命中候选卡表真值张数), 不依赖剩余算术。

候选库双源(2026-11-29 升级): 识别原料从画像卡目录改为用户手动维护的
data/knowledge/candidates.yaml(每条 流派名 + deck_code, 40 卡组同样支持,
职业由 code 首英雄推导); 文件存在且整体格式合法 → 以文件为准; 缺失/整体
格式坏 → 回退画像卡目录 codes。画像卡目录恒另路装载 —— 它是"我方流派"
对战策略文本源(matchups 节), 与候选库是两回事。
"""
from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from hearthstone.enums import Zone

from .consts import SIM_MIN      # 识别开口线(收编 consts.py, 第1轮审计)

log = logging.getLogger(__name__)

# ---- 本模块常量(单模块使用, 留原地; 收编标准见 consts.py docstring) ----

# 画像卡目录(data_dir 下的固定约定路径, 与 data/knowledge/archetypes/*.yaml
# 现状一致; 画像卡是人工维护的数据文件, 非 schema 配置)
ARCHETYPE_SUBDIR = Path("knowledge") / "archetypes"

# 候选卡组库(2026-11-29 升级): 用户手动维护的单文件, data_dir 下固定约定
# 路径; 存在即以文件为准, 缺失/整体格式坏回退画像卡(见 resolve_candidates)
CANDIDATES_FILENAME = Path("knowledge") / "candidates.yaml"

# 识别展示取相似度前 N 个候选(2026-11-29 需求定死 top-3: 侧栏区2 展示上限,
# 数据契约与消费方并行对齐, 不做配置)
TOP_N = 3

# 对手已见牌采集的区集: 手牌(换牌/偷牌揭示)/场上/墓地/奥秘/牌库(探底揭示)
# —— 与 knowledge.rebuild 的台账区集同口径
_SEEN_ZONES = (Zone.HAND, Zone.PLAY, Zone.GRAVEYARD, Zone.SECRET, Zone.DECK)


@dataclass(frozen=True)
class CandidateCard:
    """候选卡表单卡的机读投影(cost/name 装载时由卡表定型, 纯函数不再查表)。"""
    card_id: str
    cost: int | None
    name: str
    count: int
    sideboard: bool = False


@dataclass(frozen=True)
class Candidate:
    """一张候选卡组(画像卡或 candidates.yaml 条目)的机读投影
    (name 即"流派名", 与我方 deck_name 精确匹配)。"""
    name: str
    class_: str                      # CLASS 英文标签(WARRIOR/DRUID/...)
    deck_code: str                   # 原始卡组代码(payload 契约字段)
    decklist: dict[str, int] = field(default_factory=dict)   # 主卡组 card_id → 张数
    sideboard: tuple = field(default_factory=tuple)          # ((card_id, 张数), ...) 主卡组外随附牌
    cards: tuple = field(default_factory=tuple)              # (CandidateCard, ...) 机读投影(装载时定型)
    raw: dict = field(default_factory=dict)                  # 原始 yaml(建议文本源)

    @property
    def size(self) -> int:
        """主卡组真值张数 = 开局牌库应有张数(deck_code 解码实测, 非 yaml size
        手写声明 —— 30/40 谎报防呆; 膨胀判据的"应有张数"基准)。sideboard
        不计: 它是"牌库外随附牌"(如乐队经理带的 3 张), 不在开局牌库里。"""
        return sum(self.decklist.values())

    @property
    def match_pool(self) -> dict[str, int]:
        """相似度匹配池 = 主卡组 + sideboard(sideboard 牌同为该卡组已声明
        组成, 对手现出即是证据)。"""
        pool = dict(self.decklist)
        for cid, n in self.sideboard:
            pool[cid] = pool.get(cid, 0) + n
        return pool


# ================= 装载(容错: 坏一张跳一张, 绝不抛) =================

def dir_signature(dir_path) -> tuple:
    """画像卡目录文件签名 ((文件名, mtime_ns, size)...): 调用方缓存的失效
    判据 —— enrich 每批尾都要查候选, 不能每次重读 yaml(坏卡的 WARNING
    会刷屏); 文件签名变化自动重载, 人工编辑画像卡无需重启。
    目录缺失归 ("missing",) 单值(缺失态同样可缓存)。"""
    p = Path(dir_path)
    if not p.is_dir():
        return ("missing",)
    sigs = []
    for f in p.glob("*.yaml"):
        st = f.stat()
        sigs.append((f.name, st.st_mtime_ns, st.st_size))
    return tuple(sorted(sigs))


def file_signature(path) -> tuple:
    """候选库单文件签名 (mtime_ns, size)(与 dir_signature 同失效判据理由);
    缺失归 ("missing",) 单值(缺失态同样可缓存)。"""
    p = Path(path)
    if not p.is_file():
        return ("missing",)
    st = p.stat()
    return (st.st_mtime_ns, st.st_size)


def _map_cards(pairs, carddb) -> dict[str, int]:
    """[(dbfId, 张数)] → {card_id: 张数}。单张映射失败(卡表过旧缺新卡)只缺
    该张: 相似度口径是"已见命中率", 缺一张只影响该张命中, 不至于整卡作废
    (如 boarlock 的恩佐斯); 全部映射不出 → {}(调用方照坏条目处理)。"""
    out: dict[str, int] = {}
    if carddb is None:
        return out
    for dbf, n in pairs:
        cid = carddb.id_from_dbf(dbf)
        if cid:
            out[cid] = out.get(cid, 0) + n
    return out


def _deck_view(decklist: dict[str, int], sideboard, carddb) -> tuple:
    """(主卡组 ∪ sideboard) → (CandidateCard, ...), 按(费用缺失在后, 费用,
    卡名, 卡号)排序定型。费用/卡名取卡表(cards.zh.json), 卡表缺该卡 →
    cost=None / name=card_id(诚实缺省, 不编造)。"""
    def one(cid, n, sb: bool) -> CandidateCard:
        c = carddb.raw(cid) if carddb is not None else None
        cost = c.get("cost") if c else None
        name = (c.get("name") or cid) if c else cid
        return CandidateCard(cid, cost, str(name), int(n), sb)
    cards = [one(cid, n, False) for cid, n in decklist.items()] \
        + [one(cid, n, True) for cid, n in sideboard]
    cards.sort(key=lambda cc: (cc.cost is None,
                               cc.cost if cc.cost is not None else 0,
                               cc.name, cc.card_id))
    return tuple(cards)


def load_candidates(dir_path, carddb) -> list[Candidate]:
    """画像卡目录 → 候选卡表(2026-11-29 起兼作回退源与"我方流派"建议
    文本源)。单文件缺失/解析失败/deck_code 解码失败/关键字段缺失只
    WARNING 跳过该卡 —— 画像卡是数据文件, 坏一张不影响其余, 目录
    不存在返回空表(调用方走"未识别"降级, 不崩)。"""
    p = Path(dir_path)
    if not p.is_dir():
        return []
    from hearthstone.deckstrings import parse_deckstring
    out: list[Candidate] = []
    for f in sorted(p.glob("*.yaml")):
        try:
            data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
            if not isinstance(data, dict):
                raise ValueError("顶层不是映射")
            name = str(data.get("name") or "").strip()
            cls = str(data.get("class") or "").strip().upper()
            code = str(data.get("deck_code") or "").strip()
            cards, _h, _fmt, sb = parse_deckstring(code)
            if not name or not cls or not cards:
                raise ValueError("缺 name/class/deck_code 关键字段")
        except Exception as exc:  # noqa: BLE001  画像卡数据问题不拖垮监控
            log.warning("画像卡装载失败(%s): %s —— 跳过", f.name, exc)
            continue
        decklist = _map_cards(cards, carddb)
        if not decklist:
            log.warning("画像卡 deck_code 全部无法映射到 card_id(%s) —— 跳过", f.name)
            continue
        sideboard = tuple((cid, n) for cid, n in _map_cards(
            [(dbf, n) for dbf, n, _owner in sb], carddb).items())
        out.append(Candidate(name, cls, code, decklist, sideboard,
                             _deck_view(decklist, sideboard, carddb), data))
    return out


def load_candidates_file(path, carddb) -> list[Candidate] | None:
    """candidates.yaml(用户手动维护候选库) → 候选列表。

    返回 None = 文件缺失或整体格式坏(yaml 语法错 / 顶层不是映射 / 无
    candidates 列表键) —— 调用方 resolve_candidates 据此回退画像卡目录;
    返回 [] = 文件合法但无有效候选(candidates 空列表=有意关闭识别, 或条目
    全坏, 以文件为准不回退)。单条坏(缺 name / 代码解不开 / 职业推导不出)
    只 WARNING 跳过该条。40 卡组天然支持(deck_code 解码与张数无关)。"""
    p = Path(path)
    if not p.is_file():
        return None
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001  yaml 语法错回退, 不拖垮监控
        log.warning("候选库 %s 解析失败: %s —— 回退画像卡目录", p, exc)
        return None
    if not isinstance(data, dict) or not isinstance(data.get("candidates"), list):
        log.warning("候选库 %s 无 candidates 列表键 —— 回退画像卡目录", p)
        return None
    from hearthstone.deckstrings import parse_deckstring
    from .mulligan_ai import hero_class      # 延迟导入避环(mulligan_ai 不依赖本层)
    out: list[Candidate] = []
    for i, ent in enumerate(data["candidates"], 1):
        try:
            if not isinstance(ent, dict):
                raise ValueError("条目不是映射")
            name = str(ent.get("name") or "").strip()
            code = str(ent.get("deck_code") or "").strip()
            cards, heroes, _fmt, sb = parse_deckstring(code)
            if not name or not cards:
                raise ValueError("缺 name/deck_code 关键字段")
            decklist = _map_cards(cards, carddb)
            if not decklist:
                raise ValueError("deck_code 全部无法映射到 card_id")
            # candidates.yaml 不带职业字段(用户只维护 流派名 + deck_code):
            # 职业取 code 首英雄卡 cardClass(含英雄皮肤; 过旧卡表时
            # hero_class 内部走 consts.HERO_ID_CLASS 前缀表兜底)。识别按职业
            # 过滤, 职业推导不出 = 候选永远命不中, 照坏条目跳过不养死条目。
            hero_cid = carddb.id_from_dbf(heroes[0]) \
                if (carddb is not None and heroes) else None
            cls = hero_class(hero_cid, carddb) if hero_cid else None
            if not cls:
                raise ValueError(f"职业推导不出(英雄 {hero_cid})")
        except Exception as exc:  # noqa: BLE001  单条坏不拖垮其余
            log.warning("候选库第%d条装载失败(%s): %s —— 跳过", i, p.name, exc)
            continue
        sideboard = tuple((cid, n) for cid, n in _map_cards(
            [(dbf, n) for dbf, n, _owner in sb], carddb).items())
        out.append(Candidate(name, cls, code, decklist, sideboard,
                             _deck_view(decklist, sideboard, carddb), ent))
    return out


def resolve_candidates(cand_path, arch_dir, carddb) -> tuple[list, list]:
    """候选库双源决策(2026-11-29 升级): candidates.yaml 存在且整体格式合法
    → 以文件为准(识别只用文件条目); 缺失/整体格式坏 → 回退画像卡目录
    codes。画像卡列表恒返回("我方流派名 → 画像卡 matchups" 建议文本源,
    与候选库是两回事)。返回 (候选库, 画像卡列表)。"""
    profiles = load_candidates(arch_dir, carddb)
    if not cand_path:
        return profiles, profiles
    file_cands = load_candidates_file(cand_path, carddb)
    if file_cands is None:
        log.info("候选库回退: %s 缺失/整体格式坏 → 画像卡目录 %s", cand_path, arch_dir)
        return profiles, profiles
    return file_cands, profiles


# ================= 对手已见牌采集(store 只读, 纯函数适配器) =================

def opponent_seen_cards(st, opp=None) -> list[str]:
    """对手已见牌 card_id 列表(多重集语义: 同卡两份出现两次)。

    采集 = 对手控制权下已揭示真身(card_id 非空)的实体, 限 _SEEN_ZONES;
    剔英雄/英雄技能(非卡组牌)、衍生牌(is_generated, CREATOR 标签 —— 发现/
    生成的牌不属对手原始卡组)、被偷本体(st.stolen_eids, 我方牌被夺)。
    依据: 相似度只吃"卡组本体已见"特征, 衍生/被偷混入会污染画像。"""
    opp = st.opponent_key() if opp is None else opp
    if opp is None:
        return []
    from .store import is_generated, is_hero, is_hero_power
    out: list[str] = []
    for e in st.entities():
        cid = getattr(e, "card_id", None)
        if not cid or e.zone not in _SEEN_ZONES:
            continue
        if st.ctrl_key(e) != opp or e.id in st.stolen_eids:
            continue
        if is_hero(e) or is_hero_power(e) or is_generated(e):
            continue
        out.append(cid)
    return out


# ================= 识别(HDT Advisor 同构, top-3) =================

def rank(opp_class: str, seen_cards, candidates) -> list[tuple]:
    """职业过滤 + 逐候选相似度评分, 降序 [(相似度, 命中张数, Candidate)]。
    相似度 = 命中张数 / 已见总张数: 分母只吃已见牌特征(霍格约束), 候选
    规模不进公式 —— 30 卡候选对 40 卡对局不多扣一分。零命中候选不入榜
    (相似度 0 无信息量); 并列按 (相似度, 命中张数, 流派名) 定序, 输出
    确定性优先。"""
    if not opp_class:
        return []
    seen = Counter(seen_cards)
    total = sum(seen.values())
    if total <= 0 or not candidates:
        return []
    scored = []
    for c in candidates:
        if c.class_ != opp_class:
            continue
        pool = c.match_pool
        matched = sum(min(n, pool.get(cid, 0)) for cid, n in seen.items())
        if matched:
            scored.append((matched / total, matched, c))
    scored.sort(key=lambda t: (-t[0], -t[1], t[2].name))
    return scored


def _top1(scored) -> dict | None:
    """top-1 判定门: SIM_MIN 开口线(低于线说"疑似X"是编造) + 并列第一
    不判(已见牌完全无法区分多张候选, 说"疑似X"会误导 → 调用方降级走
    职业键; 第1轮审计定案保留)。"""
    if not scored:
        return None
    sim = scored[0][0]
    if sim < SIM_MIN or (len(scored) > 1 and scored[1][0] == sim):
        return None
    return {"candidate": scored[0][2], "similarity": sim,
            "matched": scored[0][1]}


def identify(opp_class: str, seen_cards, candidates) -> dict | None:
    """(对手职业, 已见牌, 候选集) → {"candidate", "similarity", "matched"} 或 None。
    top-1 判定, 与 top-3 展示(rank)分工: "疑似<流派>"推荐行只吃 top-1。"""
    return _top1(rank(opp_class, seen_cards, candidates))


def _candidate_view(c: Candidate, similarity: float, seen: Counter) -> dict:
    """候选 → 机读投影(侧栏区2 原料, 五键契约): {archetype, similarity,
    deck_code, decklist, seen_ids}。decklist = 装载时定型的卡表投影
    [{id, cost, name, count, sideboard}] —— id 必投影(第1轮修复): 侧栏
    card_rows 的"已现身✓"判定 = 条目 id ∈ seen_ids, 生产端不供 id 则
    该标注在生产链路永不触发; seen_ids = 已见牌 ∩ 本候选卡表(含
    sideboard), 卡号去重升序, 未命中的候选 seen_ids 为空是正常事实。"""
    return {"archetype": c.name,
            "similarity": round(similarity, 4),
            "deck_code": c.deck_code,
            "decklist": [{"id": cc.card_id, "cost": cc.cost, "name": cc.name,
                          "count": cc.count, "sideboard": cc.sideboard}
                         for cc in c.cards],
            "seen_ids": sorted(set(seen) & set(c.match_pool))}


# ================= 对战建议事实(核心纯函数, 恒四键) =================

def matchup_strategy(my_card_raw: dict | None, opp_class: str) -> str:
    """我方画像卡 matchups[对手职业] → 策略文本(play 优先, why 兜底)。
    无画像卡/无该职业键/键内无文本 → ""(调用方据此降级/静默, 不硬编)。
    注: matchups 的键是职业英文标签(画像卡现状无流派键), 识别只贡献
    "疑似<流派>"前缀与 top-3 事实, 策略文本恒走职业键。"""
    ent = {}
    try:
        ent = (my_card_raw or {}).get("matchups") or {}
        entry = ent.get(opp_class) or {}
    except AttributeError:
        return ""
    if not isinstance(entry, dict):
        return ""
    for k in ("play", "why"):
        v = entry.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def matchup(opp_class: str, seen_cards, my_archetype: str, candidates, *,
            profiles=None, deck_total: int | None = None) -> dict:
    """核心纯函数: (对手职业, 对手已见牌列表, 我方流派名, 候选库[, 我方画像卡
    集, 开局牌库总数事实]) → 机读结果。

    payload 契约(2026-11-29 升级, 与侧栏消费方并行对齐)恒四键:
      {candidates: [≤3 个, 各含 {archetype, similarity, deck_code,
                    decklist: [{id, cost, name, count, sideboard}],
                    seen_ids}],
       opponent_class, inflated_hint, advice_lines}
    未识别/无画像/无策略时相应字段 []/""/False/(诚实不编造)。

    deck_total: 开局对面牌库总数(store 游戏开始事实, 缺省 None=未捕获)。
    膨胀判据的"应有张数"取它的优先、命中候选卡表真值张数次之; 两者皆无
    (未识别且无开局事实)时不做任何膨胀断言 —— 30/40 与膨胀牌库都会让
    硬编口径说谎。"""
    res: dict = {"candidates": [], "opponent_class": opp_class or "",
                 "inflated_hint": False, "advice_lines": []}
    seen = Counter(seen_cards)
    n_seen = sum(seen.values())
    scored = rank(opp_class, seen_cards, candidates)
    hit = _top1(scored)
    # 膨胀标注(霍格约束: 只作提示性 bool, 不做"剩余"算术断言)
    baseline = deck_total if deck_total is not None else \
        (hit["candidate"].size if hit is not None else None)
    if baseline is not None and n_seen > 0:
        res["inflated_hint"] = n_seen > baseline
    if hit is not None:
        res["candidates"] = [_candidate_view(c, sim, seen)
                             for sim, _m, c in scored[:TOP_N]]
    # 策略文本: 我方画像卡(按流派名精确匹配画像卡集) matchups 的职业键
    my_card = next((p for p in (profiles or [])
                    if p.name == (my_archetype or "")), None)
    strat = matchup_strategy(my_card.raw if my_card is not None else None,
                             opp_class)
    if strat:
        res["advice_lines"] = [strat]
    return res


def opponent_class(st, carddb) -> str:
    """对手职业(CLASS 英文标签, 英雄卡 cardClass 权威): 未解析出对手/英雄
    → ""(调用方据此整环静默)。"""
    opp = st.opponent_key()
    if opp is None:
        return ""
    from .mulligan_ai import hero_class
    return hero_class(st.heroes_facts().get(opp), carddb) or ""


def matchup_payload(st, my_archetype: str, carddb, archetype_dir,
                    candidates_file: str | None = None,
                    opp_class: str | None = None,
                    resolved: tuple | None = None) -> dict | None:
    """编排适配器(store 只读): 采集对手职业/已见牌/开局牌库总数 + 双源候选
    (candidates.yaml 存在以文件为准, 否则回退画像卡) + 核心纯函数 matchup。
    None = 对手未解析(整环静默); 候选库为空(双源皆缺失/全坏)时走"未识别"
    降级路径, payload 仍恒四键。
    opp_class 可传预计算值(调用方要同用职业时省重复查);
    resolved=(候选库, 画像卡) 可传调用方缓存值(分析环 enrich 每批尾都调,
    yaml 装载须缓存 —— 见 analysis.EffectAnalyzer.matchup_state)。"""
    if opp_class is None:
        opp_class = opponent_class(st, carddb)
    if not opp_class:
        return None
    cands, profiles = resolved if resolved is not None else \
        resolve_candidates(candidates_file, archetype_dir, carddb)
    return matchup(opp_class, opponent_seen_cards(st), my_archetype, cands,
                   profiles=profiles,
                   deck_total=getattr(st, "opp_deck_total", None))
