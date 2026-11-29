# 对手侦察阶段①(起手流派线)实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付三件东西:①`scripts/fetch_meta_decks.py` 爬公开文章建对局情报库(卡组代码+起手流派标注);②对手已打出牌 × 情报库的实时匹配(疑似卡组+还可能有的牌);③悬浮窗收敛为"对手信息+疑似卡组+推荐打法"(日志流/信息六格移除)。**不含**:权重训练接口(§2.4)、对阵提示行、角标层、识图——后续阶段。

**Architecture:** 功能分区(用户 2026-11-28 定版):运行时推理 `hsbot/scout.py`(库/匹配/对手出牌收集订阅者);离线采集 `hsbot/meta_fetch.py`(HTTP/解析/落盘);CLI = `python -m hsbot fetch-meta-decks` 子命令(照 parse-cards 先例, **不新增 scripts/**);来源登记 = `data/meta_sources.yaml` 数据文件(沿 mulligan_prior.yaml 先例, 改来源不改代码)。watcher 新增 `_emit_scout`(批尾, 变化才发, `KIND_SCOUT`);render 出措辞;overlay 删 `_StatPanel`+日志区, 新增 `_ScoutPanel`(机读字段驱动)。控制台/会话文件**新增一行情报文本**(其余零变化)。

**复用清单(用户 2026-11-28 定版: 能复用必复用, 不重复造轮子):**
`DeckKnowledge.from_code`(卡组代码→卡 ID 台账, 含 dbfId 映射——采集层不再自己解码映射)、
`persist.atomic_write_text`(库文件原子落盘)、`main.py` 子命令注册模式、`Config` 的 yaml 加载与
未知键告警、mtime 热更新模式(照 mulligan/play_ai 的 read_latest 先例)、`_AdvicePanel` 行渲染模式、
`consts.CLASS_ZH/HERO_ID_CLASS`、conftest 零注入安全网、E1 已实证的探针正则口径。

**Tech Stack:** 标准库 + 已装 requests;零新增依赖。

**Spec:** `docs/superpowers/specs/2026-11-28-overlay-redesign-and-opponent-scout-design.md`(§0-§2.3;§2.4 权重/对阵提示本阶段不做)

## Global Constraints

- **改动范围**:新增 `hsbot/scout.py`、`hsbot/meta_fetch.py`、`data/meta_sources.yaml`、`tests/test_scout.py`、`tests/test_scout_fetch.py`、`tests/test_scout_watch.py`、`tests/test_scout_render.py`;修改 `hsbot/{overlay,watcher,render,config,main}.py` 与 `tests/test_overlay_{layout,smoke}.py`。**不新增任何 scripts/ 文件**(功能分区定版)。`store.py` **不碰**;其余 WIP 文件(render/overlay)以工作区现状为基准直接施工(它们的内容就是基线), 全部**不提交**(提交统一等用户确认)。
- **控制台纪律**:除新增的情报行外, 控制台/会话文件输出与现状**逐字节一致**;Task 7 用回放对拍验证。
- **测试纪律**:零弹窗/零置顶/零真实注入(沿 conftest 安全网);抓取脚本的测试**不联网**(fixture 字符串)。
- **测试从紧**(2026-11-28 用户定版:"只有必要重要的功能才test"): 每任务 ≤3 条用例, 只测跨模块契约与回归钉子(过滤/合并/容错/边界), 不测实现细节;多条断言合一测。下文各任务测试块已按此收敛。
- 措辞归 render, 机读归 scout/panels, 视觉归 overlay(分层铁律)。
- 手写常量给依据;注释中文;新文件 LF。

---

### Task 1: 情报库与匹配纯函数 `hsbot/scout.py`

**Files:** Create `hsbot/scout.py`;Test `tests/test_scout.py`

**Interfaces(Produces, 后续任务依赖):**
- `MetaDeck(code, cls, fmt, cards: frozenset, archetype)` frozen dataclass(**cards = 卡 ID 集合**, 来自库条目的 `decklist` 字段——采集层已用 `DeckKnowledge.from_code` 做好 dbfId→card_id 映射, 运行时零换算)
- `MetaLibrary.load(root: Path) -> MetaLibrary`(读 `<root>/<FT_WILD|FT_STANDARD>/*.json`, 容错坏文件);`.decks(fmt, cls) -> list[MetaDeck]`;`.stale(root)` 目录有更新→重载(照 mulligan/play_ai 的 mtime 热更新先例)
- `format_of(meta: dict) -> str`(`"WILD" in GameType/FormatType` → `FT_WILD` else `FT_STANDARD`)
- `match(played: set[str], decks) -> dict | None` → `{"code","archetype","score","missing":[cid…]}`(score=|S∩D|/|S|;并列取 missing 少;S 空或无库→None;score=0 → None)

- [ ] **Step 1: 写失败的测试**(3 条, 契约级)

```python
"""scout: 情报库加载 / 匹配 / 标注解析 —— 测试从紧, 只测契约(spec §2.2-§2.3)。"""
import json

from hsbot.scout import MetaDeck, MetaLibrary, format_of, match

def MetaDeck_of(code, archetype, cards):
    return MetaDeck(code=code, cls="HUNTER", fmt="FT_WILD",
                    cards=frozenset(cards), archetype=archetype)

def _entry(tmp, fmt, cls, code, archetype, decklist, **extra):
    d = tmp / fmt; d.mkdir(parents=True, exist_ok=True)
    path = d / f"{cls}.json"
    items = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    items.append({"code": code, "class": cls, "format": fmt, "decklist": decklist,
                  "archetype": archetype, **extra})
    path.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")

def test_load_filter_bad_file_and_stale(tmp_path):
    _entry(tmp_path, "FT_WILD", "HUNTER", "AAEC1", "快攻猎", {"TID_001": 2})
    _entry(tmp_path, "FT_STANDARD", "MAGE", "AAEC2", "法强法", {"CS2_029": 2})
    lib = MetaLibrary.load(tmp_path)
    assert [d.code for d in lib.decks("FT_WILD", "HUNTER")] == ["AAEC1"]
    assert lib.decks("FT_WILD", "MAGE") == []                       # 职业过滤
    (tmp_path / "FT_WILD" / "broken.json").write_text("{bad", encoding="utf-8")
    assert MetaLibrary.load(tmp_path).decks("FT_WILD", "HUNTER")    # 坏文件容错
    _entry(tmp_path, "FT_WILD", "HUNTER", "AAEC9", "新卡组", {"A": 2})
    assert lib.stale(tmp_path)                                      # 目录更新→重载

def test_format_of_defaults_to_standard():
    assert format_of({"GameType": "GT_RANKED_WILD"}) == "FT_WILD"
    assert format_of({}) == "FT_STANDARD"                           # 未知→标准(保守)

def test_match_tiebreak_and_empty_cases():
    decks = [MetaDeck_of("AAEC1", "快攻猎", {"A", "B", "C"}),
             MetaDeck_of("AAEC2", "中速猎", {"A", "B", "X", "Y"})]
    m = match({"A", "B"}, decks)
    assert m["code"] == "AAEC1" and m["missing"] == ["C"]           # 并列→missing 少
    assert match({"Z"}, decks) is None                              # 全不在库: 不显示
    assert match(set(), decks) is None and match({"A"}, []) is None
```

- [ ] **Step 2: 跑红** — `python -m pytest tests/test_scout.py -q` → `ModuleNotFoundError: hsbot.scout`

- [ ] **Step 3: 实现**

```python
"""对手侦察(spec 2026-11-28 §2.2-§2.3): 情报库 / 匹配 / 标注解析 / 出牌收集。

数据源 = 公开文章提取(Task 3);本模块只消费 data/meta_decks/ 下的结构化库。
匹配与 Advisor 插件(djdookie/Advisor)同构: 对手已打出牌集合 S × 候选卡组 D,
score = |S∩D|/|S|, 并列取 missing(D−S) 更少者 —— 可解释、可对账、不做 ML。
本模块不 import hsbot 其他模块(不碰 store, 只吃事件与参数)。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)

FMT_WILD, FMT_STANDARD = "FT_WILD", "FT_STANDARD"
VALID_DECK_SIZES = (30, 40)     # 狂野可 40;其余张数 = 提取误报, 丢弃


@dataclass(frozen=True)
class MetaDeck:
    code: str
    cls: str
    fmt: str
    cards: frozenset
    archetype: str


def format_of(meta: dict) -> str:
    """游戏 meta → 模式目录名。GameType/FormatType 任一含 WILD 即狂野;
    都没有/未知 → 标准(保守: 狂野库误配比漏配更糟)。"""
    joined = f"{meta.get('GameType', '')}{meta.get('FormatType', '')}"
    return FMT_WILD if "WILD" in joined.upper() else FMT_STANDARD


class MetaLibrary:
    """data/meta_decks/<FT_WILD|FT_STANDARD>/<CLASS>.json 的只读索引。"""

    def __init__(self, decks: list[MetaDeck], root_mtime: float) -> None:
        self._by_key: dict[tuple[str, str], list[MetaDeck]] = {}
        for d in decks:
            self._by_key.setdefault((d.fmt, d.cls), []).append(d)
        self._root_mtime = root_mtime

    @classmethod
    def load(cls, root) -> "MetaLibrary":
        import pathlib
        root = pathlib.Path(root)
        decks, latest = [], 0.0
        if root.is_dir():
            for path in sorted(root.glob("*/*.json")):
                try:
                    latest = max(latest, path.stat().st_mtime)
                    for e in json.loads(path.read_text(encoding="utf-8")):
                        decks.append(MetaDeck(
                            code=e["code"], cls=e.get("class") or path.stem,
                            fmt=e.get("format") or path.parent.name,
                            cards=frozenset(e.get("decklist") or {}),
                            archetype=e.get("archetype") or e["code"][:8]))
                except Exception as exc:  # noqa: BLE001  坏文件跳过不拖垮整库
                    log.warning("情报库坏文件(%s): %s", path, exc)
        return cls(decks, latest)

    def stale(self, root) -> bool:
        """目录有更新 → 需重载(fetch 脚本跑完自动生效, 无需重启)。"""
        import pathlib
        root = pathlib.Path(root)
        if not root.is_dir():
            return False
        return any(p.stat().st_mtime > self._root_mtime
                   for p in root.glob("*/*.json"))

    def decks(self, fmt: str, cls: str) -> list[MetaDeck]:
        return self._by_key.get((fmt, cls), [])


def match(played: set[str], decks: list[MetaDeck]) -> dict | None:
    """S×D 匹配(spec §2.2): score=|S∩D|/|S|;score=0 不显示;并列取 missing 少。"""
    if not played or not decks:
        return None
    best = None
    for d in decks:
        hit = len(played & d.cards)
        if hit == 0:
            continue
        score = hit / len(played)
        missing = sorted(d.cards - played)
        key = (-score, len(missing))
        if best is None or key < best[0]:
            best = (key, {"code": d.code, "archetype": d.archetype,
                          "score": round(score, 4), "missing": missing})
    return best[1] if best else None
```

- [ ] **Step 4: 跑绿** — `python -m pytest tests/test_scout.py -q` 全过

---

### Task 2: 标注解析(起手流派 / 打法流派) `hsbot/scout.py`

**Files:** Modify `hsbot/scout.py`、`tests/test_scout.py`

**Interfaces:** `parse_mulligan(text, name_map) -> list[{"card","keep","quote"}]`(keep="strong"|"maybe");`classify_style(text) -> str|None`(aggro/midrange/control/otk/combo)。**两者只吃"归属后的纯文本"**——HTML 切块与"哪段文本归哪个卡组"的归属在 Task 3(`to_blocks`/`article_groups`, 代码锚定分组, 2026-11-28 十五篇取证后取代原始文本切片方案)。

- [ ] **Step 1: 失败测试(追加 1 条, 多断言合一)**

```python
from hsbot.scout import classify_style, parse_mulligan

NAME_MAP = {"苦花骑士": "TLC_003", "费伍德树人": "EDR_001", "激活": "CS2_012"}

def test_parse_mulligan_and_style():
    text = ("留牌思路：起手必留苦花骑士、费伍德树人。可选择保留激活！"
            "卡组思路：前期快速铺场抢血打脸，组合技斩杀一回合终结。")
    by = {r["card"]: r for r in parse_mulligan(text, NAME_MAP)}
    assert by["苦花骑士"]["keep"] == "strong" and "必留" in by["苦花骑士"]["quote"]
    assert by["激活"]["keep"] == "maybe"
    assert len(parse_mulligan("必留苦花骑士。必留苦花骑士！", NAME_MAP)) == 1  # 去重
    assert classify_style(text) == "otk"            # 多流派并存: 取优先级最高的 otk
    assert classify_style("无关键词") is None
```

- [ ] **Step 2: 跑红** → **Step 3: 实现(追加到 scout.py)**

```python
# ── 文章标注解析(2026-11-28 探针口径): 解析不出结构化就返回空/None, 不编数值 ──
_MULLIGAN_STRONG = ("必留", "稳定留", "起手留")
_MULLIGAN_MAYBE = ("可留", "可选择保留", "可以考虑保留")
_STYLE_KEYS = (("otk", ("otk", "OTK", "斩杀", "组合技", "一回合")),
               ("combo", ("combo", "连招", "联动")),
               ("control", ("控制", "后期", "慢速", "拖入")),
               ("midrange", ("中期", "节奏", "站场")),
               ("aggro", ("快攻", "铺场", "打脸", "抢血")))


def parse_mulligan(text: str, name_map: dict[str, str]) -> list[dict]:
    """留牌句 → [{"card"(卡名), "keep": strong|maybe, "quote"(含关键词原句)}]。
    name_map = {卡名: 卡ID}(fetch 脚本用全量卡表构建);句子含卡名且带留牌关键词才收。"""
    out: dict[str, dict] = {}
    for raw in re.split(r"[。！？\n]", text):
        for token in re.findall(r"[\u4e00-\u9fffA-Za-z0-9·]{2,}", raw):
            if token not in name_map:
                continue
            keep = ("strong" if any(k in raw for k in _MULLIGAN_STRONG)
                    else "maybe" if any(k in raw for k in _MULLIGAN_MAYBE)
                    else None)
            if keep is None:
                continue
            out.setdefault(name_map[token],
                           {"card": token, "keep": keep, "quote": raw.strip()})
    return list(out.values())


def classify_style(text: str) -> str | None:
    for style, keys in _STYLE_KEYS:                    # 序即优先级
        if any(k in text for k in keys):
            return style
    return None
```

(HTML→文本块的切块与"哪段文本归哪个卡组"的归属在 `hsbot/meta_fetch.py`(代码锚定分组,
2026-11-28 十五篇取证后定版); 本模块只消费归属好的纯文本。)

- [ ] **Step 4: 跑绿**

---

### Task 3: 离线采集 `hsbot/meta_fetch.py` + CLI 子命令 `fetch-meta-decks`(功能分区, **发现式抓取**)

**Files:** Create `hsbot/meta_fetch.py`、`data/meta_sources.yaml`;Modify `hsbot/main.py`(子命令, 照 `parse-cards` 先例: `run_fetch_meta(cfg, carddb)` + `add_parser`);Test `tests/test_scout_fetch.py`(全离线)

**抓取 = 发现式(2026-11-28 用户定版"这样怎么更新数据源?"):** 登记表放**发现入口**(频道列表页),
不放单篇文章 URL。每次运行:列表页 → 按 `article_pattern` 提取文章链接、按 `date_pattern` 提日期
→ **只抓日期窗内且台账里没有的新文章** → 提取入库 → 更新台账。台账
`data/meta_decks/_ledger.json` = `{文章url: 最后抓取日}`——同一文章永不重抓;
新文章随站点发布自动进入, 数据源持续更新, 不需要改任何代码。

**结构化读取 = DOM 块 + 代码锚定分组(2026-11-28 十五篇含码文章取证定版, 用户否决原始文本切片):**
取证:代码块在 p/div, 卡组名在 strong/h2/span, "卡组代码：/卡组简析：/留牌思路："是独立短块;
留牌文本相对代码位置 **前20/后18/无17**(窗口法)且**跨卡组污染**(上一组的留牌落在下一组代码的
"前窗"里)。裁决:①正则只跑在 bs4 剥离 script/style 后的**叶子文本块**上;②**组 = 本代码块→
下一代码块**,组内全部"留牌/思路"文本归**前面的代码**(跨组污染结构性消除);③编码链
utf-8→**gb18030**→latin-1, 用中文关键词验证(取证五站全 utf-8; 9game/7723 曾因探针拼写错
"gb18080"误跳, 待校准步补测);④列表页日期取自链接元素自身/父节点文本, 不用字符位置窗口。

**Interfaces:** `extract_codes(text)`(正则+去重+保序)、`build_entry(...)`(复用 **`DeckKnowledge.from_code`**;张数∉(30,40)→None)、`gather(entries)`(按 code 去重取 published_at 新者)、
`smart_decode(content)`(编码链, 中文关键词验证)、`to_blocks(html)`(bs4 叶子文本块; bs4 已装 4.12.2, 取证同款)、`article_groups(blocks) -> dict[code, str]`(代码锚定分组)、
`discover(source, fetch, *, cutoff, ledger) -> list[(url, published_at)]`(纯注入 fetcher, 可测:列表页→新文章清单)、
`fetch_all(cfg, carddb, *, days=30, source="all") -> (list[dict], list[str])`(发现→逐篇抓取→(条目, 本次处理的文章 URL);单源失败不拖垮)、
`load_ledger(root) / write_ledger(root, ledger)`(台账 IO, `data/meta_decks/_ledger.json`),
`write_library(cfg, entries)`(复用 **`persist.atomic_write_text`** 按 (format, class) 分组落盘, 与既有条目按 code 合并)。CLI: `python -m hsbot fetch-meta-decks [--days 30] [--source 名]`。

**来源登记** = `data/meta_sources.yaml`(沿 mulligan_prior.yaml 先例: 人工维护的"代码型"数据文件, 入库):

```yaml
# 抓取来源登记表 —— 每站 = 发现入口(频道列表页) + 文章/日期模式; 改来源改这里不改代码
# article/date 模式的初始值由 Task 3 的"校准步"实抓各站列表页后填写(见 Step 5)
- name: 17173
  lists: ["<17173 炉石卡组频道列表页 URL, 校准步填写>"]
  article_pattern: "https?://[\\w.]*17173\\.com/content/\\d+/\\d+\\.shtml"
  date_pattern: "\\d{4}-\\d{2}-\\d{2}"
  max_pages: 3                    # 列表页翻页深度(经验值: 3 页覆盖一周发文量)
- name: 18183
  lists: ["<18183 炉石列表页, 校准步填写>"]
  article_pattern: "<校准步填写>"
  date_pattern: "\\d{4}-\\d{2}-\\d{2}"
  max_pages: 3
- name: 7723
  lists: ["<7723 炉石列表页, 校准步填写>"]
  article_pattern: "<校准步填写>"
  date_pattern: "\\d{2}月\\d{2}日"     # 有的站列表页只有月日: 补年份规则在代码里(取当前年, 跨年回退一年)
  max_pages: 3
- name: taptap
  lists: ["<taptap 炉石社区列表页, 校准步填写>"]
  article_pattern: "https?://www\\.taptap\\.cn/moment/\\d+"
  date_pattern: "<校准步填写>"
  max_pages: 3
# articles: 人工通道 —— 直接指定单篇文章 url, 绕过日期窗(必抓, 仍去重)
```

- [ ] **Step 1: 失败测试(3 条, 全离线;发现式管道用注入 fetcher, 卡组代码用 `write_deckstring` 现造)**

```python
"""meta_fetch: 发现式抓取/结构化分组/条目构造/落盘(全离线; from_code 复用钉子)。"""
import json

from hearthstone.deckstrings import write_deckstring
from hearthstone.enums import FormatType

from hsbot.meta_fetch import (
    article_groups, build_entry, discover, extract_codes, gather,
    load_ledger, to_blocks, write_ledger, write_library,
)

HERO_DBF = 5      # CardClass.HUNTER 的枚举值 = 5

def _code(fmt=FormatType.FT_WILD):
    return write_deckstring([[55, 2], [386, 2]], [HERO_DBF], fmt)

class StubCardDB:
    def id_from_dbf(self, dbf):
        return {55: "TID_001", 386: "CS2_008"}.get(dbf)

SOURCE = {"name": "t", "lists": ["http://l/1"],
          "article_pattern": r"https?://x/\d+\.html", "date_pattern": r"\d{4}-\d{2}-\d{2}"}

def test_discover_and_ledger(tmp_path):
    list_html = ('<html><body>'
                 '<a href="http://x/1.html">卡组A <i>2026-11-20</i></a>'
                 '<a href="http://x/2.html">卡组B 2026-10-01</a>'
                 '<a href="http://other.com/3.html">广告</a></body></html>')
    assert load_ledger(tmp_path) == {}
    found = discover(SOURCE, lambda url: list_html,
                     cutoff="2026-11-10", ledger={"http://x/1.html": "2026-11-20"})
    assert found == [("http://x/2.html", "2026-10-01")]   # 台账去重+日期窗过滤
    write_ledger(tmp_path, {"http://x/2.html": "2026-10-01"})
    assert load_ledger(tmp_path)["http://x/2.html"] == "2026-10-01"

def test_blocks_and_group_attribution():
    # 17173 实证结构: 卡组名 → "卡组代码：" → 代码 → 简析 → "留牌思路：" → 留牌句
    # → **下一卡组名** —— 留牌句必须归前面的代码, 不能漏到下一组(取证: 窗口法跨组污染)
    c1 = _code()
    c2 = write_deckstring([[274, 2]], [HERO_DBF], FormatType.FT_WILD)
    html = (f"<p>一、快攻猎</p><p>卡组代码：</p><p>{c1}</p>"
            f"<p>卡组简析：前期快速铺场抢血。</p>"
            f"<p>留牌思路：起手必留苦花骑士。</p>"
            f"<p>二、中速猎</p><p>卡组代码：</p><p>{c2}</p>"
            "<p>卡组思路：中期节奏站场。</p>")
    groups = article_groups(to_blocks(html))
    assert c1 in groups and c2 in groups
    assert "必留苦花骑士" in groups[c1] and "铺场抢血" in groups[c1]
    assert "必留苦花骑士" not in groups[c2] and "中期节奏站场" in groups[c2]
    assert extract_codes(html) == [c1, c2]                # 去重保序;短串不收

def test_build_entry_gather_and_write(tmp_path, monkeypatch):
    import hsbot.meta_fetch as mf
    c = _code()
    e = build_entry(c, "留牌思路：起手必留苦花骑士。前期快速铺场抢血。",
                    StubCardDB(), "http://x/2.html", "2026-11-20", {"苦花骑士": "TLC_003"})
    assert e["class"] == "HUNTER" and e["decklist"] == {"TID_001": 2, "CS2_008": 2}
    assert e["mulligan"][0]["keep"] == "strong" and e["style"] == "aggro"
    from hearthstone.deckstrings import parse_deckstring
    cards, heroes, fmt, _ = parse_deckstring(c)
    bad = write_deckstring(cards + [[999, 11]], heroes, fmt)   # 17 张 ∉ (30, 40)
    assert build_entry(bad, "文本", StubCardDB(), "u", "2026-11-20", {}) is None
    assert gather([dict(e, published_at="2026-11-01"), e])[0] is e   # 同码取新
    monkeypatch.setattr(mf, "_root", lambda cfg: tmp_path)
    mf.write_library(None, [e]); mf.write_library(None, [dict(e, archetype="新")])
    saved = json.loads((tmp_path / "FT_WILD" / "HUNTER.json").read_text(encoding="utf-8"))
    assert saved[0]["archetype"] == "新"                        # 同码合并取新
```

- [ ] **Step 2: 跑红** → **Step 3: 实现**

```python
"""离线采集层(spec §2.3): 公开文章 → 对局情报库。功能分区定版(2026-11-28):
HTTP/解析/落盘全在本模块;CLI 只做 main.py 子命令 fetch-meta-decks 的薄壳;
来源登记在 data/meta_sources.yaml(改来源不改代码);联网只在 fetch_all 发生, 测试全离线。
复用清单: DeckKnowledge.from_code(解码+dbfId 映射)/persist.atomic_write_text(落盘)
/探针正则口径(2026-11-28 实证: 18183/17173/7723 零误报, taptap 靠张数过滤, NGA 403 排除)。
"""
from __future__ import annotations

import datetime as _dt
import json
import re

from .carddb import CardDB
from .persist import atomic_write_text
from .scout import VALID_DECK_SIZES, classify_style, parse_mulligan

CODE_RE = re.compile(r"AAE[A-Za-z0-9+/=]{40,}")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                     "AppleWebKit/537.36 Chrome/126.0 Safari/537.36"}


