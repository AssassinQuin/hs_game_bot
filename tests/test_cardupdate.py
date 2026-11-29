"""T-4 卡表自动更新(hsbot/cardupdate.py)—— 比较逻辑/原子落盘/坏数据不落盘/
线程异常隔离/git 单文件领地/gitignore 放行。

git 相关用例在 tmp_path 临时仓库内自建 origin/工作克隆, 绝不触碰本仓库状态
(唯一例外 test_gitignore*, 只读 check-ignore, 不写不提交)。
"""
import json
import logging
import subprocess
from pathlib import Path

import pytest

from hsbot import cardupdate
from hsbot.cardupdate import (
    autoupdate_worker,
    check_and_update,
    download_cards,
    git_commit_push,
    git_dirty,
    slim_cards,
    spawn_background_update,
)
from hsbot.config import Config

REPO = Path(__file__).resolve().parents[1]


# ================= 精简 =================

def test_slim_cards_keeps_only_keep_fields():
    raw = [{"id": "CS2_231", "name": "火冲", "cost": 2, "type": "HERO_POWER",
            "dbfId": 673, "text": "造成\n2 点伤害", "cardClass": "MAGE",
            "extra": "上游新字段, 不入库", "mechanics": None}]
    slim = slim_cards(raw)
    assert set(slim[0]) <= set(cardupdate.KEEP)
    assert "extra" not in slim[0]
    assert "mechanics" not in slim[0]          # 值为 None 的字段剔除
    assert slim[0]["id"] == "CS2_231"


# ================= 比较 + 原子落盘 =================

