"""测试基建 —— 直接构造 hslog packet 喂 store(不经日志行, 格式零风险)。

构造器签名与 hslog 1.20 packets.py 对齐; tags 一律 [(GameTag, int)] 列表。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hearthstone.enums import BlockType, CardType, ChoiceType, GameTag, Zone
from hslog import packets
from hslog.player import PlayerManager

from hsbot.carddb import CardDB
from hsbot.store import GameStore

TS = "2026-09-08 20:00:00.0000000"


def mk_pm() -> PlayerManager:
    """两个玩家: entity 2=pid1(湫然#51704), entity 3=pid2(对手)。"""
    pm = PlayerManager()
    pm.create_or_update_player(entity_id=2, player_id=1, is_ai=False)
    pm.create_or_update_player(entity_id=3, player_id=2, is_ai=False)
    return pm


def mk_create_game() -> packets.CreateGame:
    pm = mk_pm()
    p = packets.CreateGame(TS, 1)
    p.tags = []
    p.players = [
        packets.CreateGame.Player(TS, pm.get_player_by_entity_id(2), 1, 2, 1),
        packets.CreateGame.Player(TS, pm.get_player_by_entity_id(3), 2, 2, 2),
    ]
    return p


def _tag(name: str):
    """GameTag 成员名 → 枚举; 旧版包缺名时回退 consts 数值(PREPARE 族)。"""
    try:
        return GameTag[name]
    except KeyError:
        from hsbot.consts import TAG_PREPARE, TAG_PREPARING
        return {"PREPARING": TAG_PREPARING, "PREPARE": TAG_PREPARE}[name]


def mk_full(eid: int, cid: str | None, **tags: int) -> packets.FullEntity:
    """tags 关键字 = GameTag 成员名(如 ZONE=1 / CARDTYPE=4), 值为裸 int。"""
    p = packets.FullEntity(TS, eid, cid)
    p.tags = [(_tag(k), v) for k, v in tags.items()]
    return p


def mk_show(eid: int, cid: str, **tags: int) -> packets.ShowEntity:
    p = packets.ShowEntity(TS, eid, cid)
    p.tags = [(_tag(k), v) for k, v in tags.items()]
    return p


def mk_tag(entity, tag: GameTag, value: int) -> packets.TagChange:
    return packets.TagChange(TS, entity, tag, value)


def mk_hide(eid: int, zone) -> packets.HideEntity:
    return packets.HideEntity(TS, eid, zone)


def mk_block(btype: BlockType, entity, target=0) -> packets.Block:
    b = packets.Block(TS, entity, btype, None, None, None, target, None, None)
    return b


def _ref(entity_id: int):
    return mk_pm().get_player_by_entity_id(entity_id)


def mk_choices_mulligan(entity_id: int, cid: int, eids: list[int]) -> packets.Choices:
    p = packets.Choices(TS, _ref(entity_id), cid, 1, ChoiceType.MULLIGAN, 0, len(eids))
    p.choices = list(eids)
    return p


def mk_send_mulligan(cid: int, eids: list[int]) -> packets.SendChoices:
    p = packets.SendChoices(TS, cid, ChoiceType.MULLIGAN)
    p.choices = list(eids)
    return p


def mk_choices_general(entity_id: int, cid: int, eids: list[int]) -> packets.Choices:
    p = packets.Choices(TS, _ref(entity_id), cid, 2, ChoiceType.GENERAL, 1, len(eids))
    p.choices = list(eids)
    return p


def mk_send_general(cid: int, eids: list[int]) -> packets.SendChoices:
    p = packets.SendChoices(TS, cid, ChoiceType.GENERAL)
    p.choices = list(eids)
    return p


class EventLog:
    """store.subscribe 的收集器。"""

    def __init__(self):
        self.events: list[dict] = []

    def __call__(self, evt: dict) -> None:
        self.events.append(dict(evt))

    def kinds(self) -> list[str]:
        return [e["kind"] for e in self.events]

    def by_kind(self, kind: str) -> list[dict]:
        return [e for e in self.events if e["kind"] == kind]


def hero_packets(eid: int, cid: str, ctrl: int) -> list:
    return [mk_full(eid, cid, CARDTYPE=CardType.HERO.value, ZONE=Zone.PLAY.value,
                    CONTROLLER=ctrl, HEALTH=30)]


# ================= 组合级 helper(冗余#6: 三处 _store/_heroes 收敛于此) =================

class EmptyTree:
    """无包的 packet 树占位(store 构造参数; 查询走手工 apply)。"""

    def __iter__(self):
        return iter(())


def mk_store(battletag: str = "湫然#51704") -> tuple[GameStore, EventLog]:
    """开局态 store(已 CREATE_GAME + friendly=1)+ 事件收集器。
    carddb 指向不存在路径 → 降级模式 name()=card_id。"""
    carddb = CardDB("/nonexistent/cards.json")
    st = GameStore(carddb=carddb, battletag=battletag,
                   tree=EmptyTree(), player_manager=mk_pm())
    log = EventLog()
    st.subscribe(log)
    st.apply(mk_create_game())
    st.note_friendly(1)
    return st, log


def mk_heroes(st) -> None:
    """双方英雄: entity 4=pid1(我), entity 5=pid2(对面)。"""
    st.apply(mk_full(4, "HERO_01a", CARDTYPE=CardType.HERO.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=1, HEALTH=30))
    st.apply(mk_full(5, "HERO_02a", CARDTYPE=CardType.HERO.value,
                     ZONE=Zone.PLAY.value, CONTROLLER=2, HEALTH=30))


# ================= 执行层安全网:测试零注入、零副作用 =================
# 在 conftest 导入时(早于任何测试模块被 import)就替换掉真实系统调用:
# ① send_mouse —— 测试进程里出现任何真实注入都直接失败;
# ② enable_dpi_awareness —— 测试进程里置位 DPI 感知会改变本进程的坐标系,干扰后面的用例
# (docs/superpowers/specs/2026-11-27-autoplay-executor-design.md §6.6)。
# 是否真的装上了由 tests/test_executor_win.py 自检(结构性断言,不发任何东西)。


def _forbidden_send_mouse(self, nx, ny, flags):
    raise AssertionError("测试禁止真实鼠标注入(用 NullBackend / FakeApi)")


def _forbidden_enable_dpi(self):
    raise AssertionError("测试禁止置位进程 DPI 感知(会改变本进程的坐标系)")


try:
    from hsbot.executor import win as _executor_win
except ModuleNotFoundError:  # 只放行"执行层尚未建包";其他导入错误照常抛出
    _executor_win = None
else:
    _executor_win.WinApi.send_mouse = _forbidden_send_mouse
    _executor_win.WinApi.enable_dpi_awareness = _forbidden_enable_dpi
