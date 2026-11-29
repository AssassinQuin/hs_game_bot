# 执行层输入层(E1)实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 交付 `hsbot/executor/`:能在 Windows 上定位炉石窗口、把坐标换算成物理像素、以拟人化轨迹执行移动/点击/拖拽,并且默认不注入任何输入。

**Architecture:** 纯函数层(`coords` / `motion`,零依赖)→ 系统调用层(`win`,唯一碰 ctypes)→ 带安全闸的后端(`backend`)→ 门面(`mouse`)。真实注入必须显式 `SendInputBackend.arm(hwnd)`,每个注入原语前逐项过闸;测试与回放只用 `NullBackend`。

**Tech Stack:** Python 3.11 标准库(`ctypes` / `dataclasses` / `math` / `random` / `time` / `argparse`);pytest。零新增依赖。

**Spec:** `docs/superpowers/specs/2026-11-27-autoplay-executor-design.md`(§4 接口、§5 流程、§6 安全不变式、§7 参数依据、§8 测试矩阵)

> **注意(2026-11-27 独立评审后)**:下文各任务里的代码块是**初审前**的版本。评审后接口有变
> (如 `arm(guard)` → `arm(hwnd)`、删除带安全闸的 `button_up`、`release_now()` 改为返回是否松开成功),
> **最终代码以仓库为准**。逐条差异与原因见文末"评审后修复"一节。测试总数 44 → 69。

## Global Constraints

- 只用标准库,**不新增依赖**。
- **只新增文件**:`hsbot/executor/*`、`tests/test_executor_*.py`。允许修改的既有文件仅限 `tests/conftest.py`(导入期替换真实系统调用,防注入与防 DPI 副作用)与 `docs/` 回填。工作区里 `hsbot/store.py`、`hsbot/render.py`、`hsbot/overlay.py` 与三个测试文件有他人未提交改动,**不碰**。
- **测试零注入**:真实 `WinApi.send_mouse` 在测试进程里一律直接失败;测试只用 `NullBackend` / `FakeApi`。不弹窗、不抢前台。
- **坐标一律物理像素**;进程 DPI 感知只在 `arm()` 与 `probe` 里置位,import 时不置位。本机 Python 默认不感知 DPI(屏幕报 2048×1152)。
- **手写常量必须给依据**,依据表在 spec §7;"经验值"须注明。
- **提交与推送须用户明确确认**:各任务不自动提交,全部完成后汇总改动清单等确认。
- 新文件行尾 LF;注释与文档用中文,沿仓库惯例。
- 测试命令统一 `python -m pytest <文件> -q`。

## 文件结构

| 文件 | 职责 | 依赖 |
|---|---|---|
| `hsbot/executor/__init__.py` | 包说明与对外导出 | backend、mouse |
| `hsbot/executor/coords.py` | 纯函数:归一化 ↔ 物理像素、设计坐标缩放;定义 `Rect` | 无 |
| `hsbot/executor/motion.py` | 纯函数:时长、步数、轨迹;全部时序常量与依据 | 无 |
| `hsbot/executor/win.py` | ctypes 封装:结构体、窗口枚举、前台、DPI、光标、SendInput;窗口筛选纯函数 | coords |
| `hsbot/executor/backend.py` | `InputBackend` 协议、`NullBackend`、`SendInputBackend`(安全闸) | coords、win |
| `hsbot/executor/mouse.py` | `Mouse` 门面:move_to / click / drag | backend、motion |
| `hsbot/executor/__main__.py` | `python -m hsbot.executor probe`(只读诊断) | win |
| `tests/test_executor_{coords,motion,win,backend,mouse,cli}.py` | 各层测试 | — |

---

### Task 1: 坐标换算 `coords.py`

**Files:**
- Create: `hsbot/executor/__init__.py`(本任务只放包说明;Task 5 补导出)
- Create: `hsbot/executor/coords.py`
- Test: `tests/test_executor_coords.py`

**Interfaces:**
- Produces: `Rect(left, top, width, height)` 及 `Rect.contains(x, y) -> bool`;`to_normalized(x, y, vscreen) -> (nx, ny)`;`unit_to_physical(u, v, client) -> (x, y)`;`design_to_physical(dx, dy, client) -> (x, y)`

- [x] **Step 1: 写失败的测试**

```python
"""coords 纯函数:三个坐标系的换算(spec 2026-11-27-autoplay-executor §4)。"""
from hsbot.executor.coords import Rect, design_to_physical, to_normalized, unit_to_physical

FULL = Rect(0, 0, 2560, 1440)              # 本机:单屏 2560×1440 物理像素
DUAL = Rect(-1920, -200, 4480, 1880)       # 双屏:副屏在主屏左上,虚拟屏幕原点为负


def test_rect_contains_is_half_open():
    assert Rect(10, 20, 5, 4).contains(10, 20)
    assert Rect(10, 20, 5, 4).contains(14, 23)
    assert not Rect(10, 20, 5, 4).contains(15, 23)    # 右边界不含
    assert not Rect(10, 20, 5, 4).contains(10, 24)    # 下边界不含


def test_to_normalized_maps_edges_to_abs_range():
    assert to_normalized(0, 0, FULL) == (0, 0)
    assert to_normalized(2559, 1439, FULL) == (65535, 65535)


def test_to_normalized_round_trips_every_pixel():
    for x in range(FULL.width):
        assert round(to_normalized(x, 0, FULL)[0] * 2559 / 65535) == x
    for y in range(FULL.height):
        assert round(to_normalized(0, y, FULL)[1] * 1439 / 65535) == y


def test_to_normalized_uses_virtual_screen_origin():
    assert to_normalized(-1920, -200, DUAL) == (0, 0)
    assert to_normalized(2559, 1679, DUAL) == (65535, 65535)


def test_unit_to_physical_corners_and_quarters():
    assert unit_to_physical(0.0, 0.0, FULL) == (0, 0)
    assert unit_to_physical(1.0, 1.0, FULL) == (2559, 1439)
    assert unit_to_physical(0.25, 0.75, FULL) == (640, 1079)
    assert unit_to_physical(0.5, 0.5, DUAL) == (-1920 + 2240, -200 + 940)


def test_design_to_physical_scales_by_client_height():
    assert design_to_physical(960, 540, FULL) == (1280, 720)
    small = Rect(100, 50, 1280, 720)
    assert design_to_physical(1920, 1080, small) == (1380, 770)
```

- [x] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_executor_coords.py -q`
Expected: FAIL,`ModuleNotFoundError: No module named 'hsbot.executor'`

- [x] **Step 3: 最小实现**

`hsbot/executor/__init__.py`:

```python
"""执行层(手)—— 鼠标输入模拟。

设计:docs/superpowers/specs/2026-11-27-autoplay-executor-design.md。
本包不 import hsbot 其他模块。
"""
```

`hsbot/executor/coords.py`:

```python
"""坐标换算(纯函数,零依赖)—— 执行层一切坐标都是屏幕物理像素。

三个坐标系:设计坐标(1920×1080 标定基准)→ 客户区物理像素 → SendInput 归一化(0..65535)。
设计见 docs/superpowers/specs/2026-11-27-autoplay-executor-design.md §4。
"""
from __future__ import annotations

from dataclasses import dataclass

ABS_MAX = 65535                  # SendInput 绝对坐标上限(MSDN:归一化到 0..65535)
DESIGN_W, DESIGN_H = 1920, 1080  # 标定基准(docs/EXECUTOR_RESEARCH.md §1.3)


