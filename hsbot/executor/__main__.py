"""入口:python -m hsbot.executor probe —— 只读诊断,不发送任何输入。

回答实机验证(E1.5)之前的三个事实:进程 DPI 感知是否已置位、虚拟屏幕多大、炉石窗口在哪。
注意:probe 会置位本进程的 DPI 感知,只应在独立进程里跑(不要在有悬浮窗的进程里调用)。
退出码:0 找到炉石窗口 / 3 未找到 / 1 诊断自身无法进行 / 2 用法错误。
未预料的异常不吞:带堆栈直接退出,那属于需要修的缺陷。
"""
from __future__ import annotations

import argparse
import sys

EXIT_FOUND, EXIT_ERROR, EXIT_USAGE, EXIT_NOT_FOUND = 0, 1, 2, 3


def probe(api=None, out=print) -> int:
    """跑诊断并返回退出码。api / out 可注入,供测试在不开游戏时验证。"""
    from .win import ExecutorUnavailable, GameWindowCriteria, WinApi, select_game_window
    try:
        if api is None:
            api = WinApi()
    except ExecutorUnavailable as exc:
        print(f"! {exc}", file=sys.stderr)
        return EXIT_ERROR
    before = api.dpi_awareness()
    api.enable_dpi_awareness()
    aware = api.dpi_awareness() >= 1
    unit = "物理像素" if aware else "逻辑像素:进程不感知 DPI,不可用于点击"
    out(f"DPI 感知: {before} → {api.dpi_awareness()} (0 不感知 / 1 系统级 / 2 每显示器)")
    vs = api.virtual_screen()
    out(f"虚拟屏幕: left={vs.left} top={vs.top} {vs.width}x{vs.height} ({unit})")
    try:
        windows = api.windows()
    except ExecutorUnavailable as exc:
        print(f"! {exc}", file=sys.stderr)
        return EXIT_ERROR
    game = select_game_window(windows)
    if game is None:
        out(f"未找到炉石窗口(共扫描 {len(windows)} 个可见窗口)")
        cls_prefix = GameWindowCriteria().cls_prefix
        for w in windows:
            if w.cls.startswith(cls_prefix):
                out(f"  候选(未通过判据): hwnd={w.hwnd} 类={w.cls} "
                    f"进程={w.proc_name!r} 标题={w.title!r}")
        return EXIT_NOT_FOUND
    c = game.client
    out(f"炉石窗口: hwnd={game.hwnd} 类={game.cls} 进程={game.proc_name} 标题={game.title!r}")
    out(f"客户区: left={c.left} top={c.top} {c.width}x{c.height} ({unit})"
        f" | 前台={'是' if game.is_foreground else '否'}")
    return EXIT_FOUND


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hsbot.executor", description="执行层(手):默认不注入任何输入")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("probe", help="只读诊断:DPI 感知 / 虚拟屏幕 / 炉石窗口位置,不发送输入")
    args = parser.parse_args(argv)
    if args.cmd != "probe":
        parser.print_help(sys.stderr)
        return EXIT_USAGE
    return probe()


if __name__ == "__main__":
    sys.exit(main())
