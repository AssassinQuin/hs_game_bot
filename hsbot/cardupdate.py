"""卡表后台自动更新(T-4 2026-11-29)—— 启动时检查 HearthstoneJSON, 有更新才落盘。

职责: 下载(分块读+重试) → KEEP 精简 → 与现有文件字节比较 → 不同才原子替换
(临时文件 + os.replace, 防半包) → 可选 git 单文件提交+推送。
核心逻辑全部在此; scripts/fetch_cards.py 只是 CLI 壳(不重复造轮子),
hsbot/main.py 实时模式启动时以 daemon 线程调用 spawn_background_update。

设计要点:
- 字节级比较决定是否写盘: 内容相同绝不写盘(也就不会触发无谓的 git 提交)。
  可比性前提: 本模块写盘用固定序列化(json.dumps compact + UTF-8 字节)且
  走字节写入 —— 不用文本模式, 避免 Windows 换行翻译(\n→\r\n)破坏比较
  (旧 fetch_cards.py 用 write_text, 卡牌 text 字段内的 \n 曾被翻译成 \r\n)。
- 不热重载: carddb 在启动时一次性读卡表, 本线程更新落盘仅供下次启动生效
  (hsbot/main.py 接线处注释同样写明)。
- git 只动单文件领地: git commit -- <path> 是路径限定提交, 不会卷入其他
  暂存内容; push 失败只降级日志, 下次启动自愈补推(autoupdate_worker ①)。
- 绝不影响 bot: 线程内一切异常只打一行日志(spawn_background_update 兜底)。
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)

URL = "https://api.hearthstonejson.com/v1/latest/zhCN/cards.json"
# 与原 scripts/fetch_cards.py 逐字一致(2026-09-13 调研结论):
# 用 cards.json(全卡表)而非 cards.collectible.json: 附魅(e后缀)/衍生物(t后缀)/
# 英雄技能等不可收藏卡不在 collectible 子集里, 缺了只会显示原始 card_id
# (2026-09-13 实测: JAIL_907e02/CS2_017o/JAIL_877t 全部裸 ID)。
# 只保留 carddb.py 读取的字段, 缓存文件体积与加载时间保持可控。
KEEP = ("id", "name", "cost", "type", "dbfId", "text", "cardClass",
        # 引擎级机制标签(HsJson cards.json 自带, 2026-09-13 调研补收):
        # mechanics=["DREDGE"/"CHOOSE_ONE"/"BATTLECRY"...] 是效果编译器的
        # 数据级机制来源(卡牌无须逐张写死); set/rarity/spellSchool 备统计用
        "mechanics", "set", "rarity", "spellSchool")

USER_AGENT = "hsbot-fetch-cards/1.1 (github.com/hsbot)"
DOWNLOAD_TIMEOUT = 300   # 秒, 逐块读的 socket 超时(2026-11-28 实测 120s 读超时中断下载)
RETRIES = 2              # 下载失败额外重试次数(共 RETRIES+1 次尝试)
CHUNK_SIZE = 256 * 1024  # 分块读: 大文件不再一次性 resp.read(), 超时按块计
GIT_TIMEOUT = 120        # 单条 git 子进程超时(push 走网络, 给足余量)


# ---------- 下载与精简 ----------

def slim_cards(raw_cards: list) -> list[dict]:
    """按 KEEP 精简(与原 fetch_cards.py 同款推导, 值为 None 的字段剔除)。"""
    return [{k: c[k] for k in KEEP if c.get(k) is not None} for c in raw_cards]


def download_cards(url: str = URL, *,
                   timeout: int = DOWNLOAD_TIMEOUT, retries: int = RETRIES) -> list:
    """下载全量卡表并解析。分块读 + 失败重试(共 retries+1 次); 全败抛 RuntimeError。"""
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                buf = bytearray()
                while True:
                    chunk = resp.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    buf.extend(chunk)
            return json.loads(bytes(buf).decode("utf-8"))
        except Exception as exc:  # noqa: BLE001  网络/解析全归一类: 重试后统一上报
            last = exc
            log.warning("卡表下载失败(第 %d/%d 次尝试): %s", attempt + 1, retries + 1, exc)
    raise RuntimeError(f"卡表下载失败(共 {retries + 1} 次尝试): {last}") from last


# ---------- 比较 + 原子落盘 ----------

def _atomic_write_bytes(out: Path, data: bytes) -> None:
    """临时文件 + os.replace 原子落盘(防半包: 中途崩溃只会留下 .tmp, 主文件完整)。
    字节写入(不走文本模式): 避免平台换行翻译破坏与旧文件的字节可比性, 见模块注释。"""
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, out)
    finally:
        if tmp.exists():          # replace 成功后 tmp 已不存在; 失败时清掉半包
            tmp.unlink()


def check_and_update(path: str | Path, *, url: str = URL, retries: int = RETRIES,
                     timeout: int = DOWNLOAD_TIMEOUT) -> dict:
    """检查远端卡表并按需更新 → {changed, old_count, new_count}。

    - 下载内容先在内存精简/序列化, 与现有文件字节比较; 相同不写盘。
    - 不同才原子替换(临时文件 + os.replace), 保证盘上任何时刻都是完整文件。
    - 现有文件缺失/损坏: old_count 记 0, 由字节比较自然触发覆盖(自愈)。
    - 下载失败/内容不是 JSON 数组: 原样抛异常, 盘上文件分毫不动(坏数据不落盘)。
    """
    out = Path(path)
    old_bytes = out.read_bytes() if out.exists() else b""
    try:
        old_count = len(json.loads(old_bytes.decode("utf-8"))) if old_bytes else 0
    except Exception:  # noqa: BLE001  现有文件损坏不阻断更新, 交由字节比较覆盖
        old_count = 0

    raw = download_cards(url, timeout=timeout, retries=retries)
    if not isinstance(raw, list):
        raise ValueError(f"卡表下载内容不是 JSON 数组(不落盘): {type(raw).__name__}")
    slim = slim_cards(raw)
    new_bytes = json.dumps(slim, ensure_ascii=False,
                           separators=(",", ":")).encode("utf-8")
    if new_bytes == old_bytes:
        return {"changed": False, "old_count": old_count, "new_count": len(slim)}
    _atomic_write_bytes(out, new_bytes)
    return {"changed": True, "old_count": old_count, "new_count": len(slim)}


# ---------- git 单文件领地(自愈 + 自动推送) ----------

def _run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=GIT_TIMEOUT)


def git_dirty(path: str | Path) -> bool:
    """cards.zh.json 是否存在未提交改动(上次 push 失败遗留)。不在 git 仓库内
    或 git 出错一律 False(宁可不补推, 也不在非仓库环境误报)。"""
    p = Path(path)
    try:
        r = _run_git(["status", "--porcelain", "--", str(p)], cwd=p.parent)
        return r.returncode == 0 and bool(r.stdout.strip())
    except Exception:  # noqa: BLE001
        return False


def git_commit_push(path: str | Path, message: str) -> bool:
    """git add 单文件 + 路径限定 commit(git commit -- <path>) + push origin HEAD。

    路径限定提交保证即使索引里有他人暂存内容也绝不卷入(纪律: 只动自己领地)。
    任何一步失败只打一行日志并返回 False(改动已落盘, 下次启动自愈补推)。
    """
    p = Path(path)
    try:
        r = _run_git(["add", "--", str(p)], cwd=p.parent)
        if r.returncode != 0:
            raise RuntimeError(f"git add: {r.stderr.strip() or r.stdout.strip()}")
        r = _run_git(["commit", "-m", message, "--", str(p)], cwd=p.parent)
        if r.returncode != 0:
            raise RuntimeError(f"git commit: {r.stderr.strip() or r.stdout.strip()}")
        r = _run_git(["push", "origin", "HEAD"], cwd=p.parent)
        if r.returncode != 0:
            raise RuntimeError(f"git push: {r.stderr.strip() or r.stdout.strip()}")
        return True
    except Exception as exc:  # noqa: BLE001  push 失败只降级日志(含超时)
        log.warning("卡表 git 提交/推送失败: %s", exc)
        return False


# ---------- 启动后台任务 ----------

def autoupdate_worker(path: str | Path, *, autopush: bool = True,
                      do_update: bool = True, url: str = URL) -> dict | None:
    """后台线程任务主体(异常向上抛, 由 spawn_background_update 兜底打日志)。

    ① 自愈: 卡表存在未提交改动(上次 push 失败遗留) → 补一次 commit+push;
    ② 检查更新: do_update 时下载比较, 有变化才原子落盘;
    ③ 推送: 实际更新且 autopush → "data: 卡表自动更新 N→M" 单文件提交+推送。
    """
    p = Path(path)
    if autopush and git_dirty(p):
        ok = git_commit_push(p, "data: 卡表自动更新(自愈补推上次未推送的遗留改动)")
        log.info("卡表自愈补推: %s", "成功" if ok else "失败(下次启动再试)")
    if not do_update:
        return None
    res = check_and_update(p, url=url)
    if not res["changed"]:
        log.info("卡表已是最新: %d 张", res["new_count"])
        return res
    log.info("卡表已更新: %d → %d 张(下次启动生效, 不热重载 carddb)",
             res["old_count"], res["new_count"])
    if autopush and not git_commit_push(
            p, f"data: 卡表自动更新 {res['old_count']}→{res['new_count']}"):
        log.warning("卡表推送失败(降级: 改动已落盘, 下次启动自愈补推)")
    return res


def spawn_background_update(cfg) -> threading.Thread | None:
    """实时模式启动时调用: 起 daemon 线程跑 autoupdate_worker, 绝不阻塞启动。

    card_db_autoupdate=False → 不下载只自愈; card_db_autopush=False → 只更新
    不推送; 两者都关 → 不起线程返回 None。线程内一切异常只打一行日志,
    绝不影响 bot 运行; 更新落盘后下次启动生效(不热重载 carddb)。
    """
    do_update = bool(getattr(cfg, "card_db_autoupdate", True))
    autopush = bool(getattr(cfg, "card_db_autopush", True))
    if not (do_update or autopush):
        return None
    path = Path(cfg.cache_dir) / "cards.zh.json"

    def _job() -> None:
        try:
            autoupdate_worker(path, autopush=autopush, do_update=do_update)
        except Exception as exc:  # noqa: BLE001  更新失败绝不影响 bot
            log.warning("卡表自动更新失败(不影响 bot): %s", exc)

    t = threading.Thread(target=_job, daemon=True, name="hsbot-cardupdate")
    t.start()
    log.info("卡表自动更新线程已启动: %s(下载/比较在后台进行)", path)
    return t