@dataclass(frozen=True)
class Rect:
    """屏幕坐标系矩形,一律物理像素。"""

    left: int
    top: int
    width: int
    height: int

    def contains(self, x: int, y: int) -> bool:
        """左闭右开:右边界与下边界不算在内。"""
        return (self.left <= x < self.left + self.width
                and self.top <= y < self.top + self.height)


def to_normalized(x: int, y: int, vscreen: Rect) -> tuple[int, int]:
    """物理像素 → SendInput 归一化坐标;虚拟屏幕的边缘像素映射到 0 与 ABS_MAX。"""
    nx = round((x - vscreen.left) * ABS_MAX / max(1, vscreen.width - 1))
    ny = round((y - vscreen.top) * ABS_MAX / max(1, vscreen.height - 1))
    return nx, ny


def unit_to_physical(u: float, v: float, client: Rect) -> tuple[int, int]:
    """客户区单位坐标(0..1)→ 物理像素:(0,0) 是左上角像素,(1,1) 是右下角像素。"""
    return (client.left + round(u * (client.width - 1)),
            client.top + round(v * (client.height - 1)))


def design_to_physical(dx: float, dy: float, client: Rect) -> tuple[int, int]:
    """设计坐标(1920×1080 基准)→ 物理像素:等比缩放 s = 客户区高 / 1080,左上角对齐。

    炉石 UI 是否严格等比待实测(E1.5);若不等比,只改本函数一处。"""
    s = client.height / DESIGN_H
    return client.left + round(dx * s), client.top + round(dy * s)
```

- [x] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_executor_coords.py -q`
Expected: `6 passed`

---

### Task 2: 轨迹与时序 `motion.py`

**Files:**
- Create: `hsbot/executor/motion.py`
- Test: `tests/test_executor_motion.py`

**Interfaces:**
- Produces: 常量 `STRAIGHT_STEPS`、`Timing`;`move_duration(dist_px, timing=Timing()) -> float`;`steps_for(duration_s, step_s, minimum=MIN_STEPS) -> int`;`smoothstep(t) -> float`;`line_path(x1, y1, x2, y2, n_steps) -> list[(x, y)]`;`arc_path(x1, y1, x2, y2, *, n_steps, rng) -> list[(x, y)]`(均不含起点、含终点)

- [x] **Step 1: 写失败的测试**

```python
"""motion 纯函数:时长、步数、轨迹(spec 2026-11-27-autoplay-executor §7)。"""
import random

from hsbot.executor.motion import (
    ARC_MAX, ARC_MIN, Timing, arc_path, line_path, move_duration, smoothstep, steps_for,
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


def test_timing_defaults_match_documented_constants():
    t = Timing()
    assert (t.click_hold_min_s, t.click_hold_max_s) == (0.06, 0.15)
    assert (t.gap_min_s, t.gap_max_s) == (0.05, 0.20)
```

- [x] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_executor_motion.py -q`
Expected: FAIL,`ModuleNotFoundError: No module named 'hsbot.executor.motion'`

- [x] **Step 3: 最小实现**

```python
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
    """按时长与采样间隔定步数;采样间隔为 0(不等待)时取最小步数。"""
    if step_s <= 0:
        return minimum
    return max(minimum, int(round(duration_s / step_s)))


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
             rng: random.Random) -> list[tuple[int, int]]:
    """带弧度的轨迹(不含起点,含终点):二次贝塞尔,按 smoothstep 缓动取样。

    控制点 = 弦中点沿法向偏移 弦长×U(ARC_MIN, ARC_MAX),方向随机;
    沿弦方向的投影恒为 t×弦长,所以轨迹不会"走回头路"。
    终点恒为 (x2, y2)——点击落点不抖动。
    """
    if n_steps <= 0:
        return [(x2, y2)]
    dist = math.hypot(x2 - x1, y2 - y1)
    if dist == 0:
        return [(x2, y2)] * n_steps
    offset = dist * rng.uniform(ARC_MIN, ARC_MAX) * rng.choice((-1.0, 1.0))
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
```

- [x] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_executor_motion.py -q`
Expected: `10 passed`

---

### Task 3: 系统调用层 `win.py` 与"测试零注入"安全网

**Files:**
- Create: `hsbot/executor/win.py`
- Modify: `tests/conftest.py`(顶部加 `import pytest`;文件末尾追加会话夹具)
- Test: `tests/test_executor_win.py`

**Interfaces:**
- Consumes: Task 1 的 `Rect`
- Produces: 常量 `MOUSEEVENTF_*`、`VK_F12`;异常 `ExecutorUnavailable`;结构体 `INPUT`、`MOUSEINPUT`;`WindowInfo(hwnd, title, cls, pid, proc_name, client, is_foreground)`;`GameWindowCriteria(proc_name="Hearthstone.exe", cls_prefix="Unity")`;`select_game_window(windows, criteria) -> WindowInfo | None`;`WinApi` 的 `virtual_screen() / enable_dpi_awareness() / dpi_awareness() / windows() / foreground() / cursor_pos() / key_pressed(vk) / send_mouse(nx, ny, flags)`

- [x] **Step 1: 写失败的测试**

```python
"""win:结构体布局、窗口筛选纯函数、只读系统查询(不发送任何输入)。"""
import ctypes
import sys

import pytest

from hsbot.executor.coords import Rect
from hsbot.executor.win import INPUT, MOUSEINPUT, GameWindowCriteria, WindowInfo, select_game_window

win32_only = pytest.mark.skipif(sys.platform != "win32", reason="执行层只支持 Windows")


def win(hwnd=1, cls="UnityWndClass", proc="Hearthstone.exe", title="Hearthstone", w=2560, h=1440):
    return WindowInfo(hwnd=hwnd, title=title, cls=cls, pid=100 + hwnd, proc_name=proc,
                      client=Rect(0, 0, w, h), is_foreground=False)


@win32_only
def test_input_struct_layout_matches_platform():
    ptr = ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(INPUT) == (40 if ptr == 8 else 28)
    assert ctypes.sizeof(MOUSEINPUT) == (32 if ptr == 8 else 24)
    assert INPUT.mi.offset == ptr            # type 之后是联合体(含对齐填充)


def test_select_prefers_process_name_over_class():
    other = win(hwnd=1, proc="OtherUnityGame.exe", title="Other")
    game = win(hwnd=2, cls="SomeClass", proc="hearthstone.exe")     # 进程名不分大小写
    assert select_game_window([other, game]) is game


def test_select_rejects_other_unity_game_with_known_process():
    assert select_game_window([win(hwnd=1, proc="OtherUnityGame.exe")]) is None


def test_select_falls_back_to_class_only_when_process_unknown():
    unknown = win(hwnd=1, proc="")           # 进程名拿不到(权限等):才看窗口类
    assert select_game_window([unknown]) is unknown


def test_select_takes_largest_client_when_multiple():
    small, big = win(hwnd=1, w=1280, h=720), win(hwnd=2)
    assert select_game_window([small, big]) is big


def test_select_returns_none_without_match():
    chrome = win(hwnd=1, cls="Chrome_WidgetWin_1", proc="chrome.exe")
    assert select_game_window([chrome]) is None
    assert select_game_window([]) is None


@win32_only
def test_live_queries_are_read_only_and_sane():
    from hsbot.executor.win import WinApi
    api = WinApi()
    vs = api.virtual_screen()
    assert vs.width > 0 and vs.height > 0
    assert api.dpi_awareness() in (-1, 0, 1, 2)
    assert isinstance(api.windows(), list)
    assert isinstance(api.key_pressed(0x7B), bool)
```

