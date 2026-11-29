"""Mouse 门面 —— 把"移动 / 点击 / 拖拽"翻译成后端原语序列。

时序与轨迹全部来自 motion(纯函数);本层只做编排,不含任何手写时序常量。
humanize=False 时:直线 3 步、零等待、无随机 —— 测试与回放据此得到确定序列。
按下过的左键一定会松开(见 _press_then),所以本层不会把鼠标留在按住状态
(唯"松开被系统拒绝且重试仍失败"例外:后端保持按下状态,本层报错/告警,见 backend.release_now)。
动作必须串行:一把非重入锁保证同一 Mouse 上的两个动作不会交错执行(交错会把拖拽
落到错误的终点)——并发的第二个动作直接报错,而不是悄悄排队或混进去。
"""
from __future__ import annotations

import logging
import math
import random
import threading
from typing import Callable

from .backend import InjectionRejected, InputBackend
from .coords import Rect
from .motion import STRAIGHT_STEPS, Timing, arc_path, line_path, move_duration, steps_for

log = logging.getLogger(__name__)


def _inside(bounds: Rect, points: list[tuple[int, int]]) -> bool:
    return all(bounds.contains(px, py) for px, py in points)


class Mouse:
    def __init__(self, backend: InputBackend, *, timing: Timing | None = None,
                 rng: random.Random | None = None, humanize: bool = True) -> None:
        self.backend = backend
        self.timing = timing if timing is not None else Timing()
        self.rng = rng if rng is not None else random.Random()
        self.humanize = humanize
        self._lock = threading.Lock()          # 非重入:动作串行的强制点

    def move_to(self, x: int, y: int) -> None:
        self._begin()
        try:
            self._travel(x, y)
        finally:
            self._lock.release()

    def click(self, x: int, y: int) -> None:
        self._begin()
        try:
            self._travel(x, y)
            self._gap()

            def hold() -> None:
                self._pause(self._hold())

            self._press_then(hold)
        finally:
            self._lock.release()

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self._begin()
        try:
            self._travel(x1, y1)
            self._gap()

            def body() -> None:
                self._pause(self.timing.pickup_s)
                self._pickup(x1, y1, x2, y2)
                self._travel(x2, y2)
                self._pause(self.timing.settle_s)

            self._press_then(body)
        finally:
            self._lock.release()

    # ---------- 内部 ----------
    def _begin(self) -> None:
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Mouse 不允许并发动作:上一个动作尚未结束"
                               "(受约束的调用必须串行,见 spec §6 线程约定)")

    def _press_then(self, body: Callable[[], None]) -> None:
        """按下左键 → 执行 body → 无论成败都松开自己按下的这个键。

        body 正常结束而松不开:报错 —— 鼠标不能留在按住状态。
        body 已抛错而松不开:只留日志,不盖住原异常 —— 原异常才说明为什么中断。"""
        self.backend.button_down()
        try:
            body()
        except BaseException:
            try:
                if not self.backend.release_now():
                    log.warning("动作异常中止,且松开左键失败:后端仍认为左键处于按下状态")
            except Exception:                 # noqa: BLE001  松开自身出错不能盖住原异常
                log.exception("动作异常中止,且松开左键时后端出错")
            raise
        if not self.backend.release_now():
            raise InjectionRejected("松开左键失败:后端仍认为左键处于按下状态")

    def _travel(self, x: int, y: int) -> None:
        start = self.backend.position()
        if start is None:                     # 不知当前位置:无法成轨,直达
            self.backend.move_to(x, y)
            return
        if start == (x, y):
            return
        bounds = self.backend.bounds()
        inside = bounds is None or bounds.contains(*start)
        if not inside:
            # 起点在允许范围之外(标题栏、别的屏幕):轨迹的头几个点都会被安全闸拒绝,
            # 而且永远到不了目标 —— 直达,让下一步从目标点重新开始
            pts, pause = [(x, y)], 0.0
        elif self.humanize:
            pts, pause = self._arc(start, x, y, bounds), self.timing.step_s
        else:
            pts, pause = line_path(start[0], start[1], x, y, STRAIGHT_STEPS), 0.0
        for px, py in pts:
            self.backend.move_to(px, py)
            self._pause(pause)

    def _arc(self, start: tuple[int, int], x: int, y: int,
             bounds: Rect | None) -> list[tuple[int, int]]:
        """弧线轨迹。它不能越出允许的范围(游戏窗口):越出就换到另一侧鼓;
        两侧都放不下就走直线 —— 起终点都在范围内时,取整后的直线点必然也在范围内。"""
        dist = math.hypot(x - start[0], y - start[1])
        n = steps_for(move_duration(dist, self.timing), self.timing.step_s)
        sign = self.rng.choice((-1, 1))
        pts = arc_path(start[0], start[1], x, y, n_steps=n, rng=self.rng, sign=sign)
        if bounds is None or _inside(bounds, pts):
            return pts
        flipped = arc_path(start[0], start[1], x, y, n_steps=n, rng=self.rng, sign=-sign)
        if _inside(bounds, flipped):
            return flipped
        return line_path(start[0], start[1], x, y, STRAIGHT_STEPS)

    def _pickup(self, x1: int, y1: int, x2: int, y2: int) -> None:
        """按下后先走一小段(触发瞄准箭头),再走余下路径 —— 瞬移式拖拽会丢失拖拽语义。"""
        f = self.timing.pickup_frac
        end = (round(x1 + (x2 - x1) * f), round(y1 + (y2 - y1) * f))
        for px, py in line_path(x1, y1, end[0], end[1], self.timing.pickup_steps):
            self.backend.move_to(px, py)
            self._pause(self.timing.step_s)

    def _hold(self) -> float:
        if self.humanize:
            return self.rng.uniform(self.timing.click_hold_min_s, self.timing.click_hold_max_s)
        return 0.0

    def _gap(self) -> None:
        if self.humanize:
            self._pause(self.rng.uniform(self.timing.gap_min_s, self.timing.gap_max_s))

    def _pause(self, seconds: float) -> None:
        if self.humanize and seconds > 0:
            self.backend.sleep(seconds)