def _root(cfg):
    """库根目录(cfg.meta_decks_dir 可注入测试)。"""
    from pathlib import Path
    return Path(cfg.meta_decks_dir) if cfg is not None else Path("data/meta_decks")


def _sources(cfg) -> list[dict]:
    """data/meta_sources.yaml → 登记表(发现入口+模式);文件缺失 → 空表+提示。"""
    import yaml
    from pathlib import Path
    path = Path("data/meta_sources.yaml")
    if not path.exists():
        return []
    return [s for s in (yaml.safe_load(path.read_text(encoding="utf-8")) or [])
            if s.get("lists") or s.get("articles")]


def load_ledger(root) -> dict[str, str]:
    from pathlib import Path
    p = Path(root) / "_ledger.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001  无台账/坏文件: 从零开始
        return {}


def write_ledger(root, ledger: dict[str, str]) -> None:
    from pathlib import Path
    atomic_write_text(Path(root) / "_ledger.json",
                      json.dumps(ledger, ensure_ascii=False, indent=1))


def smart_decode(content: bytes) -> str:
    """编码链(取证: 五站全 utf-8; 9game/7723 曾因探针拼写错误跳, 待校准补测):
    utf-8 → gb18030 → latin-1, 用中文关键词验证 —— 解对了才算, 防乱码毁掉文本归属。"""
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            text = content.decode(enc)
        except UnicodeDecodeError:
            continue
        if any(k in text for k in ("卡组", "炉石", "留牌", "简析")):
            return text
    return content.decode("utf-8", errors="replace")