- [x] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_executor_win.py -q`
Expected: FAIL,`ModuleNotFoundError: No module named 'hsbot.executor.win'`

- [x] **Step 3: 加"测试零注入"安全网**

`tests/conftest.py` 顶部 `import sys` 之后加一行:

```python
import pytest
```

`tests/conftest.py` 文件末尾追加:

```python


# ================= 执行层安全网:测试零注入 =================

@pytest.fixture(autouse=True, scope="session")
def _forbid_real_mouse_injection():
    """真实系统 API 的鼠标发送在测试进程里一律直接失败
    (docs/superpowers/specs/2026-11-27-autoplay-executor-design.md §6.3)。
    测试只用 NullBackend / FakeApi;出现真实注入一定是测试写错了。"""
    try:
        from hsbot.executor import win as _win
    except ImportError:          # 执行层尚未建包时不动任何东西
        yield
        return
    original = _win.WinApi.send_mouse

    def _forbidden(self, nx, ny, flags):
        raise AssertionError("测试禁止真实鼠标注入(用 NullBackend / FakeApi)")

    _win.WinApi.send_mouse = _forbidden
    yield
    _win.WinApi.send_mouse = original
```

- [x] **Step 4: 最小实现**

```python
"""Win32 封装(ctypes)—— 执行层唯一碰 user32 / kernel32 / shcore 的模块。

为什么用 ctypes:pywin32 在本机 DLL 加载失败(2026-11-27 实测),pydirectinput 未装;
与调研 §1.1 结论一致("直写 SendInput,首选,零依赖")。
本模块只做系统调用的忠实转述:不做安全判断(安全闸在 backend.py),不解释游戏语义。
64 位下句柄与结构体布局是这类代码最高频的故障源,所以每个调用都显式声明 argtypes / restype。
非 Windows 平台 import 不报错,但 WinApi() 构造会抛 ExecutorUnavailable。
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from dataclasses import dataclass

from .coords import Rect

# ── WinUser.h / WinNT.h 常量 ──
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
INPUT_MOUSE = 0
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_PER_MONITOR_DPI_AWARE = 2
VK_F12 = 0x7B                      # 急停键默认值(依据见 spec §7)


class ExecutorUnavailable(RuntimeError):
    """无法使用真实系统 API(非 Windows,或进程 DPI 感知置位失败)。"""


class MOUSEINPUT(ctypes.Structure):
    _fields_ = (("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t))


class KEYBDINPUT(ctypes.Structure):
    _fields_ = (("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t))


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = (("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD))


class _INPUTUNION(ctypes.Union):
    _fields_ = (("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT))


class INPUT(ctypes.Structure):
    """winnt.h 的 INPUT:type + 匿名联合。布局须与系统一致(64 位下 40 字节)。"""

    _fields_ = (("type", wintypes.DWORD), ("u", _INPUTUNION))
    _anonymous_ = ("u",)


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    cls: str
    pid: int
    proc_name: str             # 取不到时为空串(权限等)
    client: Rect               # 客户区在屏幕上的矩形;物理像素,须进程已 DPI 感知
    is_foreground: bool


@dataclass(frozen=True)
class GameWindowCriteria:
    """判据:进程名为主;进程名拿不到时才看窗口类前缀。"""

    proc_name: str = "Hearthstone.exe"
    cls_prefix: str = "Unity"


def select_game_window(windows, criteria: GameWindowCriteria = GameWindowCriteria()):
    """从可见顶层窗口里挑炉石窗口;多个命中取客户区最大的;没有则 None。

    进程名已知且不是炉石的 Unity 窗口一律排除 —— 否则同时开着别的 Unity 游戏会误认。"""
    def rank(w: WindowInfo) -> tuple[int, int]:
        by_proc = w.proc_name.lower() == criteria.proc_name.lower()
        by_cls = not w.proc_name and w.cls.startswith(criteria.cls_prefix)
        return (2 if by_proc else 1 if by_cls else 0, w.client.width * w.client.height)

    best = max(windows, key=rank, default=None)
    return best if best is not None and rank(best)[0] else None


class WinApi:
    """真实的 Win32 调用。只在 Windows 可构造。"""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise ExecutorUnavailable("执行层只支持 Windows")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._bind()

    # ---------- 查询 ----------
    def virtual_screen(self) -> Rect:
        u = self._user32
        return Rect(u.GetSystemMetrics(SM_XVIRTUALSCREEN), u.GetSystemMetrics(SM_YVIRTUALSCREEN),
                    u.GetSystemMetrics(SM_CXVIRTUALSCREEN), u.GetSystemMetrics(SM_CYVIRTUALSCREEN))

    def dpi_awareness(self) -> int:
        """0 不感知 / 1 系统级 / 2 每显示器;查不到返回 -1。"""
        try:
            shcore = ctypes.WinDLL("shcore")
        except OSError:
            return -1
        shcore.GetProcessDpiAwareness.argtypes = (wintypes.HANDLE, ctypes.POINTER(ctypes.c_int))
        shcore.GetProcessDpiAwareness.restype = ctypes.c_long
        value = ctypes.c_int(-1)
        if shcore.GetProcessDpiAwareness(None, ctypes.byref(value)) != 0:
            return -1
        return value.value

    def enable_dpi_awareness(self) -> bool:
        """置位每显示器 DPI 感知。已经置位过(或系统不支持)时返回 False,不算错误。"""
        u = self._user32
        if hasattr(u, "SetProcessDpiAwarenessContext"):
            if u.SetProcessDpiAwarenessContext(wintypes.HANDLE(-4)):    # PER_MONITOR_AWARE_V2
                return True
        try:
            shcore = ctypes.WinDLL("shcore")
        except OSError:
            return False
        shcore.SetProcessDpiAwareness.argtypes = (ctypes.c_int,)
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        return shcore.SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE) == 0

    def windows(self) -> list[WindowInfo]:
        u = self._user32
        out: list[WindowInfo] = []
        errors: list[BaseException] = []

        def visit(hwnd, _lparam):
            try:
                if u.IsWindowVisible(hwnd):
                    out.append(self._window_info(hwnd))
            except Exception as exc:  # noqa: BLE001  ctypes 回调里抛不出异常,先收着
                errors.append(exc)
                return False
            return True

        u.EnumWindows(self._enum_proc(visit), 0)
        if errors:
            raise errors[0]
        return out

    def _window_info(self, hwnd) -> WindowInfo:
        u = self._user32
        buf = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd, buf, 256)
        title = buf.value
        u.GetClassNameW(hwnd, buf, 256)
        cls = buf.value
        pid = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        rect = wintypes.RECT()
        u.GetClientRect(hwnd, ctypes.byref(rect))
        origin = wintypes.POINT(0, 0)
        u.ClientToScreen(hwnd, ctypes.byref(origin))
        fg = u.GetForegroundWindow()
        return WindowInfo(hwnd=int(hwnd), title=title, cls=cls, pid=int(pid.value),
                          proc_name=self._proc_name(int(pid.value)),
                          client=Rect(origin.x, origin.y, rect.right - rect.left,
                                      rect.bottom - rect.top),
                          is_foreground=fg is not None and fg == hwnd)

    def _proc_name(self, pid: int) -> str:
        k = self._kernel32
        handle = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if not k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return ""
            return os.path.basename(buf.value)
        finally:
            k.CloseHandle(handle)

    def foreground(self) -> int:
        fg = self._user32.GetForegroundWindow()
        return int(fg) if fg else 0

    def cursor_pos(self) -> tuple[int, int] | None:
        pt = wintypes.POINT()
        if not self._user32.GetCursorPos(ctypes.byref(pt)):
            return None
        return pt.x, pt.y

    def key_pressed(self, vk: int) -> bool:
        return bool(self._user32.GetAsyncKeyState(vk) & 0x8000)

    # ---------- 发送 ----------
    def send_mouse(self, nx: int, ny: int, flags: int) -> bool:
        """SendInput 一条鼠标事件;坐标为 0..65535 归一化(换算归 coords)。"""
        inp = INPUT(type=INPUT_MOUSE)
        inp.mi = MOUSEINPUT(dx=nx, dy=ny, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
        return self._user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) == 1

    # ---------- 绑定 ----------
    def _bind(self) -> None:
        u, k = self._user32, self._kernel32
        self._enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.EnumWindows.argtypes = (self._enum_proc, wintypes.LPARAM)
        u.EnumWindows.restype = wintypes.BOOL
        u.IsWindowVisible.argtypes = (wintypes.HWND,)
        u.IsWindowVisible.restype = wintypes.BOOL
        u.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        u.GetClassNameW.restype = ctypes.c_int
        u.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        u.GetClientRect.restype = wintypes.BOOL
        u.ClientToScreen.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
        u.ClientToScreen.restype = wintypes.BOOL
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
        u.GetCursorPos.restype = wintypes.BOOL
        u.GetSystemMetrics.argtypes = (ctypes.c_int,)
        u.GetSystemMetrics.restype = ctypes.c_int
        u.GetAsyncKeyState.argtypes = (ctypes.c_int,)
        u.GetAsyncKeyState.restype = ctypes.c_short
        u.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        u.SendInput.restype = wintypes.UINT
        if hasattr(u, "SetProcessDpiAwarenessContext"):
            u.SetProcessDpiAwarenessContext.argtypes = (wintypes.HANDLE,)
            u.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.OpenProcess.restype = wintypes.HANDLE
        k.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                 ctypes.POINTER(wintypes.DWORD))
        k.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k.CloseHandle.argtypes = (wintypes.HANDLE,)
        k.CloseHandle.restype = wintypes.BOOL
```

- [x] **Step 5: 跑测试确认通过**

Run: `python -m pytest tests/test_executor_win.py -q`
Expected: `7 passed`

---

### Task 4: 输入后端与安全闸 `backend.py`

**Files:**
- Create: `hsbot/executor/backend.py`
- Test: `tests/test_executor_backend.py`

**Interfaces:**
- Consumes: Task 1 的 `Rect`、`to_normalized`;Task 3 的 `WinApi`(以鸭子类型注入)、`ExecutorUnavailable`、`MOUSEEVENTF_*`、`VK_F12`
- Produces: `NotSafeToAct`、`PanicStop`;`InputBackend` 协议(`position / move_to / button_down / button_up / sleep / release_now`);`NullBackend`(属性 `calls`);`SendInputBackend(api, *, panic_vk=VK_F12)` 的 `armed / arm(guard) / disarm() / release_now()` 及协议方法,属性 `sent`

- [x] **Step 1: 写失败的测试**

```python
"""backend:安全闸(spec 2026-11-27-autoplay-executor §5 / §6)。全部用 FakeApi,零注入。"""
import pytest

from hsbot.executor.backend import NotSafeToAct, PanicStop, SendInputBackend
from hsbot.executor.coords import Rect
from hsbot.executor.win import (
    MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MOVE,
    MOUSEEVENTF_VIRTUALDESK, ExecutorUnavailable,
)

MOVE_ABS = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK


class FakeApi:
    """WinApi 的测试替身:只记录,不碰系统。"""

    def __init__(self, vscreen=Rect(0, 0, 2560, 1440), dpi_after_enable=2, send_ok=True):
        self.vscreen = vscreen
        self.dpi_after_enable = dpi_after_enable
        self.send_ok = send_ok
        self.sent = []          # 实际"发出"的 (nx, ny, flags)
        self.calls = []         # 调用过的 WinApi 方法名
        self.keys_down = set()
        self.dpi = 0

    def enable_dpi_awareness(self):
        self.calls.append("enable_dpi")
        self.dpi = self.dpi_after_enable
        return self.dpi_after_enable != 0

    def dpi_awareness(self):
        return self.dpi

    def virtual_screen(self):
        return self.vscreen

    def key_pressed(self, vk):
        return vk in self.keys_down

    def send_mouse(self, nx, ny, flags):
        self.calls.append("send")
        self.sent.append((nx, ny, flags))
        return self.send_ok


def armed(api, guard=lambda: True):
    backend = SendInputBackend(api)
    backend.arm(guard)
    return backend


def test_fresh_backend_is_disarmed_and_refuses_everything():
    api = FakeApi()
    backend = SendInputBackend(api)
    assert backend.armed is False
    with pytest.raises(NotSafeToAct):
        backend.move_to(100, 100)
    with pytest.raises(NotSafeToAct):
        backend.button_down()
    assert api.sent == []


def test_arm_enables_dpi_awareness_and_opens_gate():
    api = FakeApi()
    backend = armed(api)
    assert "enable_dpi" in api.calls
    assert backend.armed is True
    backend.move_to(2559, 1439)
    assert api.sent == [(65535, 65535, MOVE_ABS)]


def test_arm_refuses_when_process_stays_dpi_unaware():
    backend = SendInputBackend(FakeApi(dpi_after_enable=0))
    with pytest.raises(ExecutorUnavailable):
        backend.arm(lambda: True)
    assert backend.armed is False


def test_disarm_closes_gate():
    backend = armed(FakeApi())
    backend.disarm()
    assert backend.armed is False
    with pytest.raises(NotSafeToAct):
        backend.move_to(1, 1)


def test_unrelated_foreground_window_refuses():
    backend = armed(FakeApi(), guard=lambda: False)
    with pytest.raises(NotSafeToAct, match="前台"):
        backend.move_to(100, 100)


def test_panic_key_stops_before_sending():
    api = FakeApi()
    backend = armed(api)
    api.keys_down.add(0x7B)
    with pytest.raises(PanicStop):
        backend.move_to(100, 100)
    assert api.sent == []


def test_target_outside_virtual_screen_refuses():
    backend = armed(FakeApi(vscreen=Rect(0, 0, 1920, 1080)))
    with pytest.raises(NotSafeToAct, match="虚拟屏幕"):
        backend.move_to(2000, 10)
    assert backend.sent == []


def test_gate_is_rechecked_before_every_primitive():
    answers = iter((True, True, False))      # 第三次检查失败
    api = FakeApi()
    backend = armed(api, guard=lambda: next(answers))
    backend.move_to(100, 100)
    backend.button_down()
    with pytest.raises(NotSafeToAct):
        backend.button_up()
    assert len(api.sent) == 2                # 第三个原语没有发出


def test_release_now_only_releases_a_button_this_backend_pressed():
    api = FakeApi()
    backend = SendInputBackend(api)
    backend.release_now()
    assert api.sent == []                     # 没开、没按过:什么都不发
    backend.arm(lambda: True)
    backend.release_now()
    assert api.sent == []                     # 开了但没按过:什么都不发
    backend.button_down()
    backend.disarm()
    backend.release_now()                    # 已关闸仍然只负责松开
    backend.release_now()
    assert api.sent == [(0, 0, MOUSEEVENTF_LEFTDOWN), (0, 0, MOUSEEVENTF_LEFTUP)]


def test_failed_send_raises_and_leaves_no_pressed_state():
    api = FakeApi(send_ok=False)
    backend = armed(api)
    with pytest.raises(NotSafeToAct):
        backend.button_down()
    backend.release_now()
    assert api.sent == [(0, 0, MOUSEEVENTF_LEFTDOWN)]   # 只尝试过按下:系统没收下,不存在"待松开"
    assert backend.sent == []                           # 被系统拒绝的事件不算"已发出"
```

> 施工更正(2026-11-27):本条最初误写成断言 `backend.sent` 含被拒绝的那次按下,与 `sent` = "实际发出的"的定义矛盾;按定义改正测试,实现不变。

- [x] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_executor_backend.py -q`
Expected: FAIL,`ModuleNotFoundError: No module named 'hsbot.executor.backend'`

- [x] **Step 3: 最小实现**

```python
"""输入后端 —— 安全闸所在。

