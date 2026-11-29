"""对面牌库总数活账(2026-11-29 战士局实证回归钉子)。

bug 现场(boarlock g05 回放): 留牌包捕获 总数=30 后, 对面 T1 触发
破链灾星霍格(开局)复制 3 张传说入牌库, 剩余 26→29 跳增, 但一次性捕获的
总数停在 30 —— "牌库30·剩29"自相矛盾, 之后剩余会超过总数。
修法: 总数改活账 = 剩余 + 已离库未回(换牌回库销账不虚抬, 复制入库自动抬)。
"""
import pytest
from hearthstone.enums import CardType, GameTag, Zone

from tests.conftest import (mk_choices_mulligan, mk_full, mk_heroes,
                            mk_store, mk_tag)

pytestmark = [pytest.mark.usefixtures()]


def _mk_warrior_start(st) -> None:
    """对面(pid2, 先手) 26 库 + 4 手; 我方英雄在场(friendly=1 已由 mk_store
    建)。FIRST_PLAYER 打在对面 player 实体(entity 3)上 —— 捕获公式用它判
    先手(无硬币 -1 口径)。"""
    mk_heroes(st)
    st.apply(mk_tag(3, GameTag.FIRST_PLAYER, 1))     # 对面=先手(无硬币)
    for i in range(26):
        st.apply(mk_full(100 + i, f"CS2_1{i:02}",
                         CARDTYPE=CardType.MINION.value,
                         ZONE=Zone.DECK.value, CONTROLLER=2))
    for i in range(4):
        st.apply(mk_full(200 + i, f"CS2_2{i:02}",
                         CARDTYPE=CardType.MINION.value,
                         ZONE=Zone.HAND.value, CONTROLLER=2))


def test_capture_and_baseline():
    """留牌包捕获: 总数=30, 已离库基线=总数-现存=4(=非硬币手牌)。"""
    st, _log = mk_store()
    _mk_warrior_start(st)
    st.apply(mk_choices_mulligan(3, 1, [200, 201, 202, 203]))
    assert st.opp_deck_total == 30
    assert st.opp_deck_exited == 4
    assert st.opp_deck_total_now() == 30


def test_hogger_copy_raises_total():
    """霍格复制=新实体入库: 剩余跳增, 活账总数同步上浮(旧实现冻结在 30)。"""
    st, _log = mk_store()
    _mk_warrior_start(st)
    st.apply(mk_choices_mulligan(3, 1, [200, 201, 202, 203]))
    st.apply(mk_full(300, "JAIL_384c", CARDTYPE=CardType.MINION.value,
                     ZONE=Zone.DECK.value, CONTROLLER=2))
    assert st.deck_count(2) == 27                    # 剩余 26→29 口径同 g05
    assert st.opp_deck_total_now() == 31             # 27 + 已离库 4


def test_mulligan_return_does_not_inflate():
    """换牌回库: 离过库的实体回 DECK → 销账, 总数不虚抬。"""
    st, _log = mk_store()
    _mk_warrior_start(st)
    st.apply(mk_choices_mulligan(3, 1, [200, 201, 202, 203]))
    st.apply(mk_tag(200, GameTag.ZONE, Zone.DECK.value))   # 换入: 回库
    assert st.opp_deck_exited == 3
    assert st.opp_deck_total_now() == 30             # 总数不动
    st.apply(mk_tag(100, GameTag.ZONE, Zone.HAND.value))   # 再抽一张
    assert st.opp_deck_exited == 4
    assert st.opp_deck_total_now() == 30             # 总数不动(30 = 26 + 4)


def test_draw_keeps_total():
    """正常抽牌: 剩余降/已离库升, 总数恒定(既有行为零变化)。"""
    st, _log = mk_store()
    _mk_warrior_start(st)
    st.apply(mk_choices_mulligan(3, 1, [200, 201, 202, 203]))
    for eid in (100, 101, 102):
        st.apply(mk_tag(eid, GameTag.ZONE, Zone.HAND.value))
    assert st.opp_deck_total_now() == 30


def test_no_capture_stays_none():
    """无留牌包(切片/截断) → 基线不落, 总数诚实 None(既有行为)。"""
    st, _log = mk_store()
    _mk_warrior_start(st)
    assert st.opp_deck_total is None
    assert st.opp_deck_exited is None
    assert st.opp_deck_total_now() is None