def to_blocks(html: str) -> list[tuple[str, str]]:
    """HTML → 叶子文本块 [(标签, 文本)](取证口径): 剥 script/style, 跳过容器
    (含同类子块的元素会重复正文);正则只跑在文本上, 不碰属性/JS。"""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "lxml")
    for t in soup(["script", "style", "noscript", "template"]):
        t.decompose()
    out = []
    for b in soup.find_all(["p", "h1", "h2", "h3", "h4", "li", "div", "span", "td"]):
        if b.find(["p", "h1", "h2", "h3", "h4", "li", "div"]):
            continue                       # 容器: 子块已覆盖其文本
        t = b.get_text(" ", strip=True)
        if len(t) > 3:
            out.append((b.name, t))
    return out


def article_groups(blocks: list[tuple[str, str]]) -> dict[str, str]:
    """代码锚定分组(2026-11-28 十五篇取证定版): 组 = 本代码块 → 下一代码块;
    组内全部"留牌/思路/简析"文本归**前面的代码**。窗口归属跨卡组污染(取证
    前20/后18/无17)在分组下结构性消除。"""
    groups: dict[str, str] = {}
    current, buf = None, []
    for _tag, text in blocks:
        codes = CODE_RE.findall(text)
        if codes:
            if current is not None:
                groups.setdefault(current, " ".join(buf))
            current, buf = codes[-1], []
        elif current is not None:
            buf.append(text)
    if current is not None:
        groups.setdefault(current, " ".join(buf))
    return groups