设计:docs/superpowers/specs/2026-11-27-autoplay-executor-design.md §5 / §6。
- NullBackend:只记录、不注入、不真睡;测试 / 回放 / 干跑唯一允许的后端。
- SendInputBackend:真实注入。构造后恒为未开启;arm() 之前任何原语都抛 NotSafeToAct,
  且每个原语前逐项过闸(已开启 → 前台是游戏窗口 → 急停键未按下 → 目标点在屏幕内)。
"""
from __future__ import annotations

import time
from typing import Callable, Protocol

from .coords import Rect, to_normalized
from .win import (
    MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, MOUSEEVENTF_MOVE,
    MOUSEEVENTF_VIRTUALDESK, VK_F12, ExecutorUnavailable, WinApi,
)

PANIC_VK = VK_F12          # 急停键默认值(依据见 spec §7;炉石是否占用待实测,可配置)

MOVE_ABS = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK


class NotSafeToAct(RuntimeError):
    """安全闸未通过:该原语没有发送。"""


class PanicStop(NotSafeToAct):
    """急停键按下。"""


class InputBackend(Protocol):
    def position(self) -> tuple[int, int] | None: ...
    def move_to(self, x: int, y: int) -> None: ...
    def button_down(self) -> None: ...
    def button_up(self) -> None: ...
    def release_now(self) -> None: ...
    def sleep(self, seconds: float) -> None: ...


class NullBackend:
    """只记录、不注入、不真睡。calls = [("move", x, y) | ("down",) | ("up",)]。

    光标与按键状态单独记账,不从 calls 反推:calls 是给人看的日志,可以随时清空;
    而真实后端的光标位置来自系统,不会因为清日志而"忘记"——两者必须一致。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self._pos: tuple[int, int] | None = None
        self._down = False

    def position(self) -> tuple[int, int] | None:
        return self._pos

    def move_to(self, x: int, y: int) -> None:
        self._pos = (int(x), int(y))
        self.calls.append(("move", int(x), int(y)))

    def button_down(self) -> None:
        self._down = True
        self.calls.append(("down",))

    def button_up(self) -> None:
        self._down = False
        self.calls.append(("up",))

    def release_now(self) -> None:
        if self._down:
            self.button_up()

    def sleep(self, seconds: float) -> None:
        pass                      # 不真睡:测试零等待


