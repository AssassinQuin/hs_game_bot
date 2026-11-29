"""悬浮窗冒烟: 全形态消息刷新不炸; 单条坏消息不杀死 120ms 刷新链(2026-09-13)。
2026-11-29 四点定版: 底部日志展示区已移除(③) —— 渲染面=面板, 控制台/会话
文件不受影响; 窗口几何记忆不变。"""
import queue

import pytest

tk = pytest.importorskip("tkinter")
_ORIG_MAINLOOP = tk.Tk.mainloop


@pytest.fixture()
def ensure_display():
    try:
        root = tk.Tk()
        root.withdraw()          # 探测窗不闪现桌面(测试不扰机器前台)
        root.destroy()
    except Exception as exc:  # noqa: BLE001  无显示环境
        pytest.skip(f"无可用显示: {exc}")


def _run_with_auto_close(monkeypatch, q, after_ms=360, data_dir="."):
    # 360ms = 3 个 120ms 刷新周期(消息 run() 前已全部入队, 首 poll 即清空)
    """mainloop 注入定时 destroy: 刷新链若断, 定时器仍会收窗, 测试不悬挂。
    窗口一律 withdraw + 不置顶 —— 测试不显示 UI(2026-09-13 用户要求),
    刷新链(after/坏消息隔离)逻辑照常被覆盖。"""
    from hsbot.config import Config
    from hsbot.overlay import OverlayWindow

    cfg = Config.load({"overlay_enabled": True, "overlay_topmost": False,
                       "data_dir": data_dir})
    orig = tk.Tk.mainloop
    holder: dict = {}      # 销毁前抓取面板终态(mainloop 退出后 Tk 命令失效)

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
                holder["tabs"] = [l.cget("text")
                                  for l in win._sidebar._tab_labels]
                holder["style_title"] = win._sidebar._style_title.cget("text")
            self.destroy()

        self.after(after_ms, _close)
        orig(self, n)

    monkeypatch.setattr(tk.Tk, "mainloop", mainloop_with_close)
    import time
    last = None
    for i in range(3):        # 本机 tk DLL 初始化偶发抖动, 重试
        if i:
            time.sleep(0.5)
        try:
            win = OverlayWindow(cfg, q)
            holder["win"] = win
            win.run()
            return win, holder
        except tk.TclError as exc:
            last = exc
    raise last


def test_overlay_smoke_all_message_kinds(ensure_display, monkeypatch, tmp_path):
    """全形态消息刷新不炸; 渲染面=面板: stat → 顶部第一行,
    matchup_advice → 疑似卡组 tab(2026-11-29 四点定版)。"""
    q = queue.Queue()
    q.put(("game_end", "──── 对局结束 ──── Player1=WON / Player2=LOST"))
    for kind, text in [("notice", "监控会话: Hearthstone_x │ 卡组=奇迹德"),
                       ("chain", "[T1·我] 起手可留: 黑市拍卖师、雷霆绽放、月火术"),
                       ("snapshot", "── T1 第1局(回合结束) 我:水晶1/1 ──"),
                       ("error", "! 监控线程已退出, 请重启 hsbot")]:
        q.put((kind, text))
    # 新形态: KIND_STAT 带机读字段(4 元组) → 上区走面板
    q.put(("stat", "敌 40(40血+0甲) │ 斩杀 14(手0+库14+场0) │ 法强 0\n"
                   "回费 +10(手2+库8) │ 费 组45/库33/手12 │ 减2(生命缚誓者的礼物)",
           "stat",
           {"enemy_total": 40, "enemy_hp": 40, "enemy_armor": 0,
            "opp_deck_total": 40, "opp_deck_left": 37,
            "lethal": 14, "lethal_hand": 0, "lethal_deck": 14,
            "lethal_board": 0, "can_kill": False, "spellpower": 0,
            "ramp": 10, "ramp_hand": 2, "ramp_deck": 8,
            "cost_list": 45, "cost_deck": 33, "cost_hand": 12,
            "discount": {"cards": 1, "total": 2,
                         "sources": ["生命缚誓者的礼物"]}}))
    # 侧栏形态: kind='matchup_advice' 带契约载荷(2026-11-29 T-3 消费契约)
    q.put(("matchup_advice", "疑似卡组: 奇迹德 90%", "",
           {"candidates": [{"archetype": "奇迹德", "similarity": 0.9,
                            "deck_code": "AAEC", "decklist": [], "seen_ids": []}],
            "opponent_class": "DRUID", "inflated_hint": False,
            "advice_lines": ["优先留解场"]}))
    _, h = _run_with_auto_close(monkeypatch, q, data_dir=str(tmp_path))
    assert q.empty(), "消息队列应被消费完"
    assert h["top"] == {"hp": "40", "armor": "+0", "deck": "40",
                        "left": "剩 37"}
    assert h["tabs"] == ["奇迹德 90%", "", ""]   # 仅1候选: 空槽位文本清空
    assert h["style_title"] == "流派推荐 ▾"