def discover(source: dict, fetch, *, cutoff: str,
             ledger: dict[str, str]) -> list[tuple[str, str]]:
    """发现式抓取(纯函数, fetch 注入可测): 列表页 DOM → 模式匹配文章链接 →
    链接元素自身/父节点文本里找日期 → 日期窗内且不在台账的新文章清单。
    pattern 未配置的来源跳过并提示(等校准)。"""
    import re as _re
    from bs4 import BeautifulSoup
    pat = source.get("article_pattern")
    if not pat:
        print(f"! [{source.get('name')}] 未配置 article_pattern(待校准), 跳过发现")
        return []
    link_re = _re.compile(pat)
    date_re = _re.compile(source.get("date_pattern") or "")
    found: list[tuple[str, str]] = []
    for list_url in source.get("lists", []):
        for page in range(1, int(source.get("max_pages") or 1) + 1):
            url = (list_url if page == 1 else
                   f"{list_url}{'&' if '?' in list_url else '?'}page={page}")
            try:
                html = fetch(url)
            except Exception:  # noqa: BLE001  单页失败翻下一页
                continue
            soup = BeautifulSoup(html, "lxml")
            for a in soup.find_all("a", href=True):
                link = a["href"]
                if not link_re.match(link) or link in ledger:
                    continue                     # 抓过: 永不重抓
                m = date_re.search(a.get_text(" ", strip=True))
                if not m and a.parent is not None:
                    m = date_re.search(a.parent.get_text(" ", strip=True))
                date = _normalize_date(m.group() if m else None)
                if date and date >= cutoff:
                    found.append((link, date))
    return list(dict.fromkeys(found))            # 去重保序