class SendInputBackend:
    """真实注入(ctypes SendInput)。"""

    def __init__(self, api: WinApi, *, panic_vk: int = PANIC_VK) -> None:
        self.api = api
        self.panic_vk = panic_vk
        self.sent: list[tuple[int, int, int]] = []      # 实际发出的 (nx, ny, flags),留档 / 诊断
        self._armed = False
        self._guard: Callable[[], bool] | None = None
        self._vscreen: Rect | None = None
        self._left_down = False                           # 本后端是否按下过左键且尚未松开

    @property
    def armed(self) -> bool:
        return self._armed

    def arm(self, guard: Callable[[], bool]) -> None:
        """开启真实注入。guard = "前台是游戏窗口"的判定,每个原语前都会调用。

        先置位进程 DPI 感知:本机 Python 默认不感知,此时屏幕与坐标被缩放到 2048×1152
        (2026-11-27 实测),与物理像素的模板匹配、点击必然错位 —— 置位后仍不感知就拒绝开启。"""
        self.api.enable_dpi_awareness()
        if self.api.dpi_awareness() < 1:
            raise ExecutorUnavailable("进程不是 DPI 感知,坐标会被系统缩放;拒绝开启真实注入")
        self._guard = guard
        self._vscreen = self.api.virtual_screen()
        self._armed = True

    def disarm(self) -> None:
        self._armed = False

    # ---- InputBackend ----
    def position(self) -> tuple[int, int] | None:
        return self.api.cursor_pos()

    def move_to(self, x: int, y: int) -> None:
        self._gate(x, y)
        nx, ny = to_normalized(x, y, self._vscreen)
        self._send(nx, ny, MOVE_ABS)

    def button_down(self) -> None:
        self._gate()
        self._send(0, 0, MOUSEEVENTF_LEFTDOWN)
        self._left_down = True

    def button_up(self) -> None:
        self._gate()
        self._send(0, 0, MOUSEEVENTF_LEFTUP)
        self._left_down = False

    def release_now(self) -> None:
        """只松不按:本后端按下过左键且尚未松开时,绕过安全闸发送一次"松开";否则不发。"""
        if self._left_down:
            self._send(0, 0, MOUSEEVENTF_LEFTUP)
            self._left_down = False

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)

    # ---- 安全闸 ----
    def _gate(self, x: int | None = None, y: int | None = None) -> None:
        if not self._armed:
            raise NotSafeToAct("真实注入未开启")
        if self._guard is None or not self._guard():
            raise NotSafeToAct("前台不是游戏窗口")
        if self.api.key_pressed(self.panic_vk):
            raise PanicStop("急停键按下")
        if x is not None and not self._vscreen.contains(x, y):
            raise NotSafeToAct(f"目标点({x},{y})不在虚拟屏幕内")

    def _send(self, nx: int, ny: int, flags: int) -> None:
        if not self.api.send_mouse(nx, ny, flags):
            raise NotSafeToAct(f"系统拒绝了输入事件(flags=0x{flags:04X})")
        self.sent.append((nx, ny, flags))
```

> 施工更正(2026-11-27):`NullBackend` 最初从 `calls` 日志反推光标位置与按键状态,Task 5 的用例在动作之间清空日志后它就"忘记"光标在哪,4 项失败;改为单独记账状态(与真实后端一致),测试不变。

- [x] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_executor_backend.py -q`
Expected: `10 passed`

---

### Task 5: 移动 / 点击 / 拖拽门面 `mouse.py` 与包导出

**Files:**
- Modify: `hsbot/executor/__init__.py`(补导出)
- Create: `hsbot/executor/mouse.py`
- Test: `tests/test_executor_mouse.py`

**Interfaces:**
- Consumes: Task 2 的 `Timing`、`arc_path`、`line_path`、`move_duration`、`steps_for`、`STRAIGHT_STEPS`;Task 4 的 `InputBackend`、`NullBackend` 等
- Produces: `Mouse(backend, *, timing=None, rng=None, humanize=True)` 的 `move_to(x, y) / click(x, y) / drag(x1, y1, x2, y2)`;包级导出 `Mouse`、`NullBackend`、`SendInputBackend`、`InputBackend`、`NotSafeToAct`、`PanicStop`

