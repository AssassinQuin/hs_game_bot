"""监听层 —— tail / packet 游标 / FSM / 快照触发(spec 2026-09-07 §2-§3)。

对局状态全部在 GameStore(每局一个, 库驱动); 本层只做采集与输出:
括号行扫描喂 store.hint_*, 平铺游标逐包喂 store.apply, store 衍生事件
经订阅路由到渲染/落盘。PLAY 块延迟由 store 内部处理(apply 的 depth 语义)。
"""
from __future__ import annotations

import atexit
import copy
import logging
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .adapter import (game_meta, is_play_block, new_parser,
                      reset_player_manager, resolve_friendly, walk_packets)
from . import deckmatch
from .analysis import EffectAnalyzer, assemble_snapshot, lethal_plan
from .effects import EffectCache
from .carddb import CardDB
from .config import Config
from .consts import game_hash
from .knowledge import DeckKnowledge, parse_decks_log
from .mulligan_ai import MulliganAdvisor, models_root_for
from .play_ai import PlayAdvisor
from .play_ai import models_root_for as play_models_root_for
from .overlay import (KIND_ADVICE, KIND_CHAIN, KIND_GAME_END, KIND_MATCHUP,
                      KIND_NOTICE, KIND_SNAPSHOT, KIND_STAT, Msg, TAG_MY,
                      TAG_OPP, TAG_UNKNOWN)
from .persist import SessionStore, atomic_write_text
from .render import chain_line, game_end_line, snapshot_block, snapshot_line, \
    stat_fields, stat_text
from .store import GameStore, is_hero

log = logging.getLogger("hsbot.watcher")

from .pipeline import (StreamContext, build_line_pipeline,
                       _CREATE_GAME_MARK, _tail_state)  # noqa: F401  重导出供测试

# store 事件种类 → 输出 Msg 种类(缺省 chain); advice 走独立分色高亮,
# matchup_advice 走侧栏区2/3 消费契约(overlay poll 按 KIND_MATCHUP 分流)
_MSG_KIND_BY_EVENT = {"mulligan_offer": KIND_ADVICE, "play_offer": KIND_ADVICE,
                      "matchup_advice": KIND_MATCHUP}


def _msg_kind_for(evt: dict) -> str:
    """事件 → 输出种类: 金色 advice 专用分色只给我方的事件(对手的留牌/出牌
    建议信息行走普通链路色 —— advice 语义专属"我方建议", 审计 2026-09-14
    低#7); matchup_advice 恒挂对手证据却非"我方建议"语义, 也不走金色,
    是侧栏消费契约(第1轮审计修复: 此前 actor 门把它压回 chain, 与 overlay
    的 KIND_MATCHUP 分支接缝断裂, 生产链路下区2/3 永不更新)。"""
    kind = evt.get("kind")
    msg_kind = _MSG_KIND_BY_EVENT.get(kind, KIND_CHAIN)
    if msg_kind == KIND_ADVICE and evt.get("actor") != evt.get("friendly"):
        return KIND_CHAIN
    return msg_kind


@dataclass
class GameScope:
    """一局的作用域状态。新局 = 整体替换本对象(重置语义),
    杜绝"逐字段覆写"式重置 —— 漏一个字段就是跨局残留。"""
    no: int
    game_id: str = ""                    # 对局身份 hash(标题/链路/快照/jsonl 合并主键)
    cursor: int = 0                      # 包游标(packet 树平铺位置)
    gs: GameStore | None = None          # 本局状态仓(每局一个, 局终归档丢弃)
    knowledge: DeckKnowledge | None = None
    generic: bool = False                # 通用模式(非所选卡组)
    chain: list = field(default_factory=list)           # 本回合链路行缓冲
    summary: list = field(default_factory=list)         # 本回合打出的卡名
    title_done: bool = False             # 回合标题防重发
    pending_game_end: bool = False       # 终局快照延迟到批尾
    rich_events: list = field(default_factory=list)  # 富化后事件(随快照持久化)
    last_stat: str | None = None         # 信息区上一次内容(变化才发)
    last_matchup: tuple | None = None    # 军师对战提示已发签名(变化才发, T-2)
    last_raw_path: Path | None = None    # 已导出的当局切片路径(收尾覆写用)


class SessionScanner:
    """会话发现: 目录名字典序=时间序(NTFS mtime 不可靠)。"""

    def __init__(self, logs_dir: Path) -> None:
        self.logs_dir = Path(logs_dir)

    def latest(self) -> Path | None:
        if not self.logs_dir.exists():
            return None
        dirs = sorted(self.logs_dir.glob("Hearthstone_*"), key=lambda d: d.name,
                      reverse=True)
        return dirs[0] if dirs else None


class SnapshotService:
    """快照构建与分发(渲染走 render, 持久化走 SessionStore)——watcher 只做决策。"""

    def __init__(self, cfg, carddb, emit) -> None:
        self.cfg = cfg
        self.carddb = carddb
        self._emit = emit

    def build_and_emit(self, *, st, led, knowledge, deck_name, generic, game_id,
                       summary, rich_events, persist, reason) -> None:
        block = snapshot_block(
            st, led, knowledge=knowledge, deck_name=deck_name, generic=generic,
            game_id=game_id, chain_summary=summary,
            carddb=self.carddb, reason=reason)
        if reason == "game_end":
            end = game_end_line(st)
            nl = chr(10)
            self._emit(Msg(KIND_GAME_END,
                           ui=snapshot_line(st, game_id, reason) + nl + end,
                           full=block + nl + end))
        else:
            self._emit(Msg(KIND_SNAPSHOT, ui=snapshot_line(st, game_id, reason),
                           full=block))
        if persist is None:
            return
        payload = st.to_dict(reason)
        payload["game_id"] = game_id       # 快照与链路行/训练 jsonl 的对齐主键
        if led is not None:
            payload["ledger"] = {
                "in_hand": dict(led.in_hand), "used": dict(led.used),
                "lost": dict(led.lost),
                "remaining": dict(led.remaining), "deck_actual": led.deck_actual,
                "known_top": led.known_top, "known_bottom": led.known_bottom,
            }
        payload["chain_summary"] = summary
        payload["recent_events"] = rich_events[-100:]
        if st.unhandled:
            payload["unhandled"] = list(st.unhandled)[-50:]   # deque 不可切片
        persist.write_snapshot(payload)