def _normalize_date(raw: str | None) -> str | None:
    """"11月25日"/"2026-11-25" → ISO;只有月日时补当前年, 结果晚于今天则回退一年。"""
    if not raw:
        return None
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", raw)
    if m:
        return raw
    m = re.match(r"(\d{1,2})月(\d{1,2})日", raw)
    if not m:
        return None
    today = _dt.date.today()
    d = _dt.date(today.year, int(m.group(1)), int(m.group(2)))
    if d > today:
        d = _dt.date(today.year - 1, d.month, d.day)
    return d.isoformat()


def fetch_all(cfg, carddb: CardDB, *, days: int = 30, source: str = "all"):
    """发现→逐篇抓取→(条目, 本次处理的文章 URL)。网络只在这里发生(用户批准后真跑)。"""
    import requests
    name_map: dict[str, str] = {}
    for c in carddb._by_id.values():
        if c.get("name"):
            name_map.setdefault(c["name"], c["id"])
    cutoff = (_dt.date.today() - _dt.timedelta(days=days)).isoformat()
    root = _root(cfg)
    ledger = load_ledger(root)

    def fetch(url: str) -> str:
        r = requests.get(url, headers=UA, timeout=20)
        return smart_decode(r.content)

    out: list[dict] = []
    visited: list[str] = []
    for src in _sources(cfg):
        if source != "all" and src.get("name") != source:
            continue
        plan = discover(src, fetch, cutoff=cutoff, ledger=ledger)
        plan += [(u, _dt.date.today().isoformat())
                 for u in src.get("articles", []) if u not in ledger]   # 人工通道
        for url, published in plan:
            try:
                text = fetch(url)
            except Exception as exc:  # noqa: BLE001  单篇失败不拖垮整批
                print(f"! [{src.get('name')}] {url} 抓取失败: {exc}")
                continue
            groups = article_groups(to_blocks(text))
            codes = extract_codes(text)
            for code in codes:
                e = build_entry(code, groups.get(code, text), carddb,
                                url, published, name_map)
                if e:
                    e["source"] = src.get("name")
                    out.append(e)
            visited.append(url)
            print(f"[{src.get('name')}] {url} → 提取 {len(codes)} 条")
    return out, visited