- [x] **Step 1: 写失败的测试**

```python
"""mouse:点击 / 拖拽的调用序列(spec 2026-11-27-autoplay-executor §5)。只用 NullBackend。"""
import random

import pytest

from hsbot.executor.backend import NullBackend
from hsbot.executor.mouse import Mouse


class TimedBackend(NullBackend):
    """把等待也记下来,用于断言拟人化时序。"""

    def sleep(self, seconds):
        if seconds > 0:
            self.calls.append(("sleep", round(seconds, 4)))


def make(humanize=False, seed=1, backend=None):
    backend = backend or NullBackend()
    return backend, Mouse(backend, humanize=humanize, rng=random.Random(seed))


def test_first_move_goes_straight_when_position_unknown():
    backend, mouse = make()
    mouse.move_to(10, 10)
    assert backend.calls == [("move", 10, 10)]


def test_move_to_same_spot_emits_nothing():
    backend, mouse = make()
    mouse.move_to(10, 10)
    backend.calls.clear()
    mouse.move_to(10, 10)
    assert backend.calls == []


def test_click_emits_straight_path_then_down_up():
    backend, mouse = make()
    mouse.move_to(10, 10)
    backend.calls.clear()
    mouse.click(100, 200)
    assert backend.calls == [
        ("move", 40, 73), ("move", 70, 137), ("move", 100, 200), ("down",), ("up",),
    ]


def test_drag_picks_up_in_small_steps_then_travels_and_releases():
    backend, mouse = make()
    mouse.move_to(0, 0)
    backend.calls.clear()
    mouse.drag(0, 0, 300, 400)
    assert backend.calls == [
        ("down",),
        ("move", 4, 5), ("move", 8, 11), ("move", 12, 16),       # 拾取:先走 4%
        ("move", 108, 144), ("move", 204, 272), ("move", 300, 400),
        ("up",),
    ]


def test_drag_still_releases_when_backend_fails_midway():
    class Boom(TimedBackend):
        def move_to(self, x, y):
            super().move_to(x, y)
            if (x, y) == (300, 400):
                raise RuntimeError("注入失败")

    backend, mouse = make(backend=Boom())
    mouse.move_to(0, 0)
    with pytest.raises(RuntimeError):
        mouse.drag(0, 0, 300, 400)
    assert backend.calls[-1] == ("up",)
    assert backend.calls.count(("down",)) == 1


def test_humanized_click_holds_between_down_and_up():
    backend = TimedBackend()
    _, mouse = make(humanize=True, backend=backend)
    mouse.move_to(10, 10)
    backend.calls.clear()
    mouse.click(600, 400)
    kinds = [c[0] for c in backend.calls]
    i, j = kinds.index("down"), kinds.index("up")
    assert kinds[i + 1:j] == ["sleep"]
    assert 0.06 <= backend.calls[i + 1][1] <= 0.15          # 按下到松开 60–150ms
    assert kinds[:i].count("move") > 3                       # 弧线轨迹,多于直线 3 步


def test_humanized_drag_sleeps_after_pressing_before_moving():
    backend = TimedBackend()
    _, mouse = make(humanize=True, backend=backend)
    mouse.move_to(0, 0)
    backend.calls.clear()
    mouse.drag(0, 0, 300, 400)
    i = [c[0] for c in backend.calls].index("down")
    assert backend.calls[i + 1] == ("sleep", 0.12)           # 拾取停顿
    assert backend.calls[-1] == ("up",)
```

- [x] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_executor_mouse.py -q`
Expected: FAIL,`ModuleNotFoundError: No module named 'hsbot.executor.mouse'`

- [x] **Step 3: 最小实现**

`hsbot/executor/mouse.py`:

```python
"""Mouse 门面 —— 把"移动 / 点击 / 拖拽"翻译成后端原语序列。

时序与轨迹全部来自 motion(纯函数);本层只做编排,不含任何手写时序常量。
humanize=False 时:直线 3 步、零等待、无随机 —— 测试与回放据此得到确定序列。
"""
from __future__ import annotations

import random

from .backend import InputBackend
from .motion import STRAIGHT_STEPS, Timing, arc_path, line_path, move_duration, steps_for


class Mouse:
    def __init__(self, backend: InputBackend, *, timing: Timing | None = None,
                 rng: random.Random | None = None, humanize: bool = True) -> None:
        self.backend = backend
        self.timing = timing if timing is not None else Timing()
        self.rng = rng if rng is not None else random.Random()
        self.humanize = humanize

    def move_to(self, x: int, y: int) -> None:
        self._travel(x, y)

    def click(self, x: int, y: int) -> None:
        self._travel(x, y)
        self._gap()
        self.backend.button_down()
        self._pause(self._hold())
        self.backend.button_up()

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self._travel(x1, y1)
        self._gap()
        self.backend.button_down()
        try:
            self._pause(self.timing.pickup_s)
            self._pickup(x1, y1, x2, y2)
            self._travel(x2, y2)
            self._pause(self.timing.settle_s)
        finally:
            # 中途出错(失焦 / 急停 / 注入失败)也要松开左键,不能把鼠标留在按住状态
            self.backend.release_now()

    # ---------- 内部 ----------
    def _travel(self, x: int, y: int) -> None:
        start = self.backend.position()
        if start is None:                     # 不知当前位置:无法成轨,直达
            self.backend.move_to(x, y)
            return
        if start == (x, y):
            return
        if self.humanize:
            dist = ((x - start[0]) ** 2 + (y - start[1]) ** 2) ** 0.5
            n = steps_for(move_duration(dist, self.timing), self.timing.step_s)
            pts = arc_path(start[0], start[1], x, y, n_steps=n, rng=self.rng)
            pause = self.timing.step_s
        else:
            pts = line_path(start[0], start[1], x, y, STRAIGHT_STEPS)
            pause = 0.0
        for px, py in pts:
            self.backend.move_to(px, py)
            self._pause(pause)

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
```

`hsbot/executor/__init__.py`(整文件替换):

```python
"""执行层(手)—— 鼠标输入模拟。

设计:docs/superpowers/specs/2026-11-27-autoplay-executor-design.md。
默认不注入:真实注入必须显式 SendInputBackend.arm(guard);测试 / 回放 / 干跑只用 NullBackend。
本包不 import hsbot 其他模块。
"""
from __future__ import annotations

from .backend import InputBackend, NotSafeToAct, NullBackend, PanicStop, SendInputBackend
from .mouse import Mouse

__all__ = ["InputBackend", "Mouse", "NotSafeToAct", "NullBackend", "PanicStop",
           "SendInputBackend"]
```

- [x] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_executor_mouse.py -q`
Expected: `7 passed`

---

### Task 6: 只读诊断命令 `probe`、全量回归、文档回填

**Files:**
- Create: `hsbot/executor/__main__.py`
- Test: `tests/test_executor_cli.py`
- Modify: `docs/superpowers/specs/2026-11-27-autoplay-executor-design.md`(状态行)
- Modify: `docs/PROJECT.md`(目录树)
- Modify: `docs/ARCHITECTURE.md`(§2 职责表)

**Interfaces:**
- Consumes: Task 3 的 `WinApi`、`select_game_window`、`ExecutorUnavailable`
- Produces: `probe(api=None, out=print) -> int`;`main(argv=None) -> int`;退出码 `0` 找到 / `3` 未找到 / `1` 诊断出错 / `2` 用法错误