class TrainingExporter:
    """训练样本(语料 jsonl + 当局原始切片)的导出与收尾。

    live 导出与 import-all 共用 _imported.json 索引(审计 中#8):
    重复 attach 同一会话时已导过的 (session|局号) 自动跳过。"""

    def __init__(self, cfg, carddb) -> None:
        self.cfg = cfg
        self.carddb = carddb
        self._corpus = None

    def export(self, *, tree, store, session, idx, decks_path):
        """返回 (样本路径|None(已导过/失败), corpus)。"""
        corpus = self._ensure_corpus()
        path = corpus.export_if_new(tree, session=session, idx=idx,
                                    decks_path=decks_path, store=store)
        return path, corpus

    def finalize_slice(self, *, last_raw_path, game_lines) -> None:
        if self._corpus is None or not last_raw_path or not game_lines:
            return
        try:
            self._corpus.export_raw_log(last_raw_path, game_lines)
        except OSError:
            pass

    def _ensure_corpus(self):
        if self._corpus is None:
            from .corpus import CorpusExporter
            self._corpus = CorpusExporter(self.cfg, self.carddb)
        return self._corpus


class AuditExporter:
    """预测-实测对账落盘(spec §5): PLAY 块开始时捕获基态快照(装配自 store,
    此时块内包尚未应用 = 预测基态), play 事件落地时 play() 重放该牌 →
    recon.reconcile diff → data/logs/sim_divergence.jsonl 追加。
    零干扰: 任何异常只 WARNING, 绝不阻断 live 主链; 一致时零输出。"""

    def __init__(self, cfg) -> None:
        self.path = Path(cfg.data_dir) / "logs" / "sim_divergence.jsonl"
        self._bases: dict = {}

    def reset(self) -> None:
        """新局: 未配对的基态整体作废(与 GameScope 重置语义同步)。"""
        self._bases.clear()

    def capture_base(self, store, knowledge, analyzer, eid,
                     target=None) -> None:
        try:
            asm = assemble_snapshot(store, knowledge, analyzer)
            if asm is not None:
                # face 对账门控(2026-09-17 审计): 仅结算目标=敌方英雄时
                # face 差才构成分歧(打随从/解场不是) —— 块开始时目标已可知
                face_ok = False
                opp = store.opponent_key()
                if target is not None and opp is not None:
                    e = store.get(target) if isinstance(target, int) else None
                    face_ok = (e is not None and is_hero(e)
                               and store.ctrl_key(e) == opp)
                self._bases[eid] = (asm[0], asm[1], face_ok)
        except Exception:  # noqa: BLE001
            log.warning("对账基态捕获失败(eid=%s)", eid, exc_info=True)

    def on_play(self, evt: dict, store, knowledge, analyzer) -> None:
        base = self._bases.pop(evt.get("eid"), None)
        if base is None or evt.get("is_power"):
            return                          # 无基态/英雄技能: 不对账
        if evt.get("actor") != store.friendly_key:
            return                          # 只对我方的牌对账(对手打牌不重放)
        if evt.get("suboption") is not None:
            return                          # 抉择牌按所选子卡结算, 父卡 IR
                                            # 预测必偏 —— 整牌不对账(宁漏勿错)
        try:
            after = assemble_snapshot(store, knowledge, analyzer)
            if after is None:
                return
            from .recon import reconcile
            rec = reconcile(base[0], base[1], evt, after[0],
                            analyzer.carddb, face_comparable=base[2])
            if rec is not None:
                import json as _json
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fp:
                    fp.write(_json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001
            log.warning("对账落盘失败(card=%s)", evt.get("card_id"),
                        exc_info=True)


class AutoModelTrainer:
    """局终后台自动增量训练(留牌三级评分器 + trainer 价值模型)。

    与训练系统解耦: 子进程调用训练入口(python -m trainer mulligan / python -m
    trainer); 忙则合并为一次待办, 不堆积线程。产物按版本落盘,
    MulliganAdvisor 按 mtime 自动切换 —— 下一局即用新模型。
    审计 2026-09-14 一#7 修复: 开关用真配置键 auto_train_models(旧键名不在
    schema, 恒真=关不掉的死开关); 子命令失败显性上报(不得以"完成/无变化"
    掩盖); --data-dir/--config 传绝对路径(防 bot 与 trainer 各对一套目录);
    atexit 终止在跑子进程(防孤儿训练最长再跑 900s)。"""

    def __init__(self, cfg, emit=None) -> None:
        self.cfg = cfg
        self._emit = emit
        self._busy = False
        self._pending = False
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        atexit.register(self._cleanup)

    def _cleanup(self) -> None:
        """进程退出: 终止在跑的训练子进程(daemon 线程的子进程不会被自动回收)。"""
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()

    def commands(self) -> list:
        cfg_arg = ["--config", str(Path(self.cfg.source).resolve())] \
            if Path(str(self.cfg.source)).exists() else []
        # 绝对路径: bot 从任意目录启动, trainer 的语料/模型目录都与 bot 一致
        data = ["--data-dir", str(Path(self.cfg.data_dir).resolve()),
                "--deck", self.cfg.deck_name]
        mull = ["-m", "trainer", *cfg_arg, *data]
        return [
            [sys.executable, *mull, "mulligan", "train"],
            [sys.executable, *mull, "material"],
            [sys.executable, *mull, "train"],
        ]

    def request(self) -> None:
        if not self.cfg.auto_train_models:
            return
        with self._lock:
            if self._busy:
                self._pending = True
                return
            self._busy = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            versions = []
            failures = []                # (子命令, stderr 尾): 失败必须显性可见
            for argv in self.commands():
                try:
                    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
                    # encoding 必须钉 utf-8 与子进程的 PYTHONIOENCODING 对齐:
                    # text=True 缺省用 locale(GBK), 解码中文输出即崩
                    # (_readerthread UnicodeDecodeError, 成功训练被吞成"无变化")
                    proc = subprocess.Popen(
                        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, encoding="utf-8", errors="replace",
                        cwd=str(Path(__file__).resolve().parents[1]),
                        env=env)
                    self._proc = proc
                    try:
                        out, err = proc.communicate(timeout=900)
                    finally:
                        self._proc = None
                    if proc.returncode != 0:
                        log.warning("自动增量训练失败(%s): %s",
                                    argv[-1], (err or "")[-300:])
                        failures.append((argv[-1], (err or "")[-120:]))
                        continue
                    m = re.search(r"模型已保存: \S*?(v\d+)", out or "")
                    if m:
                        versions.append(m.group(1))
                except Exception as exc:  # noqa: BLE001
                    log.warning("自动增量训练异常(%s): %s", argv[-1], exc)
                    failures.append((argv[-1], f"{type(exc).__name__}: {exc}"))
            if self._emit is not None:
                if failures:
                    detail = "; ".join(f"{c}({t})" for c, t in failures)
                    self._emit(f"! 后台增量训练失败({len(failures)}/3): {detail}")
                else:
                    self._emit("后台增量训练完成: 留牌模型 "
                               + ("→".join(versions) if versions else "无变化"))
            with self._lock:
                if self._pending:
                    self._pending = False
                    continue
                self._busy = False
                return


class Watcher:
    def __init__(self, cfg: Config, carddb: CardDB, out=None, hub=None) -> None:
        self.cfg = cfg
        self.carddb = carddb
        # 卡牌/效果解析层(渲染前富化); IR 缓存持久化到缓存目录
        # 留牌建议器(mulligan_advice 开关): 读 LATEST 模型, 富化 mulligan_offer 事件
        self.mulligan_ai = MulliganAdvisor(
            models_root_for(cfg.data_dir, cfg.deck_name), cfg.deck_name, carddb,
            prior_path=Path(cfg.data_dir) / "mulligan_prior.yaml",
            live=True, v3=bool(getattr(cfg, "mulligan_v3", False))) \
            if getattr(cfg, "mulligan_advice", True) else None
        # 出牌建议器(play_ai 开关, T2): 读 LATEST 价值模型, 富化 play_offer
        # 事件; 语料未达门槛/无模型时 advise=None, 整环静默(只出 T1 斩杀线)
        self.play_ai = PlayAdvisor(
            play_models_root_for(cfg.data_dir, cfg.deck_name), carddb) \
            if getattr(cfg, "play_ai", True) else None
        self.analyzer = EffectAnalyzer(
            carddb, cache=EffectCache(Path(cfg.cache_dir) / "effects.json"),
            mulligan=self.mulligan_ai, play=self.play_ai)
        self.out = out if out is not None else (lambda m: print(m.ui))
        self.hub = hub

        self.parser = new_parser()
        self.lines = 0
        self.game_count = 0          # 已见过的局数 = len(parser.games)
        self.mute = False            # 实时追平历史时静音
        self.state = "IDLE"          # IDLE / IN_GAME / GAME_END

        self.game_no = 0
        self.match: GameScope | None = None      # 当前局作用域(新局整体替换)
        self.store: SessionStore | None = None   # 持久化(勿与 GameStore 混淆)
        self.session_name = ""
        self._live = False                   # 实时来源(回放不自动导训练样本)
        self.scanner = SessionScanner(cfg.logs_dir)            # 会话发现
        self.snapshot_service = SnapshotService(cfg, carddb, self._emit)
        self.exporter = TrainingExporter(cfg, carddb)          # 训练导出
        self.audit = AuditExporter(cfg)               # 预测-实测对账(spec §5)
        # 局终后台自动增量训练(留牌评分器 + trainer 价值模型), 子进程解耦
        self.model_trainer = AutoModelTrainer(cfg, self._emit)
        # ---- 日志流状态唯一维护点(责任链的共享上下文) ----
        self.stream = StreamContext()
        # 已终结局的 player manager 冻结快照, 键 = parser 局下标(0 基)。
        # hslog 的 manager 是 parser 级共享对象, 边界处必须重置(换边局名字→pid
        # 映射会撞 InconsistentPlayerIdError); 而上一局的 store 若尚未应用包
        # (同批多局, attach 追平常见), 建库时用的须是"该局自己的"manager 状态
        self._mgr_frozen: dict[int, object] = {}
        self.pipeline = build_line_pipeline(
            parser_getter=lambda: self.parser,
            on_create_boundary=self._on_create_boundary,
            friendly_getter=self._friendly_pid,
            on_draw=self._hint_draw_pid)
        self.decks_path: Path | None = None

    # ---- 责任链回调 ----
    def _on_create_boundary(self) -> None:
        """CREATE_GAME 边界(喂行时): 冻结上一局切片与 manager, 再重置 manager。

        manager 重置必须发生在下一局 Player 行解析之前(hslog 约束); 上一局的
        终局导出/收尾在批尾(_detect_game)才执行, 届时消费冻结的这两份状态。
        """
        j = len(self.parser.games)          # 已完整解析的局数; 即将开始第 j 局
        if j > 0:
            self.stream.frozen_game_lines[j - 1] = self.stream.game_lines or []
            self._mgr_frozen[j - 1] = copy.deepcopy(self.parser.player_manager)
        reset_player_manager(self.parser)

    def _friendly_pid(self):
        if self.match and self.match.gs is not None:
            return self.match.gs.friendly_key
        return None

    def _hint_draw_pid(self, eid: int, cid: str, pid: int) -> None:
        # 行级抽牌 hint 批尾统一派发: 喂行阶段 PLAY 块的包尚未被应用,
        # store 的"play 先发"扣留接不住 hint —— 先攒住, 包处理完再发(顺序归位)
        self.stream.pend_draws.append((eid, cid, pid))

    def _drain_pend_draws(self) -> None:
        if not (self.match and self.match.gs is not None
                and self.stream.pend_draws):
            return
        draws, self.stream.pend_draws = self.stream.pend_draws, []
        for eid, cid, pid in draws:
            self.match.gs.hint_draw(eid, cid, pid)

    # ---- 局作用域只读别名(兼容旧调用点/测试) ----
    @property
    def gs(self) -> GameStore | None:
        return self.match.gs if self.match else None

    @property
    def knowledge(self) -> DeckKnowledge | None:
        return self.match.knowledge if self.match else None

    # ================= 源 =================
    REPLAY_CHUNK = 40  # 回放批次: 状态新鲜度 vs 速度折衷(实时模式批次天然极小)

    def run_replay(self, path: str | Path) -> None:
        path = Path(path)
        self.parser = new_parser()
        self.stream.tail_open = True
        self.match = None
        self.decks_path = path.parent / "Decks.log"
        # 会话名按切片/原日志还原成真实会话目录名(不加 replay_ 前缀):
        # 同一局回放与 live 算出的对局 hash 才一致, 输出行才能和训练样本对上
        name = path.stem
        if name.endswith(".power"):     # .power.log 切片: stem 只剥了一层后缀
            name = name[:-len(".power")]
        m = re.fullmatch(r"(.+)_g\d+", name)
        self.session_name = m.group(1) if m else path.parent.name
        self.store = SessionStore(self.cfg.sessions_dir)
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        # 按 GameState CREATE_GAME 切段, 段内小批量交错"喂入/处理",
        # 保证快照与链路事件反映的是该时刻的状态(而非整局终局)
        marks = [i for i, l in enumerate(lines) if _CREATE_GAME_MARK in l]
        segs = marks + [len(lines)]
        for s, e in zip(segs, segs[1:]):
            for i in range(s, e, self.REPLAY_CHUNK):
                self._feed_many(lines[i:min(i + self.REPLAY_CHUNK, e)])  # 块尾夹到段边界, 防重复喂入
                self._after_batch()
            if self.parser.games:
                self._process_tree(self.parser.games[-1], flush=True)
        if self.state == "IN_GAME":
            self._snapshot("flush")

    def run_live(self) -> None:
        """实时模式: 会话目录按名字排序取最新(字典序=时间序, 与 mtime 无关)。

        支持两种启动顺序:
          * 游戏先开: 直接追平当前会话;
          * bot 先开: 挂在空/不存在的 Power.log 上等待, 游戏启动后自动接管。
        """
        self.store = SessionStore(self.cfg.sessions_dir)
        session: Path | None = None
        log_path: Path | None = None
        offset = 0
        waiting_msg_shown = False
        last_session_check = 0.0
        self._live = True

        while True:
            time.sleep(self.cfg.poll_interval)
            try:
                now = time.monotonic()

                # --- 会话发现与切换 ---
                if now - last_session_check >= self.cfg.session_check_interval:
                    last_session_check = now
                    latest = self._find_latest_session()
                    if latest is not None and latest != session:
                        first = session is None
                        session = latest
                        self.session_name = session.name
                        log_path = session / "Power.log"
                        self.decks_path = session / "Decks.log"
                        offset = self._attach(log_path)
                        if first:
                            self._emit(f"监控会话: {session.name} │ {self.cfg.summary()}")
                        else:
                            self._emit(f"!! 切换到新会话: {session.name}")
                        if not log_path.exists() and not waiting_msg_shown:
                            waiting_msg_shown = True
                            self._emit("   该会话还没有 Power.log, 等待对局开始...")

                # --- 增量读取 ---
                if log_path is None:
                    continue
                try:
                    size = log_path.stat().st_size
                except OSError:
                    continue           # Power.log 尚未创建(游戏还没开第一局)
                if size < offset:      # 日志被客户端轮转/截断
                    offset = self._attach(log_path)
                    continue
                if size == offset:
                    continue
                with open(log_path, "rb") as fp:
                    fp.seek(offset)
                    raw = fp.read()
                offset += len(raw)
                text = self.stream.partial + raw.decode("utf-8", errors="replace")
                if text and not text.endswith("\n"):
                    cut = text.rfind("\n") + 1
                    self.stream.partial = text[cut:]
                    text = text[:cut]
                else:
                    self.stream.partial = ""
                if text:
                    self._feed_many(text.splitlines())
                    self._after_batch()
            except Exception:  # noqa: BLE001  单次轮询失败绝不杀死监控线程(2026-09-13 实测:
                # 追平期终局快照异常曾令线程死亡, 悬浮窗静默假死)
                log.exception("轮询异常(已忽略, 继续监控)")


    def _find_latest_session(self) -> Path | None:
        """最新会话目录。目录名 Hearthstone_YYYY_MM_DD_HH_MM_SS, 字典序即时间序,
        不依赖文件系统 mtime(目录 mtime 不随 Power.log 追加更新, 不可靠)。"""
        return self.scanner.latest()

    def _attach(self, log_path: Path) -> int:
        """从头解析当前文件追平历史, 追平前静音(不把历史当实时)。
        文件尚不存在时直接返回 0(等待创建)。追平失败不抛出——跳过余下历史,
        从文件尾继续实时(线程死亡=悬浮窗静默假死, 比缺一段历史糟得多)。"""
        self.parser = new_parser()
        self.game_count = 0
        self.match = None             # 会话切换: 局作用域整体作废(历史不导训练)
        self._mgr_frozen = {}         # 边界冻结状态一并作废
        self.stream.game_lines = None  # 旧切片作废
        self.stream.frozen_game_lines = {}
        self.stream.pend_cid = {}      # 跨会话线索/真名/抽牌hint一并作废
        self.stream.pend_ctrl = {}
        self.stream.pend_names = []
        self.stream.pend_draws = []
        self.state = "IDLE"
        self.stream.partial = ""
        self.stream.tail_open = True
        self.mute = True
        offset = 0
        if log_path.exists():
            text = log_path.read_text(encoding="utf-8", errors="replace")
            lines = text.splitlines()
            failed = False
            for i in range(0, len(lines), 5000):
                try:
                    self._feed_many(lines[i:i + 5000])
                    self._after_batch()
                except Exception:  # noqa: BLE001
                    log.exception("追平历史失败(第 %d 行附近), 跳过余下历史继续实时", i)
                    failed = True
                    break
            if not failed and self.state == "IN_GAME":
                try:
                    self._snapshot("flush")
                except Exception:  # noqa: BLE001
                    log.exception("追平快照失败(忽略)")
            offset = len(text.encode("utf-8"))
        self.mute = False
        return offset

    # ================= 消费 =================
    def _feed_many(self, lines) -> None:
        for line in lines:
            self.lines += 1
            if self.match and self.match.gs is not None:
                self.match.gs.note_progress(self.lines)
            self.pipeline.feed(line, self.stream)

    def _after_batch(self) -> None:
        self._detect_game()
        if self.match and self.match.gs is not None:               # 括号线索刷进状态仓(幂等)
            self.match.gs.apply_hints(self.stream.pend_cid,
                                      self.stream.pend_ctrl)
        if self.parser.games:
            self._process_tree(self.parser.games[-1])
        self._drain_pend_draws()               # 批内包已应用/settle: hint 抽牌此时发不越序
        self.analyzer.cache.save()             # IR 增量回写(dirty 才落盘)
        if self.match and self.match.gs is not None and self.match.gs.friendly_key is None:
            self.match.gs.note_friendly(resolve_friendly(self.parser, self.cfg.battletag))
        if self.match and self.match.gs is not None and self.stream.pend_names:
            # 真名绑定: 本方战网名 → friendly, 其余真名 → 对手
            # (开局对手常为 UNKNOWN HUMAN PLAYER, 真名在留牌确认等后续行才出现)
            me = self.cfg.battletag
            if self.match.gs.friendly_key is not None:
                opp = self.match.gs.opponent_key()
                for nm in self.stream.pend_names:
                    if nm == me:
                        self.match.gs.note_player_name(self.match.gs.friendly_key, nm)
                    elif opp is not None:
                        self.match.gs.note_player_name(opp, nm)
                self.stream.pend_names.clear()
        if (self.match and self.match.gs is not None and not self.match.title_done
                and self.match.gs.friendly_key is not None
                and self.match.gs.current == self.match.gs.friendly_key
                and self.state == "IN_GAME"):
            # 先手局: 留牌阶段friendly才解析出来, 而第1回合已在进行 —— 补发标题
            self.match.title_done = True
            self._emit(f"──── {self.match.game_id} · 我的第1回合开始 (T1) │ "
                       f"{self.match.gs.mana_text(self.match.gs.friendly_key)} ────")
        if self.match is not None and self.match.pending_game_end \
                and self.parser.games:
            # 终局已到: 先冲掉本批扣留的尾包(对手 LOST 同批稍后才应用), 再快照,
            # 保证终局行双方 PLAYSTATE 完整 —— 与旧全量导出路径等价
            self._process_tree(self.parser.games[-1], flush=True)
            self._fire_pending_game_end()
        self._emit_stat()
        self._maybe_matchup_advice()

    def _emit_stat(self) -> None:
        """上部信息区(敌血/斩杀/法强/回费/费用): 批尾重算, 变化才发 ——
        状态恒定时零流量; 追平期由 mute 静音。台账随之全量重建(幂等)。
        消息带机读字段(data): 悬浮窗分格面板用, 控制台/文件用文本。"""
        if not (self.match and self.match.gs is not None
                and self.state in ("IN_GAME", "GAME_END")):
            return
        if self.match.knowledge is not None:
            self.match.knowledge.rebuild(self.match.gs)
        # 斩杀线(T1, 接口契约 §4): 信息区批尾重算点。我方回合且开关开 → 算
        # plan 随机读字段下发; 对手回合/关闭恒 None(渲染按 lethal 决定第三行,
        # 其余情况文本零变化, "变化才发"门不受影响)
        plan = (lethal_plan(self.match.gs, self.match.knowledge, self.analyzer,
                            enabled=self.cfg.lethal_plan)
                if (self.match.gs.is_my_turn() and self.cfg.lethal_plan)
                else None)
        fields = stat_fields(self.match.gs, knowledge=self.match.knowledge,
                             carddb=self.carddb, analyzer=self.analyzer,
                             plan=plan)
        if fields is None:
            return
        text = stat_text(fields)
        if text == self.match.last_stat:
            return
        self.match.last_stat = text
        self._emit(Msg(KIND_STAT, ui=text, data=fields), KIND_STAT)

    # ================= 军师对战提示(T-2 责任链新环) =================
    def _maybe_matchup_advice(self) -> None:
        """批尾派发(对手回合批尾/对手出牌批尾): 喂行阶段 PLAY 块的包尚未被
        应用, 对手已见牌/牌库总数此时不完整 —— 同 _drain_pend_draws 的顺序
        归位理由, 统一挂批尾。识别与建议事实走 analysis.enrich →
        render @chain_renderer("matchup_advice")。
        变化才发: 签名=(各候选(流派,相似度)序列, 策略行, 膨胀标注) ——
        相似度=命中/已见总张数, 随已见证据变化(2026-11-29 契约 payload 无
        remaining_hint, 匹配度/seen 标注的更新靠它); 策略文本恒定且证据
        不变得零流量。静默(追平)期不发。"""
        if self.mute or not (self.match and self.match.gs is not None
                             and self.state == "IN_GAME"):
            return
        st = self.match.gs
        if st.is_my_turn() or st.opponent_key() is None:
            return                  # 只挂对手回合批尾; 我方回合批尾状态无新证据
        evt = {"kind": "matchup_advice", "actor": st.opponent_key(),
               "turn": st.turn,
               "my_archetype": self._my_archetype_name(),
               "archetype_dir": str(Path(self.cfg.data_dir)
                                    / deckmatch.ARCHETYPE_SUBDIR),
               "candidates_file": str(Path(self.cfg.data_dir)
                                      / deckmatch.CANDIDATES_FILENAME)}
        evt = self.analyzer.enrich(evt, st)     # 分析环: 识别/建议/膨胀标注
        data = evt.get("data")
        if not data:
            return
        sig = (tuple((c.get("archetype"), c.get("similarity"))
                     for c in data.get("candidates") or []),
               tuple(data.get("advice_lines") or []),
               bool(data.get("inflated_hint")))
        if sig == self.match.last_matchup:
            return
        self.match.last_matchup = sig
        self._route(evt)                        # 富化幂等, 走统一链路出渲染行

    def _my_archetype_name(self) -> str:
        """我方流派名(现状来源, 缺失返回 "" 不硬编): 知识层卡组名
        (=cfg.deck_name 同源)优先, 回退上次对局落盘的 decklist.json name
        (回放切片/会话中途挂载时 Decks.log 不可用, 但 json 已持久化过)。"""
        name = ""
        if self.match is not None and self.match.knowledge is not None:
            name = self.match.knowledge.deck_name or ""
        if not name:
            name = self.cfg.deck_name or ""
        if not name:
            try:
                import json as _json
                data = _json.loads((Path(self.cfg.data_dir) / "decks"
                                    / "decklist.json").read_text(encoding="utf-8"))
                name = data.get("name") or ""
            except (OSError, ValueError):
                name = ""
        return str(name).strip()

    def _detect_game(self) -> None:
        n = len(self.parser.games)
        while self.game_count < n:
            gi = self.game_count
            if gi > 0:      # 把上一局尾部事件冲完再切(终局快照/导出/切片补完整)
                self._process_tree(self.parser.games[gi - 1], flush=True)
                self._fire_pending_game_end()   # 上一局终局快照须在 _new_game 重置标志前发出
                self._finalize_game_log(gi - 1)
                self._mgr_frozen.pop(gi - 1, None)   # 正常流程: 该局的库早已建, 快照作废
            self.game_count += 1
            self._new_game()
            # 本局包即刻应用: 中间局(后续局已开)整局冲刷, 末局尊重尾包完整性
            self._process_tree(self.parser.games[gi], flush=(gi < n - 1))
            if gi < n - 1 and self.match.gs.friendly_key is None:
                # 中间局的友方绑定等不到批尾(作用域即将被下一局替换) ——
                # 用该局自己的树解析, 不受后续局名字/换边影响
                self.match.gs.note_friendly(
                    resolve_friendly(self.parser, self.cfg.battletag,
                                     tree=self.parser.games[gi]))

    def _new_game(self) -> None:
        """新局 = 替换整个局作用域(GameScope) —— 重置语义, 不逐字段覆盖。"""
        self.game_no += 1
        self.match = GameScope(no=self.game_no)
        self.audit.reset()
        gi = self.game_count - 1
        tree = self.parser.games[gi] if self.parser.games else None
        # 同批多局(attach 追平): 本局的 manager 已被后续边界重置过 → 用冻结快照;
        # 末局(无后续边界)用活的 parser manager
        mgr = (self._mgr_frozen.pop(gi) if gi in self._mgr_frozen
               else self.parser.player_manager)
        if tree is not None:
            # 对局身份 hash(会话名+开局时刻): 标题/链路/快照/训练 jsonl 四方对齐
            self.match.game_id = game_hash(self.session_name, str(tree.ts))
        self.stream.pend_cid = {}        # 新局边界: 跨局流缓冲清空
        self.stream.pend_ctrl = {}
        self.stream.pend_draws = []
        self.state = "IN_GAME"
        self.match.gs = GameStore(carddb=self.carddb, battletag=self.cfg.battletag,
                                  tree=tree,
                                  player_manager=mgr,
                                  draw_dedup=self.cfg.draw_dedup_seconds)
        self.match.gs.set_meta(game_meta(self.parser))   # 一次会话内不变, 新局注入一次
        self.match.gs.subscribe(self._route)
        if self.store is not None:
            self.store.new_game()
            if self.hub is not None:      # 悬浮窗内容同步落盘(本地记录)
                self.hub.set_file(self.store.path.with_suffix(".log"))
        self.match.knowledge = self._load_knowledge()
        note = "" if self.match.knowledge else " (Decks.log 中未找到卡组代码, 通用模式)"
        self._emit(f"── 新对局 {self.match.game_id} ── 所选卡组: {self.cfg.deck_name}{note}")

    def _load_knowledge(self) -> DeckKnowledge | None:
        code = self.cfg.deck_code
        if not code and self.decks_path is not None:
            code = parse_decks_log(self.decks_path).get(self.cfg.deck_name)
        if not code:
            code = self._saved_deck_code()
        if not code:
            return None
        k = DeckKnowledge.from_code(code, self.carddb, self.cfg.deck_name,
                                    analyzer=self.analyzer)
        try:
            import json as _json
            atomic_write_text(self.cfg.data_dir / "decks" / "decklist.json",
                              _json.dumps({"name": self.cfg.deck_name, "code": code,
                                           "cards": k.decklist},
                                          ensure_ascii=False, indent=1))
        except OSError:
            pass
        return k

    def _saved_deck_code(self) -> str | None:
        """上次对局落盘的卡组代码(data/decks/decklist.json)。
        Decks.log 不可用(回放切片/会话中途挂载)时的兜底 —— 库侧斩杀/回费/费用
        与组件台账照常计算, 不再降级为 ?; 卡组对不上时由 mismatch 判通用模式。"""
        try:
            import json as _json
            data = _json.loads((self.cfg.data_dir / "decks" / "decklist.json")
                               .read_text(encoding="utf-8"))
            code = data.get("code")
            return code if isinstance(code, str) and code else None
        except (OSError, ValueError):
            return None

    def _process_tree(self, tree, flush: bool = False) -> None:
        if self.match is None or self.match.gs is None:
            return
        flat = list(walk_packets(tree))
        i = self.match.cursor
        # 扣留最后一个包: FULL/SHOW_ENTITY/Choices 的子标签/子行在包注册之后
        # 才陆续到达, 立即处理会拿到空标签。留到"行形证明写完整"(_tail_open=False,
        # 组边界/BLOCK_END/下一包头)或 flush 时再处理。
        if flush or not self.stream.tail_open:
            limit = len(flat)
        else:
            limit = max(self.match.cursor, len(flat) - 1)
        while i < limit:
            pkt, depth = flat[i]
            # adapter.is_play_block 不含 entity 判定, 基态捕获需实体 id, 保留 int 检查
            if is_play_block(pkt) and isinstance(pkt.entity, int):
                # 对账基态: PLAY 块开始 = store 尚未应用块内包(预测基态)。
                # 注: 块嵌套(战吼内再打牌)时外层 play 事件被 store 单槽覆写
                # 永不发 → 外层基态残留至局末 reset(仅内存, 无配对污染,
                # 2026-09-17 审计裁定接受; 修需 store 覆写处发信号, FOLLOWUPS)
                self.audit.capture_base(self.match.gs, self.match.knowledge,
                                        self.analyzer, pkt.entity,
                                        target=getattr(pkt, "target", None))
            try:
                self.match.gs.apply(pkt, depth)
            except Exception as exc:  # noqa: BLE001  单包事件失败不拖垮监控
                log.exception("事件处理异常")
                self._emit(f"! 事件处理异常: {type(exc).__name__}: {exc}")
            i += 1
        self.match.cursor = limit
        self.match.gs.settle()               # 块已收口的挂起 PLAY 立即发出

    # ================= store 事件路由(命令式外壳) =================
    def _route(self, evt: dict) -> None:
        kind = evt.get("kind")
        if kind == "turn_start":
            friendly = self.match.gs.friendly_key if self.gs else None
            if evt["first"]:
                if evt["actor"] == friendly:
                    self.match.title_done = True
                    self._emit(f"──── {self.match.game_id} · 我的第1回合开始 (T1) │ "
                               f"{self.match.gs.mana_text(evt['actor'])} ────")
                return
            if friendly is not None and evt["actor"] == friendly:
                n, total = evt["my_turn_no"], evt["total_turn"]
                self.match.title_done = True
                self._emit(f"──── {self.match.game_id} · 我的第{n}回合开始 (T{total}) │ "
                           f"{self.match.gs.mana_text(evt['actor'])} ────")
            else:
                self._snapshot("turn_end")
            return
        if kind == "game_end":
            # 不立即快照: 对手的终局 PLAYSTATE 在同批稍后的包里, 延迟到批尾
            # (全部包应用后)再快照, 保证终局行的胜负双方状态完整 —— 与旧全量导出路径等价
            self.state = "GAME_END"
            self.match.pending_game_end = True
            return
        if kind == "raw":
            return            # 全量收录: 已入 store.unhandled(随 JSONL 落盘), 不渲染
        if (kind == "play" and self.match and self.match.gs is not None
                and evt.get("actor") == self.match.gs.friendly_key):
            is_my_play = True
        else:
            is_my_play = False
        # 对局 hash 先行盖章: 对账 jsonl 的合并主键与链路行/快照同源;
        # enrich 即使返回拷贝({**evt})也会带走已盖字段(审计 Task5 实现注记)
        evt["game_id"] = self.match.game_id
        if kind == "play":
            self.audit.on_play(evt, self.match.gs, self.match.knowledge,
                               self.analyzer)
        evt = self.analyzer.enrich(evt, self.gs, live=not self.mute)
        #        ↑ 解析层: 渲染前实时富化; 静默(追平)期跳过留牌推理不堵日志
        if is_my_play:
            # 富化之后才记账: 若将来推断改变 card_id, 摘要与链路行仍一致(审计 低#10)
            self.match.summary.append(self.carddb.name(evt["card_id"]))
        if len(self.match.rich_events) < 400:
            self.match.rich_events.append(dict(evt))   # 富化结果随快照持久化
        line = chain_line(evt, self.carddb)
        if line is None:                 # 渲染层判弃(开局未揭示触发): 事实已入
            return                       # rich_events 留档, 只是不出显示行
        self.match.chain.append(line)
        msg_kind = _msg_kind_for(evt)
        if msg_kind == KIND_CHAIN:
            actor, friendly = evt.get("actor"), evt.get("friendly")
            tag = TAG_MY if actor is not None and actor == friendly else \
                (TAG_OPP if friendly is not None and actor is not None
                 else TAG_UNKNOWN)
        else:
            tag = ""                     # advice 等专用分色: 不叠加人物色
        # 悬浮窗推荐区从机读字段渲染(不从文本反推); 控制台/文件不用 data
        # advice 专属分色用 advice 键; 其他事件自带 data 键(如 T-2 军师
        # 对战提示)原样透传给侧栏消费方
        data = evt.get("advice") if msg_kind == KIND_ADVICE else evt.get("data")
        self._emit(Msg(msg_kind, line, tag=tag, data=data), msg_kind)

    def _fire_pending_game_end(self) -> None:
        """game_end 延迟快照触发点: 树内包全部应用(冲刷)后再快照+导出。"""
        if not self.match.pending_game_end:
            return
        self.match.pending_game_end = False
        self._snapshot("game_end")
        self._export_training()
        if self._live:                       # 语料已落盘 → 后台增量训练(忙则合并)
            self.model_trainer.request()

    def _export_training(self) -> None:
        """每局结束自动导出训练样本(仅实时来源; 回放用 import-all 子命令批量做)。
        已导过的 (session|局号) 静默跳过(_imported.json 只导新语义)。"""
        if not (self.cfg.auto_training and self._live and self.parser.games):
            return
        gi = self.game_count - 1                # 终局的是"当前作用域这一局"
        try:
            path, corpus = self.exporter.export(
                tree=self.parser.games[gi], store=self.match.gs,
                session=self.session_name or "live", idx=self.game_no,
                decks_path=self.decks_path)
            if path is None:
                return                     # 重复 attach: 该局已导过
            # 切片行: 若下一局 CREATE_GAME 已在本批出现, 边界已冻结本局完整行
            # (活缓冲此刻装的是新局头部行) —— 冻结优先; 否则用活缓冲
            gl = self.stream.frozen_game_lines.pop(gi, self.stream.game_lines)
            raw = corpus.export_raw_log(path, gl or [])
            if self.match:
                self.match.last_raw_path = raw
            if raw:
                self._emit(f"训练样本已导出: {path} (+{raw.name})")
            else:
                self._emit(f"训练样本已导出: {path}")
        except Exception:  # noqa: BLE001
            log.exception("训练样本导出失败")
            self._emit("! 训练样本导出失败")

    def _finalize_game_log(self, gi: int) -> None:
        """局边界收尾: 用冻结的完整行(含终局后尾行)覆写该局切片一次。

        仅对"早前批次已导出过切片"的局有意义(last_raw_path 在); 同批刚导出的
        局用的就是冻结行, pop 已消费, 此处自然空转。"""
        last = self.match.last_raw_path if self.match else None
        gl = self.stream.frozen_game_lines.pop(gi, None)
        if gl is None:
            return                          # 同批导出已消费/从未开启切片
        self.exporter.finalize_slice(last_raw_path=last, game_lines=gl)
        if self.match:
            self.match.last_raw_path = None

    def _snapshot(self, reason: str) -> None:
        if self.match is None or self.match.gs is None:
            return
        if not self.match.gs.meta:
            # DebugPrintGame 在真实日志里位于 CREATE_GAME 块之后(实测 +540 行):
            # 新局注入时可能尚无内容, 此处补注一次; 非空后不再重算 game_meta
            self.match.gs.set_meta(game_meta(self.parser))
        if self.match and self.match.knowledge is not None \
                and self.knowledge.mismatch_count(self.match.gs.played_cids) >= 2:
            self.match.generic = True
        led = self.knowledge.rebuild(self.gs) if self.match.knowledge else None
        # 快照构建/分发/持久化委托给专职服务(含 recent_events 富化字段)
        self.snapshot_service.build_and_emit(
            st=self.gs, led=led, knowledge=self.match.knowledge,
            deck_name=self.cfg.deck_name, generic=self.match.generic,
            game_id=self.match.game_id,
            summary=self.match.summary, rich_events=self.match.rich_events,
            persist=self.store, reason=reason)
        self.match.chain, self.match.summary = [], []
        self.match.rich_events = []

    def _emit(self, msg: str | Msg, kind: str = KIND_NOTICE) -> None:
        if self.mute:
            return
        self.out(msg if isinstance(msg, Msg) else Msg(kind, msg))