def extract_codes(text: str) -> list[str]:
    seen, out = set(), []
    for m in CODE_RE.finditer(text):
        code = m.group().rstrip("。，；、）》\"'")
        if code not in seen:
            seen.add(code)
            out.append(code)
    return out


def build_entry(code, section, carddb: CardDB, url, published_at, name_map):
    """解码+标注 → 情报库条目;解码失败/张数非法 → None(诚实丢弃)。
    卡 ID 映射复用 DeckKnowledge.from_code(不重写 dbfId 逻辑)。"""
    from .knowledge import DeckKnowledge
    from hearthstone.deckstrings import parse_deckstring
    try:
        cards, heroes, fmt, _ = parse_deckstring(code)
        total = sum(n for _, n in cards)
        if total not in VALID_DECK_SIZES or not heroes:
            return None
        deck = DeckKnowledge.from_code(code, carddb)
        return {"code": code, "class": heroes and _class_name(heroes[0]),
                "format": fmt.name, "cards": [[c, n] for c, n in cards],
                "decklist": dict(deck.decklist),
                "archetype": "",          # 文章卡组名: 来源登记提取规则(可选扩展)
                "mulligan": parse_mulligan(section, name_map),
                "style": classify_style(section),
                "strategy_text": re.sub(r"\s+", " ", section).strip()[:400],
                "matchups": [],
                "source_url": url, "published_at": published_at}
    except Exception:  # noqa: BLE001  非卡组串/坏码/卡表缺: 诚实丢弃
        return None


def _class_name(hero_dbf: int) -> str:
    from hearthstone.enums import CardClass
    return CardClass(hero_dbf).name if hero_dbf < 100 else ""


def gather(entries: list[dict]) -> list[dict]:
    best: dict[str, dict] = {}
    for e in entries:
        old = best.get(e["code"])
        if old is None or e["published_at"] > old["published_at"]:
            best[e["code"]] = e
    return list(best.values())


def write_library(cfg, entries: list[dict]) -> int:
    """按 (format, class) 分组落盘, 与既有条目按 code 合并取新;返回总条数。"""
    merged = {e["code"]: e for e in _load_existing(_root(cfg))}
    merged.update({e["code"]: e for e in gather(entries)})
    kept = [e for e in merged.values()]
    groups: dict[tuple[str, str], list] = {}
    for e in kept:
        groups.setdefault((e["format"], e["class"]), []).append(e)
    for (fmt, cls), items in groups.items():
        d = _root(cfg) / fmt
        d.mkdir(parents=True, exist_ok=True)
        atomic_write_text(d / f"{cls}.json",
                          json.dumps(items, ensure_ascii=False, indent=1))
    return len(kept)


def _load_existing(root) -> dict[str, dict]:
    out = {}
    if root.is_dir():
        for p in root.glob("*/*.json"):
            try:
                for e in json.loads(p.read_text(encoding="utf-8")):
                    out[e["code"]] = e
            except Exception:  # noqa: BLE001  坏文件跳过
                pass
    return out
```

`hsbot/main.py`(复用既有子命令模式):

```python
def run_fetch_meta(cfg, carddb) -> None:
    """发现式抓取 → 对局情报库(spec §2.3;联网, 运行需用户知情)。"""
    import datetime as _dt
    from .meta_fetch import fetch_all, load_ledger, write_ledger, write_library
    entries, visited = fetch_all(cfg, carddb)
    n = write_library(cfg, entries)
    ledger = load_ledger(cfg.meta_decks_dir)
    ledger.update({u: _dt.date.today().isoformat() for u in visited})
    write_ledger(cfg.meta_decks_dir, ledger)
    print(f"── 对局情报库(fetch-meta-decks) ──\n  新处理 {len(visited)} 篇, "
          f"入库 {n} 条 → {cfg.meta_decks_dir}")
```

(`build_config` 加 `sub.add_parser("fetch-meta-decks", help="抓公开文章 → 对手卡组情报库(联网)")`;`main()` 分发处加 `if args.cmd == "fetch-meta-decks": run_fetch_meta(cfg, carddb); return`(照 parse-cards 分支)。)

- [ ] **Step 4: 跑绿**(`tests/test_scout_fetch.py` + 既有 test_cli)
- [ ] **Step 5: 校准 + 真跑(联网——执行前单独报批, 两步)**:①**校准**(一次性):逐站抓列表页, 临时探针打印候选文章链接与日期, 把每站 `lists`/`article_pattern`/`date_pattern` 的真实值填进 `data/meta_sources.yaml`(占位符全替换;某站列表页结构不配合就删该站, 走人工通道);②**真跑**:`python -m hsbot fetch-meta-decks` → 确认入库条目与起手标注抽查;**再跑第二次应为 0 篇新文章**(台账去重生效的验收), 之后每次运行只处理站点新发布的文章。

---

### Task 4: 对手出牌收集 + watcher 接线

**Files:** Modify `hsbot/scout.py`、`hsbot/watcher.py`、`hsbot/config.py`;Test `tests/test_scout.py`、`tests/test_scout_watch.py`

**Interfaces:** `OpponentScout`(订阅者: `__call__(evt)` 收 `kind=="play"` 且 actor==对手 的 card_id;`reset()`);`scout_facts(st, scout, library, carddb) -> dict | None`(opp_class/牌库/手牌/played_n/match/**missing_names**(卡名在事实层就解析好, 措辞层零 carddb 依赖——沿 play_offer data 自带 names 的先例), 依赖 `consts.CLASS_ZH` 与 `HERO_ID_CLASS` 前缀兜底);config 新键 `scout_enabled=True`、`meta_decks_dir="data/meta_decks"`;watcher: GameScope 加 `scout/library/last_scout` 三字段, `_new_game` 建 scout 并订阅, `_after_batch` 末尾 `_emit_scout()`(变化才发), `KIND_SCOUT` 入 overlay 常量。

- [ ] **Step 1: 失败测试(追加 1 条: 收集过滤 + 事实装配合一)**

```python
# tests/test_scout.py 追加(同文件的 MetaDeck_of helper 可用)
from hsbot.scout import OpponentScout, scout_facts