- [x] **Step 1: 写失败的测试**

```python
"""cli:python -m hsbot.executor probe —— 只读诊断,不发送任何输入。"""
import subprocess
import sys

import pytest

from hsbot.executor.__main__ import main, probe
from hsbot.executor.coords import Rect
from hsbot.executor.win import WindowInfo

win32_only = pytest.mark.skipif(sys.platform != "win32", reason="执行层只支持 Windows")


class FakeApi:
    def __init__(self, windows=()):
        self._windows = list(windows)
        self.sent = []
        self.dpi = 0

    def dpi_awareness(self):
        return self.dpi

    def enable_dpi_awareness(self):
        self.dpi = 2
        return True

    def virtual_screen(self):
        return Rect(0, 0, 2560, 1440)

    def windows(self):
        return list(self._windows)

    def send_mouse(self, nx, ny, flags):
        self.sent.append((nx, ny, flags))
        return True


def lines():
    out = []
    return out, out.append


def test_probe_reports_not_found_and_sends_nothing():
    api = FakeApi()
    out, emit = lines()
    assert probe(api, emit) == 3
    assert any("未找到炉石窗口" in line for line in out)
    assert api.sent == []


def test_probe_reports_game_window_rect():
    game = WindowInfo(hwnd=99, title="Hearthstone", cls="UnityWndClass", pid=4,
                      proc_name="Hearthstone.exe", client=Rect(8, 30, 2560, 1440),
                      is_foreground=True)
    api = FakeApi(windows=[game])
    out, emit = lines()
    assert probe(api, emit) == 0
    assert any("left=8 top=30 2560x1440" in line for line in out)
    assert api.sent == []


def test_main_without_subcommand_shows_usage():
    assert main([]) == 2


@win32_only
def test_real_probe_runs_in_subprocess_without_injection():
    # 真实系统只在独立进程里查(probe 会置位该进程的 DPI 感知,不影响测试进程);
    # 开不开炉石都合法:0 找到 / 3 未找到
    result = subprocess.run(
        [sys.executable, "-m", "hsbot.executor", "probe"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )
    assert result.returncode in (0, 3), result.stderr
    assert "虚拟屏幕" in result.stdout
```

- [x] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_executor_cli.py -q`
Expected: FAIL,`ModuleNotFoundError: No module named 'hsbot.executor.__main__'`

- [x] **Step 3: 最小实现**

```python
"""入口:python -m hsbot.executor probe —— 只读诊断,不发送任何输入。

回答实机验证(E1.5)之前的三个事实:进程 DPI 感知是否已置位、虚拟屏幕多大、炉石窗口在哪。
注意:probe 会置位本进程的 DPI 感知,只应在独立进程里跑(不要在有悬浮窗的进程里调用)。
退出码:0 找到炉石窗口 / 3 未找到 / 1 诊断自身出错 / 2 用法错误。
"""
from __future__ import annotations

import argparse
import sys

EXIT_FOUND, EXIT_ERROR, EXIT_USAGE, EXIT_NOT_FOUND = 0, 1, 2, 3


