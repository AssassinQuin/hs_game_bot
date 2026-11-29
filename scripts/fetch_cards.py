"""刷新中文卡表缓存 —— CLI 壳, 核心逻辑在 hsbot/cardupdate.py(T-4 2026-11-29)。

用法: python scripts/fetch_cards.py [--out data/cache/cards.zh.json]

下载(分块读+重试)/KEEP 精简/内容比较/原子落盘与 bot 启动自动更新共用同一
实现(不重复造轮子), 见 hsbot/cardupdate.py。--out 语义不变(目标路径);
内容与现有文件相同则不写盘。全量 cards.json(而非 collectible 子集)的取舍
依据见 hsbot/cardupdate.py 的 KEEP 注释。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hsbot.cardupdate import URL, check_and_update


def main() -> int:
    ap = argparse.ArgumentParser(description="刷新中文卡表缓存(全量+精简)")
    ap.add_argument("--out", default="data/cache/cards.zh.json")
    ap.add_argument("--url", default=URL)
    args = ap.parse_args()

    res = check_and_update(args.out, url=args.url)
    tag = "已更新" if res["changed"] else "与现有内容一致, 未写盘"
    print(f"完成: {res['new_count']} 张卡({tag}) -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