def test_scout_collects_opponent_plays_and_facts():
    s = OpponentScout()
    s({"kind": "play", "card_id": "TID_001", "actor": 2, "friendly": 1})
    s({"kind": "play", "card_id": "CS2_008", "actor": 1, "friendly": 1})   # 我方: 不收
    s({"kind": "draw", "card_id": "X", "actor": 2, "friendly": 1})         # 非出牌
    assert s.played == {"TID_001"}
    s.reset(); assert s.played == set()
    class StubStore:                                    # scout_facts 只读查询, 桩即可
        def opponent_key(self): return 2
        def deck_count(self, k): return 18
        def hand(self, k): return [1, 2, 3]
        def hero(self, k):
            class H: card_id = "HERO_01a"               # HERO_01 前缀 → WARRIOR
            return H()
    lib = MetaLibrary([MetaDeck_of("AAEC1", "快攻战", {"TID_001", "A"})], 0.0)
    s.played.add("TID_001")
    f = scout_facts(StubStore(), s, lib, carddb=None)
    assert f["opp_class"] == "WARRIOR" and f["hand_n"] == 3 and f["deck_left"] == 18
    assert f["match"]["archetype"] == "快攻战" and f["match"]["score"] == 1.0
```

```python
# tests/test_scout_watch.py —— watcher 接线(既有 watcher 集成测试同款夹具风格)
def test_game_scope_has_scout_fields_and_reset_semantics():
    # _new_game 后: match.scout 存在且已订阅; 下一局整体替换(不残留上局出牌)
    ...(按 tests/test_watcher_integration.py 的既有夹具风格断言:
    喂一局含对手出牌的 fixture 日志 → match.scout.played 非空 →
    再喂含第二个 CREATE_GAME 的日志 → 新 match.scout.played 为空;
    喂的过程中 hub 收到过 kind==KIND_SCOUT 的 Msg 且 data 带 match 字段;
    cfg.scout_enabled=False 时收不到)
```

(具体 fixture 复用 `tests/fixtures/play_offer.log` 或既有最小对局日志;断言点如注释所列, 实现时按夹具真实结构落地。)

- [ ] **Step 2: 跑红** → **Step 3: 实现**

`scout.py` 追加:

```python
class OpponentScout:
    """store 事件订阅者: 只收对手的出牌事实(只读, 不改 store)。"""
    def __init__(self) -> None:
        self.played: set[str] = set()

    def __call__(self, evt: dict) -> None:
        if (evt.get("kind") == "play" and evt.get("card_id")
                and evt.get("actor") == evt.get("opp")):
            self.played.add(evt["card_id"])

    def reset(self) -> None:
        self.played = set()


def _class_of(st, key, carddb) -> str | None:
    hero = st.hero(key)
    cid = getattr(hero, "card_id", None) if hero is not None else None
    got = carddb.card_class(cid) if (carddb is not None and cid) else None
    if got:
        return got
    if cid:
        from .consts import HERO_ID_CLASS
        for prefix, cls in HERO_ID_CLASS.items():
            if cid.startswith(prefix):
                return cls
    return None


def scout_facts(st, scout, library, carddb) -> dict | None:
    """机读事实(spec §2.2): 措辞零 —— 文案在 render.scout_rows。
    missing_names 在事实层就解析成卡名(沿 play_offer data 自带 names 的先例)。库空/无对手 → None。"""
    opp = st.opponent_key()
    if opp is None:
        return None
    from .consts import class_zh
    cls = _class_of(st, opp, carddb)
    fmt = format_of(getattr(st, "meta", {}) or {})
    decks = library.decks(fmt, cls) if (library is not None and cls) else []
    m = match(scout.played, decks)
    names = None
    if m is not None:
        names = [carddb.name(c) if carddb is not None else c
                 for c in m["missing"]]
    return {"opp_class": cls, "opp_class_zh": class_zh(cls) if cls else None,
            "deck_left": st.deck_count(opp), "hand_n": len(st.hand(opp)),
            "played_n": len(scout.played),
            "match": m, "missing_names": names}
```

(`evt["opp"]`:store 事件带 `friendly` 字段;对手 = 非 friendly 的 actor。为不碰 store.py, 判定写成 `evt.get("actor") not in (None, evt.get("friendly"))` —— 事件里没有 opp 字段, 用这个式子;上面测试断言随之对齐。)

`config.py`:`DEFAULTS` 加 `"scout_enabled": True, "meta_decks_dir": "data/meta_decks"`;`_BOOL` 加 `"scout_enabled"`;`_PATH` 加 `"meta_decks_dir"`。

`watcher.py`:①`GameScope` 加 `scout: OpponentScout | None = None`、`library: MetaLibrary | None = None`、`last_scout: str | None = None`;②Watcher.__init__ 建 `self.library = MetaLibrary.load(cfg.meta_decks_dir)` + 记目录 mtime;③`_new_game` 里 `self.match.library = self._fresh_library()`,`self.match.scout = OpponentScout()`,`self.match.gs.subscribe(self.match.scout)`(订阅顺序在 `self._route` 之后, 独立 try 由 store 隔离);④`_after_batch` 的 `self._emit_stat()` 之后加 `self._emit_scout()`;⑤新方法:

```python
def _fresh_library(self):
    if self.library is None or self.library.stale(self.cfg.meta_decks_dir):
        self.library = MetaLibrary.load(self.cfg.meta_decks_dir)
    return self.library

def _emit_scout(self) -> None:
    """对手侦察(批尾): 变化才发 —— 文本进控制台/文件一行, 机读进悬浮窗。"""
    if not (self.cfg.scout_enabled and self.match and self.match.gs is not None
            and self.state == "IN_GAME"):
        return
    f = scout_facts(self.match.gs, self.match.scout, self.match.library,
                    self.carddb)
    if f is None:
        return
    text = scout_text(f)
    if text == self.match.last_scout:
        return
    self.match.last_scout = text
    self._emit(Msg(KIND_SCOUT, ui=text, data=f), KIND_SCOUT)