def test_stat_panel_extra_fields_ignored(ensure_display):
    """上区面板(2026-11-29 用户追加令: 五格整体下线): stat 携带 lethal/
    mana/ramp/cost/discount 等旧键被忽略不崩, 只出首行+注记; 首行常驻
    占位; 无机读字段的旧形态走原文兜底行(set_raw)。"""
    root = tk.Tk()
    root.withdraw()                    # 测试不显示 UI
    try:
        from hsbot.overlay import _DEFAULT_COLORS, _StatPanel
        p = _StatPanel(tk, root, dict(_DEFAULT_COLORS), 10)
        base = {"enemy_total": 40, "enemy_hp": 40, "enemy_armor": 0,
                "lethal": 14, "lethal_hand": 0, "lethal_deck": 14,
                "lethal_board": 0, "can_kill": True, "spellpower": 0,
                "ramp": 10, "ramp_hand": 2, "ramp_deck": 8,
                "cost_list": 45, "cost_deck": 33, "cost_hand": 12,
                "discount": {"cards": 1, "total": 2,
                             "sources": ["生命缚誓者的礼物"]}}
        p.update(base)
        assert not hasattr(p, "cells")             # 五格已下线
        assert p._cells["hp"][2].cget("text") == "40"
        assert p._cells["armor"][2].cget("text") == "+0"
        assert p._cells["deck"][0].winfo_manager() == ""   # 无牌库字段: 隐藏
        p.update({**base, "opp_deck_total": 40, "opp_deck_left": 37})
        assert p._cells["deck"][2].cget("text") == "40"
        assert p._left.cget("text") == "剩 37"
        p.set_raw("兜底文本行")
        assert p._raw.cget("text") == "兜底文本行"
    finally:
        root.destroy()


def test_overlay_survives_bad_message(ensure_display, monkeypatch, tmp_path):
    """坏消息(None 文本)曾会让 after 刷新链断掉 → 悬浮窗永久冻结。
    日志面已移除(③): 刷新链存活以"坏消息之后的 stat 面板已刷新"验证。"""
    q = queue.Queue()
    q.put(("chain", "[T1·我] 正常行"))
    q.put((None, None))                        # 坏形态: 分发时 TypeError
    q.put(("stat", "敌 40 │ 斩杀 14", "stat",
           {"enemy_total": 40, "enemy_hp": 40, "enemy_armor": 0,
            "lethal": 14, "lethal_hand": 0, "lethal_deck": 14,
            "lethal_board": 0, "can_kill": False, "spellpower": 0,
            "ramp": 10, "ramp_hand": 2, "ramp_deck": 8,
            "cost_list": 45, "cost_deck": 33, "cost_hand": 12,
            "discount": {"cards": 1, "total": 2, "sources": []}}))
    _, h = _run_with_auto_close(monkeypatch, q, data_dir=str(tmp_path))
    # 坏消息只丢自己: 之后的 stat 必须已渲染(否则刷新链断了 → 冻结)
    assert h["top"] == {"hp": "40", "armor": "+0"}
    assert q.empty()


def test_overlay_geometry_persisted(tmp_path, monkeypatch):
    """窗口位置/大小记忆: 拖动后关窗, overlay_state.json 留下 geometry。"""
    import json
    from hsbot.config import Config
    from hsbot.overlay import OverlayWindow

    cfg = Config.load({"overlay_enabled": True, "overlay_topmost": False,
                       "data_dir": str(tmp_path)})
    q = queue.Queue()
    win = OverlayWindow(cfg, q)

    class _Ev:                                 # Configure 事件最小桩
        widget = None

    def fake_mainloop(self, n=0):
        self.withdraw()                                           # 测试不弹窗
        _Ev.widget = self

        def drag():
            self.geometry("500x600+40+50")
            win._on_configure(_Ev())    # withdraw 无 Configure 事件, 手动喂

        self.after(100, drag)
        self.after(1050, self.destroy)                            # drag+防抖800ms=900, 余150ms
        _ORIG_MAINLOOP(self, n)

    monkeypatch.setattr(tk.Tk, "mainloop", fake_mainloop)
    win.run()

    state_file = tmp_path / "overlay_state.json"
    assert state_file.exists(), "几何状态未保存"
    data = json.loads(state_file.read_text(encoding="utf-8"))
    # withdraw 窗口: Windows Tk 不改未映射窗口的尺寸, 位置生效 —— 校验拖动
    # 后的位置被捕获即覆盖"变更→防抖→落盘"链(初始是 +8+120)
    assert data["geometry"].endswith("+40+50")
