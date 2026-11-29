"""motion 纯函数:时长、步数、轨迹(spec 2026-11-27-autoplay-executor §7)。"""
import random

from hsbot.executor.motion import (
    ARC_MAX, ARC_MIN, MAX_STEPS, Timing, arc_path, line_path, move_duration, smoothstep, steps_for,
)


def test_move_duration_grows_with_distance_and_is_clamped():
    assert move_duration(0) == 0.20
    assert move_duration(1000) == 0.45
    assert move_duration(2000) == 0.70
    assert move_duration(9000) == 0.70          # 上限
    assert move_duration(-50) == 0.20           # 负距离无意义,按零处理


def test_move_duration_is_monotonic():
    values = [move_duration(d) for d in (0, 1, 10, 100, 500, 1000, 1999, 2000, 5000)]
    assert values == sorted(values)


def test_smoothstep_ends_midpoint_and_monotonic():
    assert smoothstep(0.0) == 0.0
    assert smoothstep(1.0) == 1.0
    assert smoothstep(0.5) == 0.5
    seq = [smoothstep(i / 100) for i in range(101)]
    assert seq == sorted(seq)


def test_steps_for_follows_duration_and_floor():
    assert steps_for(0.20, 0.012) == 17
    assert steps_for(0.70, 0.012) == 58
    assert steps_for(0.001, 0.012) == 2         # 最少 2 步
    assert steps_for(0.70, 0.0) == 2            # 不等待时取最小步数


def test_steps_for_is_capped():
    assert steps_for(0.70, 1e-9) == MAX_STEPS   # 采样间隔被误设成极小值时不会爆步数


def test_line_path_excludes_start_and_includes_end():
    assert line_path(10, 10, 100, 200, 3) == [(40, 73), (70, 137), (100, 200)]
    assert line_path(0, 0, 5, 5, 0) == [(5, 5)]


def test_arc_path_ends_exactly_on_target_with_requested_length():
    pts = arc_path(100, 100, 1900, 800, n_steps=40, rng=random.Random(7))
    assert len(pts) == 40
    assert pts[-1] == (1900, 800)


def test_arc_path_never_backtracks_along_chord():
    pts = arc_path(100, 100, 1900, 800, n_steps=60, rng=random.Random(11))
    x1, y1, x2, y2 = 100, 100, 1900, 800
    proj = [(x - x1) * (x2 - x1) + (y - y1) * (y2 - y1) for x, y in pts]
    assert all(b >= a for a, b in zip(proj, proj[1:]))


def test_arc_path_is_reproducible_per_seed():
    a = arc_path(0, 0, 1000, 300, n_steps=30, rng=random.Random(3))
    b = arc_path(0, 0, 1000, 300, n_steps=30, rng=random.Random(3))
    c = arc_path(0, 0, 1000, 300, n_steps=30, rng=random.Random(4))
    assert a == b
    assert a != c


def test_arc_path_bulges_within_configured_band():
    # 二次贝塞尔离弦的最大偏离 = 控制点偏移的一半,即弦长的 2.5%–10%
    for seed in range(12):
        pts = arc_path(0, 0, 1000, 0, n_steps=64, rng=random.Random(seed))
        dev = max(abs(y) for _, y in pts)
        assert 1000 * ARC_MIN / 2 - 1 <= dev <= 1000 * ARC_MAX / 2 + 1


def test_arc_path_edge_cases():
    rng = random.Random(1)
    assert arc_path(0, 0, 9, 9, n_steps=0, rng=rng) == [(9, 9)]
    assert arc_path(0, 0, 9, 9, n_steps=-3, rng=rng) == [(9, 9)]
    assert arc_path(5, 5, 5, 5, n_steps=4, rng=rng) == [(5, 5)] * 4    # 距离为 0:原地
    assert arc_path(0, 0, 9, 9, n_steps=1, rng=rng) == [(9, 9)]        # 只分 1 步:只有终点


def test_arc_path_sign_decides_which_side_it_bulges():
    up = arc_path(0, 0, 1000, 0, n_steps=64, rng=random.Random(5), sign=-1)
    down = arc_path(0, 0, 1000, 0, n_steps=64, rng=random.Random(5), sign=1)
    assert max(y for _, y in up) <= 0            # 屏幕坐标里 y 向下为正
    assert min(y for _, y in down) >= 0


def test_timing_defaults_match_documented_constants():
    t = Timing()
    assert (t.click_hold_min_s, t.click_hold_max_s) == (0.06, 0.15)
    assert (t.gap_min_s, t.gap_max_s) == (0.05, 0.20)