```

(imports: `from .scout import MetaLibrary, OpponentScout, scout_facts`;`from .render import scout_text`;`from .overlay import …, KIND_SCOUT`。)

- [ ] **Step 4: 跑绿**(test_scout + test_scout_watch + 既有 test_watcher_integration)

---

### Task 5: 措辞 `render.scout_rows / scout_text`

**Files:** Modify `hsbot/render.py`;Test `tests/test_scout_render.py`(新)

**Interfaces:** `scout_rows(f: dict) -> list[(text, tone)]`(纯 f, 卡名已在 `f["missing_names"]`):`对手行`(tone="stat", 职业中文名·牌库N·手牌N;职业未知→"未知职业")、`疑似行`(match 非空且 score≥0.4 → `疑似卡组: {archetype} {percent}` tone="advice";<0.4 不出该行, 阈值 0.4=低于它匹配无信息量, 注释给依据)、`missing 行`(match 非空 → `还可能有: 名A·名B·名C·名D` 取 `missing_names` 前 4, tone="dim");`scout_text(f) -> str`(控制台/文件一行 = 三行拼接或"对手 …(库空)")。**测试 1 条**覆盖:三行内容/低分隐藏/无库只有对手行/职业未知措辞。

- [ ] **Step 1: 失败测试**(覆盖: 三行内容/低分隐藏/无库只有对手行/职业未知措辞) → **Step 2: 跑红** → **Step 3: 实现**(render.py 尾部追加, `scout_rows`/`scout_text` 纯函数, carddb 参数传入) → **Step 4: 跑绿**

---

### Task 6: 悬浮窗收敛(overlay 手术)

**Files:** Modify `hsbot/overlay.py`;Test 更新 `tests/test_overlay_layout.py`、`tests/test_overlay_smoke.py`

**Interfaces:** 新 `_ScoutPanel(tk, parent, colors, font_size)`:`set(rows)`/`reset()`(同 _AdvicePanel 的行模式, 无"驻留"语义——每条 KIND_SCOUT 全量覆写);常量 `KIND_SCOUT = "scout"`;`OverlayWindow.run()` 改为:实底整窗(不再镂空)+ `_ScoutPanel` + `_AdvicePanel` + 撑满底色的 filler;poll 分流:KIND_SCOUT→scout.set(scout_rows(data))(rows 由 overlay 调 render 产生, 措辞归 render 的复用边同 _AdvicePanel 先例)、KIND_ADVICE→原逻辑、KIND_STAT→**忽略**(面板已删, 机读进文件链不变)、KIND_GAME_END→scout.reset()+advice.reset()、其余 kind→忽略(日志流删除);`_txt`/`_MAX_LINES`/Scrollbar/`_classify` 的链路色分支保留(文件记录仍用 ui 文本)。`overlay_log_transparent`/`_LOG_BG_MAGIC` 保留定义但不再使用(注释注明三区→侦察布局的 2026-11-28 用户定版)。

- [ ] **Step 1: 更新失败测试(2 条, 重写本文件并保留原 headless/重试夹具)**:①`test_scout_dispatch`:喂 KIND_SCOUT(机读 data)→渲染出"疑似卡组: …";喂 KIND_STAT → 不建任何格且不抛错;喂 KIND_GAME_END → scout 与推荐行全清;且 root 下无 Text 控件(日志流删除)。②几何记忆用例沿用(`data/overlay_state.json` 行为不变)。(test_overlay_smoke.py 中断言 `_txt` 的用例并入①, withdraw 隐藏纪律不变。)

- [ ] **Step 2: 跑红** → **Step 3: 实现**(按 Interfaces 逐条改 overlay.py;`scout_rows` 从 render import) → **Step 4: 跑绿**(全部 overlay 相关测试)

---

### Task 7: 回归 + 回放对拍 + 文档回填

- [ ] 全量 `python -m pytest -q`(基线 464+新增, 只允许新增用例数差异)
- [ ] **控制台对拍**:`python -m hsbot replay <语料切片>` 情报库空时, 输出仅多出"对手 …"情报行(理论上一局两三条, 随事实变化);其余行与基线逐字节一致 → 把切片回放输出 diff 存档贴出
- [ ] `python -m hsbot fetch-meta-decks` 真跑(联网, 用户批准)后: `python -m hsbot replay <切片>` 出现"疑似卡组"行;人工核对匹配对象与对手实际卡组
- [ ] 文档回填:spec 状态行改"阶段①已实施";ARCHITECTURE.md §2 表加 `hsbot/scout.py`(情报库/匹配/出牌收集——不做状态权威, 只读事件)与 overlay 新布局行;FOLLOWUPS 排队:§2.4 权重接口/对阵提示行/角标层/识图
- [ ] 汇总改动清单,**提交等用户确认**

---

## 自审记录

- 规格覆盖:spec §2.1(布局)→Task 6;§2.2(匹配)→Task 1/4;§2.3(库+抓取+探针口径)→Task 1/3;§2.4 明确本阶段不做(Global Constraints 与 Task 7 的 FOLLOWUPS 双处声明)。§0-G5 通用模式=库按 (格式,职业) 过滤+零硬编码卡名(Task 1/4)。
- 占位符:无 TBD;Task 4 watcher 测试的 fixture 断言点已列明, 夹具细节"按既有集成测试风格落地"是实施指引而非缺口(fixture 文件名已点名)。
- 类型一致:`match()` 返回 dict 的键在 Task 1/4/5 三处一致;`scout_rows` 的 tone 取值与 `_AdvicePanel._TONE_FG` 同表;`KIND_SCOUT` 在 overlay 定义、watcher/overlay 一处 import;`MetaDeck.cards` 为 frozenset(cid)(不含张数——匹配只看集合, 张数留库文件)。
- 风险披露:①`class_zh` 已在 consts(核实过);②`evt` 对手判定用 `actor != friendly`(不碰 store.py, WIP 保护区);③overlay surgery 会改写他人 WIP 文件——Task 0 基线=工作区现状, 改动前先 Read 现状再动手, 不回退不覆盖。