def probe(api=None, out=print) -> int:
    """跑诊断并返回退出码。api / out 可注入,供测试在不开游戏时验证。"""
    from .win import ExecutorUnavailable, WinApi, select_game_window
    try:
        api = api or WinApi()
    except ExecutorUnavailable as exc:
        print(f"! {exc}", file=sys.stderr)
        return EXIT_ERROR
    before = api.dpi_awareness()
    api.enable_dpi_awareness()
    out(f"DPI 感知: {before} → {api.dpi_awareness()} (0 不感知 / 1 系统级 / 2 每显示器)")
    vs = api.virtual_screen()
    out(f"虚拟屏幕: left={vs.left} top={vs.top} {vs.width}x{vs.height} (物理像素)")
    windows = api.windows()
    game = select_game_window(windows)
    if game is None:
        out(f"未找到炉石窗口(共扫描 {len(windows)} 个可见窗口)")
        for w in windows:
            if w.cls.startswith("Unity"):
                out(f"  候选(未通过判据): hwnd={w.hwnd} 类={w.cls} "
                    f"进程={w.proc_name!r} 标题={w.title!r}")
        return EXIT_NOT_FOUND
    c = game.client
    out(f"炉石窗口: hwnd={game.hwnd} 类={game.cls} 进程={game.proc_name} 标题={game.title!r}")
    out(f"客户区: left={c.left} top={c.top} {c.width}x{c.height} (物理像素)"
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
```

- [x] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_executor_cli.py -q`
Expected: `4 passed`

- [x] **Step 5: 执行层全量 + 仓库全量回归**

Run: `python -m pytest tests/test_executor_coords.py tests/test_executor_motion.py tests/test_executor_win.py tests/test_executor_backend.py tests/test_executor_mouse.py tests/test_executor_cli.py -q`
Expected: `44 passed`

Run: `python -m pytest -q`
Expected: 全部通过;执行层以外若有失败,逐条记录并判断是否既有问题(工作区有他人未提交改动,tkinter 用例有已知抖动,见 `docs/FOLLOWUPS.md` P5)。

- [x] **Step 6: 文档回填**

`docs/superpowers/specs/2026-11-27-autoplay-executor-design.md` 状态行改为:

```markdown
> 状态:总纲 + 第一个子项目(E1 输入层)**已实施**(44 项测试绿),待实机验证(E1.5)与用户审阅;E2 起每个子项目开工前按本总纲另行细化。
```

`docs/PROJECT.md` 目录树中 `render.py / overlay.py / main.py` 一行之后追加:

```text
│  └─ executor/                     # 执行层(手):鼠标输入模拟,默认不注入(2026-11-27, E1)
│     ├─ coords.py / motion.py      # 纯函数:坐标换算 / 轨迹与时序
│     ├─ win.py / backend.py        # ctypes 系统调用 / 带安全闸的输入后端
│     └─ mouse.py / __main__.py     # 移动·点击·拖拽门面 / probe 只读诊断
```

`docs/ARCHITECTURE.md` §2 表格 `watcher.AuditExporter` 一行之后追加:

```markdown
| `hsbot/executor/`(coords / motion / win / backend / mouse) | 鼠标输入模拟:窗口定位、坐标换算、带安全闸的注入后端、移动点击拖拽 | 不截屏识图(E2);不做决策与场景状态机(E3);不 import hsbot 其他模块;默认不注入 |
```

---

## 评审后修复(2026-11-27)

独立评审(对照 spec 与本计划,全程只读,并自行做了真机只读探测与零注入实验)结论为"修完再合"。
以下为逐条处置;每项都先写失败的测试再修。

### 已修

| 评审项 | 处置 | 位置 |
|---|---|---|
| **严重**:`Mouse.click` 没有兜底——按住期间失焦、按急停键、或系统拒绝"松开",左键会一直留在按下状态 | 点击与拖拽统一走 `_press_then`:按下 → 执行 → 无论成败都松开。动作体正常结束而松不开 → 抛错;动作体已抛错而松不开 → 记警告并保留原异常 | `mouse.py` |
| 未感知 DPI 时 `windows()` 悄悄返回逻辑像素,"坐标一律物理像素"没有强制 | `windows()` 在不感知时抛 `ExecutorUnavailable`;`arm(hwnd)` 在 DPI 置位**之后**才读客户区 | `win.py` / `backend.py` |
| 前台校验只是调用方传入的回调,包内无实现;落点只查"在虚拟屏幕内" | `arm(guard)` → `arm(hwnd)`:后端绑定游戏窗口、自己做前台判定,落点限制在游戏客户区内 | `backend.py` |
| 被系统拒绝的"松开"不重试;`disarm()` 不松键 | `release_now()` 返回是否松开成功,被拒时间隔 10 ms 重试共 3 次,仍失败则保持按下状态并返回 False;`disarm()` 先松键;系统拒绝的事件改抛 `InjectionRejected` | `backend.py` |
| 测试缺口 | 补:按住期间失焦仍松开(真实安全闸 + 假系统调用)、拖拽中途失焦、按住期间位置未知、`arc_path` 的边界与 `sign`、真实 `foreground / cursor_pos / monitor_count / client_rect` 只读查询、`probe` 退出码 1、安全网自检、"不 import 其他 hsbot 模块"的 AST 检查 | `tests/` |
| conftest 安全网装得晚(第一个测试开始时才装)、导入失败即不装、自身无测试 | 改为 conftest 导入时即替换;加一条自检用例 | `tests/conftest.py`、`test_executor_win.py` |
| 小项 | 弧线越出允许范围时换侧鼓,两侧都不行退直线;`steps_for` 加上限;急停键码校验(0 非法)、开启时检查急停键是否正被按住、同时看"自上次查询以来被按过"位;最小化窗口不入选;窗口枚举回调里的 `BaseException` 不再被吞;`design_to_physical` 的结果夹在客户区内;`probe` 不再用 `or` 判空、不感知 DPI 时不再标"物理像素"、不写死 `"Unity"`、退出码 1 显式返回;子进程测试钉死 cwd 与 utf-8;删掉未用的 `DESIGN_W`;`sent` 留档加上限 | 各文件 |
| 自查补充(评审没点到,但属同一类问题):安全闸用**开启时缓存**的客户区判断落点,窗口被缩小或移走后,缓存矩形里的点会落到游戏窗口外面 | 每次落点前现读窗口矩形;窗口已不存在直接拒绝。`bounds()`(只供轨迹规避越界)仍是开启时的快照 | `backend.py` |
| 文档漂移 | spec 按最终接口整篇重写:§3 改动范围、§4 接口、§5 流程、§6 不变式、§7 补全常量并更正弧度口径(5%–20% 是控制点偏移,弧顶是其一半)、§8 矩阵、§9 实机验证清单 | spec |

### 顺带做的两处设计收束

- **删除带安全闸的 `button_up`**。松开自己按下的键必须无条件;留一个带闸的"松开"只会诱人误用。
  `InputBackend` 现为 `position / bounds / move_to / button_down / release_now / sleep`。
- **`InputBackend` 新增 `bounds()`**:允许落点的范围由后端告诉门面(真实后端 = 游戏客户区),
  门面据此让弧线不越界。

### 未采纳

- 给 `WinApi.send_mouse` 加令牌或改成私有:执行层里它只有两个调用方(`_send` 与 `release_now`),
  测试进程里已被 conftest 替换;再加令牌不增加安全性。已在代码注释与 spec §6 第 8 条写明。

### 仍然留着的已知点(不阻塞实机验证)

- `bounds()`(供轨迹规避越界用)现读客户区,但仍是"尽力而为":真正的保证在安全闸里。
- 很短的拟人移动会发出重复的轨迹点(无害)。
- 换侧鼓是重新抽样而非镜像,同种子仍可复现(无害)。
- `probe` 不接受自定义窗口判据(诊断命令,判据可配性属 E3;暂不做的 YAGNI 项)。
- 测试安全网只覆盖 `tests/` 目录(本仓库全部测试都在此)。

### 复审后修复(2026-11-27 第二轮评审,测试 69 → 82)

独立复审(同一评审者,零注入实验攻击新结构)确认首轮各项已修、无新的严重问题,另提出三项应修与一批小项。逐条处置:

| 复审项 | 处置 | 位置 |
|---|---|---|
| N1 安全闸丢了虚拟屏幕界:窗口一部分在屏幕外时,屏幕外的点被放行(实验复现 nx=-2561) | 闸内恢复虚拟屏幕检查(窗口内 + 屏幕上两个界都要守) | `backend.py` |
| N2 光标起点在游戏窗口外时,每次移动被确定性拒绝且无法自愈(实验复现) | 起点不在 `bounds` 内 → 直达目标 | `mouse.py` |
| N3 同一后端上并发动作交错执行,把拖拽落到错误终点而不报错(真实线程实验复现) | `Mouse` 加非重入锁,并发第二个动作直接报错;spec §6 写入 E3 线程约定 | `mouse.py` / spec |
| m1 松开自身抛错会盖住原异常 | except 分支里把 `release_now()` 包 try,只记日志 | `mouse.py` |
| m2 按下送达后、记账前被打断 → 后端忘了"按下了" | `button_down` 先置 `_left_down` 再发送,被系统明确拒绝才清零 | `backend.py` |
| m3 正常路径松不开抛基类 `NotSafeToAct` | 改抛 `InjectionRejected`(E3 可按"系统拒绝"分支处理) | `mouse.py` |
| m4 `disarm()` 忽略松开失败 | 松不开留警告 | `backend.py` |
| m5 `arm()` 只查空矩形,声称"没最小化" | 增加 `WinApi.is_minimized`(IsIconic),最小化拒绝开启 | `win.py` / `backend.py` |
| m6 重新 `arm()` 失败保留旧绑定 | `arm()` 抛错即回到未开启(先 `_confirm_armable` 再绑定) | `backend.py` |
| m8 conftest `except ImportError` 放行过宽;自检是行为式(缺安全网时会真发一次 flags=0) | 收窄为 `ModuleNotFoundError`;自检改为结构性断言(`__qualname__`),不再发任何东西;安全网同时替换 `enable_dpi_awareness` | `tests/conftest.py` / `test_executor_win.py` |
| m9 陈旧注释与文档 | `__init__` / `win.py` / `motion.py` 的 `sign` 语义、plan 的 Architecture 行与"会话夹具"措辞、spec 的 MSDN 归因全部更正 | 各处 |
| N4 测试缺口 + 建议 1/3/4/5 | 补:两界用例、arm 参数校验(不碰系统)、重新 arm 失败、按下先记账、`sent` 封顶、枚举回调 `BaseException`、并发拒绝、起点在范围外、`probe` 用法说明、`bounds()` 现读;"send_mouse 调用方"AST 约束;E1.5 清单补光标在窗口外的首移 | `tests/` / spec |
| 未采纳:换侧鼓改为镜像(m7)、`probe` 判据参数 | 前者同种子仍可复现且无害;后者是诊断命令,YAGNI | — |

---

## 自审记录

- **规格覆盖**:spec §1 G1→Task 3(`WinApi.windows` / `select_game_window`);G2→Task 1;G3→Task 2 + Task 5;G4→Task 3(DPI)+ Task 4(安全闸、急停);G5→各任务测试 + Task 3 安全网。§8 测试矩阵逐行对应 Task 1–6 的用例。
- **占位符扫描**:无 TBD / TODO;每个代码步骤均有完整代码。
- **类型一致**:`Rect` 只在 Task 1 定义;`WinApi` 方法名在 Task 3 定义,Task 4 的 `FakeApi`、Task 6 的 `FakeApi` 只实现各自被调用的子集(协议未要求的方法不出现);`release_now` / `position` 在 Task 4 定义、Task 5 消费;退出码常量在 Task 6 定义并与其测试一致。