def _serialize(cards) -> bytes:
    return json.dumps(slim_cards(cards), ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def test_check_and_update_same_no_write(tmp_path, monkeypatch):
    """内容相同: 不写盘(字节不变、无 .tmp 残留), changed=False。"""
    data = [{"id": "CS2_231", "name": "火冲"}, {"id": "HERO_01", "name": "吉安娜"}]
    p = tmp_path / "cards.zh.json"
    old = _serialize(data)
    p.write_bytes(old)
    monkeypatch.setattr(cardupdate, "download_cards", lambda *a, **k: data)

    res = check_and_update(p)
    assert res == {"changed": False, "old_count": 2, "new_count": 2}
    assert p.read_bytes() == old
    assert not list(tmp_path.glob("*.tmp"))


def test_check_and_update_different_replaces_atomically(tmp_path, monkeypatch):
    """内容不同: 原子替换(盘上是新内容, 无 .tmp 残留), 计数如实。"""
    old_data = [{"id": "A", "name": "旧卡"}]
    new_data = [{"id": "A", "name": "旧卡"}, {"id": "B", "name": "新卡"}]
    p = tmp_path / "cards.zh.json"
    p.write_bytes(_serialize(old_data))
    monkeypatch.setattr(cardupdate, "download_cards", lambda *a, **k: new_data)

    res = check_and_update(p)
    assert res == {"changed": True, "old_count": 1, "new_count": 2}
    assert json.loads(p.read_bytes().decode("utf-8")) == slim_cards(new_data)
    assert not list(tmp_path.glob("*.tmp"))


def test_check_and_update_bad_payload_no_write(tmp_path, monkeypatch):
    """坏数据(非 JSON 数组)不落盘: 异常上抛, 盘上文件分毫不动, 无 .tmp。"""
    p = tmp_path / "cards.zh.json"
    old = _serialize([{"id": "A", "name": "旧卡"}])
    p.write_bytes(old)
    monkeypatch.setattr(cardupdate, "download_cards", lambda *a, **k: {"oops": 1})

    with pytest.raises(ValueError):
        check_and_update(p)
    assert p.read_bytes() == old
    assert not list(tmp_path.glob("*.tmp"))


def test_check_and_update_download_failure_no_write(tmp_path, monkeypatch):
    """下载失败(异常)不落盘: 异常上抛, 现有文件原样保留。"""
    p = tmp_path / "cards.zh.json"
    old = _serialize([{"id": "A", "name": "旧卡"}])
    p.write_bytes(old)

    def boom(*a, **k):
        raise RuntimeError("网络中断")

    monkeypatch.setattr(cardupdate, "download_cards", boom)
    with pytest.raises(RuntimeError):
        check_and_update(p)
    assert p.read_bytes() == old
    assert not list(tmp_path.glob("*.tmp"))


def test_check_and_update_missing_file_creates(tmp_path, monkeypatch):
    data = [{"id": "A", "name": "甲"}, {"id": "B", "name": "乙"}]
    monkeypatch.setattr(cardupdate, "download_cards", lambda *a, **k: data)
    res = check_and_update(tmp_path / "sub" / "cards.zh.json")   # 父目录也不存在
    assert res == {"changed": True, "old_count": 0, "new_count": 2}
    assert (tmp_path / "sub" / "cards.zh.json").exists()


def test_check_and_update_corrupt_existing_self_heals(tmp_path, monkeypatch):
    """现有文件损坏(半包/手改坏): old_count 宽容记 0, 字节比较触发覆盖自愈。"""
    p = tmp_path / "cards.zh.json"
    p.write_bytes(b'{"truncated": tru')        # 坏 JSON
    monkeypatch.setattr(cardupdate, "download_cards",
                        lambda *a, **k: [{"id": "A", "name": "甲"}])
    res = check_and_update(p)
    assert res == {"changed": True, "old_count": 0, "new_count": 1}
    assert json.loads(p.read_bytes().decode("utf-8")) == [{"id": "A", "name": "甲"}]


# ================= 下载重试 =================

class _Resp:
    """最小 urlopen 替身: 首块给 payload, 第二块给 b""(EOF)。"""

    def __init__(self, payload: bytes):
        self._payload, self._read = payload, False

    def read(self, n=-1):
        if self._read:
            return b""
        self._read = True
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_download_cards_retries_then_succeeds(monkeypatch):
    """前两次尝试网络错误, 第三次成功 → 返回解析结果, 恰好 3 次尝试。"""
    calls = {"n": 0}

    def fake_urlopen(req, timeout=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise OSError("connection reset")
        return _Resp(b'[{"id": "A"}]')

    monkeypatch.setattr(cardupdate.urllib.request, "urlopen", fake_urlopen)
    assert download_cards() == [{"id": "A"}]
    assert calls["n"] == 3          # 1 + RETRIES


def test_download_cards_bad_json_raises_after_retries(monkeypatch):
    """下载内容坏 JSON(如 CDN 错误页): 重试耗尽后抛 RuntimeError, 不返回半数据。"""
    calls = {"n": 0}

    def fake_urlopen(req, timeout=None):
        calls["n"] += 1
        return _Resp(b"<html>Service Unavailable</html>")

    monkeypatch.setattr(cardupdate.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(RuntimeError, match="3 次尝试"):
        download_cards()
    assert calls["n"] == 3


# ================= 后台线程: 异常隔离 + 推送/自愈决策 =================

def test_spawn_thread_exception_isolated(tmp_path, monkeypatch, caplog):
    """worker 内异常只打一行日志, 线程正常结束, 绝不向上炸到启动方。"""
    caplog.set_level(logging.WARNING)
    cfg = Config(data_dir=str(tmp_path), card_db_autoupdate=True,
                 card_db_autopush=False)

    def boom(*a, **k):
        raise RuntimeError("网络爆炸")

    monkeypatch.setattr(cardupdate, "check_and_update", boom)
    t = spawn_background_update(cfg)
    assert t is not None and t.daemon and t.name == "hsbot-cardupdate"
    t.join(timeout=15)
    assert not t.is_alive()
    assert any("网络爆炸" in r.getMessage() for r in caplog.records)


def test_spawn_disabled_returns_none(tmp_path):
    cfg = Config(data_dir=str(tmp_path), card_db_autoupdate=False,
                 card_db_autopush=False)
    assert spawn_background_update(cfg) is None


def _cfg(tmp_path, **kw) -> Config:
    return Config(data_dir=str(tmp_path), card_db_autoupdate=True,
                  card_db_autopush=True, **kw)


def test_worker_pushes_on_change_with_contract_message(tmp_path, monkeypatch):
    """实际更新 → 单文件 commit+push, 消息契约 "data: 卡表自动更新 N→M"。"""
    calls = []
    monkeypatch.setattr(cardupdate, "git_dirty", lambda p: False)
    monkeypatch.setattr(cardupdate, "check_and_update", lambda p, **k:
                        {"changed": True, "old_count": 36390, "new_count": 36405})
    monkeypatch.setattr(cardupdate, "git_commit_push",
                        lambda p, msg: calls.append((Path(p), msg)) or True)
    res = autoupdate_worker(tmp_path / "cards.zh.json")
    assert res["changed"] is True
    assert len(calls) == 1
    assert calls[0][0] == tmp_path / "cards.zh.json"
    assert calls[0][1] == "data: 卡表自动更新 36390→36405"


def test_worker_no_push_when_unchanged_or_disabled(tmp_path, monkeypatch):
    """无更新或 autopush=False → 绝不碰 git。"""
    calls = []
    monkeypatch.setattr(cardupdate, "git_dirty", lambda p: False)
    monkeypatch.setattr(cardupdate, "git_commit_push",
                        lambda p, msg: calls.append(msg) or True)

    monkeypatch.setattr(cardupdate, "check_and_update", lambda p, **k:
                        {"changed": False, "old_count": 5, "new_count": 5})
    autoupdate_worker(tmp_path / "cards.zh.json", autopush=True)
    assert calls == []

    monkeypatch.setattr(cardupdate, "check_and_update", lambda p, **k:
                        {"changed": True, "old_count": 5, "new_count": 6})
    autoupdate_worker(tmp_path / "cards.zh.json", autopush=False)
    assert calls == []


def test_worker_self_heal_leftover_dirty_file(tmp_path, monkeypatch):
    """启动时卡表已有未提交改动(上次 push 失败遗留) → 先补一次 commit+push。"""
    calls = []
    monkeypatch.setattr(cardupdate, "git_dirty", lambda p: True)
    monkeypatch.setattr(cardupdate, "check_and_update", lambda p, **k:
                        {"changed": False, "old_count": 9, "new_count": 9})
    monkeypatch.setattr(cardupdate, "git_commit_push",
                        lambda p, msg: calls.append(msg) or True)
    autoupdate_worker(tmp_path / "cards.zh.json")
    assert len(calls) == 1 and "补推" in calls[0]


def test_worker_do_update_false_only_self_heals(tmp_path, monkeypatch):
    """card_db_autoupdate=False: 不下载, 仅自愈; check_and_update 不被调用。"""
    calls = []

    def forbidden(*a, **k):
        raise AssertionError("do_update=False 不应下载")

    monkeypatch.setattr(cardupdate, "check_and_update", forbidden)
    monkeypatch.setattr(cardupdate, "git_dirty", lambda p: True)
    monkeypatch.setattr(cardupdate, "git_commit_push",
                        lambda p, msg: calls.append(msg) or True)
    assert autoupdate_worker(tmp_path / "cards.zh.json",
                             do_update=False) is None
    assert len(calls) == 1


# ================= git 单文件领地(临时仓库集成) =================

def _git(args, cwd):
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0, f"git {args}: {r.stderr}"
    return r


@pytest.fixture
def scratch_repo(tmp_path):
    """origin(bare) + 工作克隆, 预置 sub/cards.zh.json 与 other.txt 两文件。"""
    origin = tmp_path / "origin.git"
    _git(["init", "--bare", "-b", "main", str(origin)], tmp_path)  # cwd 必须已存在
    work = tmp_path / "work"
    _git(["clone", str(origin), str(work)], tmp_path)
    _git(["config", "user.email", "t@t"], work)
    _git(["config", "user.name", "t"], work)
    (work / "sub").mkdir()
    (work / "sub" / "cards.zh.json").write_text("{}", encoding="utf-8")
    (work / "other.txt").write_text("v0", encoding="utf-8")
    _git(["add", "."], work)
    _git(["commit", "-m", "init"], work)
    _git(["push", "origin", "HEAD"], work)
    return work


def test_git_dirty_detects_modification(scratch_repo):
    p = scratch_repo / "sub" / "cards.zh.json"
    assert git_dirty(p) is False
    p.write_text('{"n": 1}', encoding="utf-8")
    assert git_dirty(p) is True


def test_git_dirty_false_outside_repo(tmp_path):
    assert git_dirty(tmp_path / "cards.zh.json") is False


def test_git_commit_push_only_commits_target_file(scratch_repo):
    """领地纪律: 即使其他文件已修改且已暂存, commit 只含目标单文件;
    其他文件保持未提交/暂存状态不动; push 落到 origin。"""
    work = scratch_repo
    target = work / "sub" / "cards.zh.json"
    target.write_text('{"n": 1}', encoding="utf-8")
    (work / "other.txt").write_text("v1", encoding="utf-8")
    _git(["add", "other.txt"], work)          # 恶意前提: 他人内容已在暂存区

    assert git_commit_push(target, "data: 卡表自动更新 1→2") is True

    names = _git(["show", "--name-only", "--format=", "HEAD"], work).stdout.split()
    assert names == ["sub/cards.zh.json"]     # HEAD 提交只有目标文件
    st = _git(["status", "--porcelain"], work).stdout
    assert "other.txt" in st                  # 他人改动原样保留(未提交)


def test_git_commit_push_lands_on_origin(scratch_repo):
    target = scratch_repo / "sub" / "cards.zh.json"
    target.write_text('{"n": 1}', encoding="utf-8")
    assert git_commit_push(target, "data: 卡表自动更新 1→2") is True
    bare = scratch_repo.parent / "origin.git"
    assert (_git(["rev-parse", "HEAD"], scratch_repo).stdout
            == _git(["rev-parse", "HEAD"], bare).stdout)


# ================= gitignore 放行(本仓库, 只读检查) =================

def _ignored(rel: str) -> bool:
    r = subprocess.run(["git", "check-ignore", rel], cwd=str(REPO),
                       capture_output=True, text=True)
    return r.returncode == 0


def test_gitignore_allows_cards_db_only():
    """卡表单文件放行(不再被 data/cache 排除), 其余缓存仍排除。"""
    assert _ignored("data/cache/effects.json") is True
    assert _ignored("data/cache/cards.zh.json") is False


# ================= 配置 =================

def test_config_card_db_flags_default_true_and_type_bool():
    cfg = Config()                                  # 默认值(内置, 无 config.yaml)
    assert cfg.card_db_autoupdate is True
    assert cfg.card_db_autopush is True
    off = Config(card_db_autoupdate=False, card_db_autopush=False)
    assert off.card_db_autoupdate is False and off.card_db_autopush is False
