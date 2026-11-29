"""入口: python -m hsbot [--config config.yaml] [replay <log> | import-all]

配置一律 config.yaml(优先级: 子命令注入 > config.yaml > 内置默认)。
悬浮窗开启时: watcher 跑后台线程, tkinter 主循环占主线程(Windows 要求)。
"""
from __future__ import annotations

import argparse
import logging
import sys
import threading
from pathlib import Path

from .carddb import CardDB
from .config import Config
from .watcher import Watcher

log = logging.getLogger("hsbot.main")


def _setup_logging(data_dir) -> None:
    """诊断日志双通道: 文件 DEBUG 完整(含时间/模块/堆栈), 控制台只出 WARNING+。"""
    log_dir = Path(data_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.handlers.clear()        # 幂等: 重复调用不叠加 handler
    root.setLevel(logging.DEBUG)
    fh = logging.FileHandler(log_dir / "hsbot.log", encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    sh = logging.StreamHandler(sys.stderr)
    sh.setLevel(logging.WARNING)
    sh.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)
    root.addHandler(sh)
    logging.getLogger("hslog").setLevel(logging.ERROR)   # 第三方 warning(Orphaned BLOCK_END 等)不扰控制台


def run_import_all(cfg, carddb) -> None:
    from .corpus import CorpusExporter
    CorpusExporter(cfg, carddb).import_all()


def run_import_slices(cfg, carddb) -> None:
    """语料自带 .power.log 切片回放导入(原日志已被客户端轮转删除的会话)。"""
    from .corpus import CorpusExporter
    CorpusExporter(cfg, carddb).import_slices()


def run_parse_cards(cfg, carddb) -> None:
    """批量增量编译"出现过的卡牌" → 效果 IR 缓存。
    扫描全集 = live 日志目录 + 训练语料切片(客户端会轮转删除老会话日志,
    语料切片是历史对局的持久全集) + 登记卡表。"""
    import json
    from .analysis import EffectAnalyzer, collect_card_ids
    from .effects import EffectCache

    root = Path(cfg.logs_dir)
    logs = sorted(root.glob("Hearthstone_*/Power.log")) if root.exists() else []
    corpus = sorted((Path(cfg.data_dir) / "training").rglob("*.power.log"))
    ids = collect_card_ids(logs + corpus)
    decklist = Path(cfg.data_dir) / "decks" / "decklist.json"
    if decklist.exists():
        try:
            data = json.loads(decklist.read_text(encoding="utf-8"))
            ids.update(data.get("cards", {}))
        except Exception:  # noqa: BLE001
            pass
    cache = EffectCache(Path(cfg.cache_dir) / "effects.json")
    stats = EffectAnalyzer(carddb, cache).compile_seen_cards(cache, ids)
    kinds = " / ".join(f"{k} {n}" for k, n in
                       sorted(stats["kinds"].items(), key=lambda x: -x[1]))
    print("── 卡牌解析(parse-cards) ──")
    print(f"  出现卡牌: {stats['total']} | 新编译 {stats['compiled']} | "
          f"复用 {stats['reused']} | 卡表缺失 {stats['missing']}")
    in_db = stats["total"] - stats["missing"]
    print(f"  覆盖: {stats['covered']}/{in_db} | 未覆盖 {stats['uncovered']} "
          f"(无文本 {stats['notext']})")
    if kinds:
        print(f"  效果分布: {kinds}")
    print(f"  IR 缓存: {Path(cfg.cache_dir) / 'effects.json'}")


def build_config(argv: list[str] | None) -> tuple[Config, argparse.Namespace]:
    ap = argparse.ArgumentParser(prog="hsbot",
                                 description="奇迹德实时军师 (配置见 config.yaml)")
    ap.add_argument("--config", default=None, help="配置文件路径(默认 ./config.yaml)")
    sub = ap.add_subparsers(dest="cmd")
    p_replay = sub.add_parser("replay", help="重放静态日志(开发/验收用, 自动关悬浮窗)")
    p_replay.add_argument("log", help="Power.log 路径")
    sub.add_parser("import-all", help="批量解析 logs_dir 下所有会话日志 -> 训练语料")
    sub.add_parser("import-slices",
                   help="语料自带 .power.log 切片回放导入(原日志已删的会话)")
    sub.add_parser("parse-cards", help="批量增量编译出现过的卡牌 -> 效果 IR 缓存")
    args = ap.parse_args(argv)

    overrides: dict = {"config": args.config}
    if args.cmd == "replay":
        overrides["replay"] = args.log
        overrides["overlay_enabled"] = False
    return Config.load(overrides), args


def main(argv=None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

    cfg, args = build_config(argv)
    _setup_logging(cfg.data_dir)
    carddb = CardDB(cfg.cache_dir / "cards.zh.json")

    if args.cmd == "import-all":
        run_import_all(cfg, carddb)
        return
    if args.cmd == "import-slices":
        run_import_slices(cfg, carddb)
        return
    if args.cmd == "parse-cards":
        run_parse_cards(cfg, carddb)
        return

    # ---- 输出枢纽: 控制台 + 会话记录文件 + 悬浮窗(永远存在, 无悬浮窗时 console-only) ----
    from .overlay import KIND_ERROR, Msg, OutputHub    # 不依赖 tkinter, 顶层 import 安全
    OverlayWindow = None                   # 悬浮窗类: tkinter 不可用时保持 None(降级)
    if cfg.overlay_enabled:
        try:
            import tkinter  # noqa: F401  探测 tkinter 可用性
            from .overlay import OverlayWindow
        except Exception as exc:  # noqa: BLE001  无 tkinter 环境降级
            print(f"! 悬浮窗不可用({exc}), 仅控制台输出")

    hub = OutputHub(console=cfg.console_echo if OverlayWindow is not None else True,
                    to_overlay=OverlayWindow is not None)

    watcher = Watcher(cfg, carddb, out=hub, hub=hub)

    # 卡表后台自动更新(T-4 2026-11-29): 仅实时模式(回放/子命令早退不走此)。
    # daemon 线程绝不阻塞启动; 下载/比较/落盘/推送一切失败只打一行日志,
    # 绝不影响 bot。不热重载 carddb —— carddb 在上方已一次性读卡表,
    # 更新落盘后下次启动生效(hsbot/cardupdate.py)。
    if not cfg.replay:
        from .cardupdate import spawn_background_update
        spawn_background_update(cfg)

    def run_bot() -> None:
        try:
            if cfg.replay:
                watcher.run_replay(cfg.replay)
            else:
                watcher.run_live()
        except Exception:  # noqa: BLE001  监控线程死亡必须可见(曾静默假死一下午)
            log.exception("监控线程终止")
            hub(Msg(KIND_ERROR, ui="! 监控线程已退出, 请重启 hsbot(详见 data/logs/hsbot.log)"))

    if hub.q is not None:        # 悬浮窗模式: tkinter 占主线程
        t = threading.Thread(target=run_bot, daemon=True, name="hsbot-watcher")
        t.start()
        try:
            OverlayWindow(cfg, hub.q).run()
        finally:
            print("悬浮窗已关闭, 监控退出。")
    else:
        try:
            run_bot()
        except KeyboardInterrupt:
            print("已退出。")


if __name__ == "__main__":
    main()
