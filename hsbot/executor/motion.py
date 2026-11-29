"""轨迹与时序(纯函数,零依赖)—— 拟人化移动的全部手写常量与依据集中在此。

依据表:docs/superpowers/specs/2026-11-27-autoplay-executor-design.md §7。
"经验值"均出自 docs/EXECUTOR_RESEARCH.md §1.1(原文注明"经验值,无权威来源"),
E1.5 实机后按表现调整。本模块不做 IO、不碰系统 API:给定点与随机源就能复现同一条轨迹。
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

MOVE_BASE_S = 0.20                  # 移动时长 = 0.20s + 0.25s/千像素,上限 0.70s(调研 §1.1)
MOVE_PER_PX_S = 0.25 / 1000
MOVE_MAX_S = 0.70
STEP_S = 0.012                      # 轨迹采样间隔(经验值:高于 125Hz 回报间隔 8ms,再密会被系统合并)
MIN_STEPS = 2                       # 一次移动至少分的步数(少于 2 步等于瞬移)
MAX_STEPS = 120                     # 步数上限:最长移动 0.70s / 12ms ≈ 58 步,上限只防采样间隔被误设成极小值
STRAIGHT_STEPS = 3                  # humanize=False 时直线等分的步数(经验值)
CLICK_HOLD_MIN_S = 0.06             # 按下到松开(调研 §1.1 "down→up 60–150ms")
CLICK_HOLD_MAX_S = 0.15
GAP_MIN_S = 0.05                    # 到位后到按下之间的停顿(调研 §1.1 "点击间隔抖动 50–200ms")
GAP_MAX_S = 0.20
SETTLE_S = 0.08                     # 拖拽到位后、松开前的停顿(经验值)
PICKUP_S = 0.12                     # 拖拽按下后的停顿,让游戏拾取(经验值,需实机调)
PICKUP_STEPS = 3                    # 拾取后先走的步数(经验值,需实机调)
PICKUP_FRAC = 0.04                  # 这几步合计走完起终点距离的 4%(经验值,需实机调)
ARC_MIN = 0.05                      # 轨迹弧度:控制点法向偏移 = 弦长 × [5%, 20%](经验值)
ARC_MAX = 0.20


@dataclass(frozen=True)
class Timing:
    """拟人化时序参数(秒)。默认值即上方常量;测试与回放不改它,而是用 Mouse(humanize=False)。"""

    move_base_s: float = MOVE_BASE_S
    move_per_px_s: float = MOVE_PER_PX_S
    move_max_s: float = MOVE_MAX_S
    step_s: float = STEP_S
    click_hold_min_s: float = CLICK_HOLD_MIN_S
    click_hold_max_s: float = CLICK_HOLD_MAX_S
    gap_min_s: float = GAP_MIN_S
    gap_max_s: float = GAP_MAX_S
    settle_s: float = SETTLE_S
    pickup_s: float = PICKUP_S
    pickup_steps: int = PICKUP_STEPS
    pickup_frac: float = PICKUP_FRAC


def move_duration(dist_px: float, timing: Timing = Timing()) -> float:
    """移动时长(秒):随距离线性增长,夹在 [move_base_s, move_max_s]。"""
    return min(timing.move_max_s,
               timing.move_base_s + timing.move_per_px_s * max(0.0, float(dist_px)))


def steps_for(duration_s: float, step_s: float, minimum: int = MIN_STEPS) -> int:
    """按时长与采样间隔定步数;采样间隔为 0(不等待)时取最小步数;不超过 MAX_STEPS。"""
    if step_s <= 0:
        return minimum
    return min(MAX_STEPS, max(minimum, int(round(duration_s / step_s))))


def smoothstep(t: float) -> float:
    """缓入缓出 3t²−2t³:起停速度为 0,中段最快。"""
    return t * t * (3.0 - 2.0 * t)


def line_path(x1: int, y1: int, x2: int, y2: int, n_steps: int) -> list[tuple[int, int]]:
    """直线等分轨迹(不含起点,含终点);n_steps ≤ 0 时只返回终点。"""
    if n_steps <= 0:
        return [(x2, y2)]
    return [(round(x1 + (x2 - x1) * i / n_steps), round(y1 + (y2 - y1) * i / n_steps))
            for i in range(1, n_steps + 1)]


def arc_path(x1: int, y1: int, x2: int, y2: int, *, n_steps: int,
             rng: random.Random, sign: int | None = None) -> list[tuple[int, int]]:
    """带弧度的轨迹(不含起点,含终点):二次贝塞尔,按 smoothstep 缓动取样。

    控制点 = 弦中点沿法向偏移 弦长×U(ARC_MIN, ARC_MAX),弧顶离弦的距离是偏移量的一半;
    沿弦方向的投影恒为 t×弦长,所以轨迹不会"走回头路"。
    sign:控制点向哪一侧偏移(+1 = y 增大的一侧,即屏幕坐标的下方;−1 = 上方);None = 随机。
    终点恒为 (x2, y2)——点击落点不抖动。
    """
    if n_steps <= 0:
        return [(x2, y2)]
    dist = math.hypot(x2 - x1, y2 - y1)
    if dist == 0:
        return [(x2, y2)] * n_steps
    if sign is None:
        sign = rng.choice((-1.0, 1.0))
    offset = dist * rng.uniform(ARC_MIN, ARC_MAX) * sign
    cx = (x1 + x2) / 2.0 - (y2 - y1) / dist * offset
    cy = (y1 + y2) / 2.0 + (x2 - x1) / dist * offset
    pts = []
    for i in range(1, n_steps + 1):
        t = smoothstep(i / n_steps)
        u = 1.0 - t
        pts.append((round(u * u * x1 + 2.0 * u * t * cx + t * t * x2),
                    round(u * u * y1 + 2.0 * u * t * cy + t * t * y2)))
    pts[-1] = (x2, y2)
    return pts
