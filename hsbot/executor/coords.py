"""坐标换算(纯函数,零依赖)—— 执行层一切坐标都是屏幕物理像素。

三个坐标系:设计坐标(1920×1080 标定基准)→ 客户区物理像素 → SendInput 归一化(0..65535)。
设计见 docs/superpowers/specs/2026-11-27-autoplay-executor-design.md §4。
"""
from __future__ import annotations

from dataclasses import dataclass

ABS_MAX = 65535                  # SendInput 绝对坐标上限(MSDN:归一化到 0..65535)
DESIGN_H = 1080                  # 标定基准高(docs/EXECUTOR_RESEARCH.md §1.3);等比缩放按客户区高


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

    结果夹在客户区内(含最后一个像素):任何设计坐标都落在"允许点击"的范围内,
    与 unit_to_physical 的约定一致。炉石 UI 是否严格等比待实测(E1.5);若不等比,只改本函数一处。"""
    s = client.height / DESIGN_H
    x = min(max(client.left, client.left + round(dx * s)), client.left + client.width - 1)
    y = min(max(client.top, client.top + round(dy * s)), client.top + client.height - 1)
    return x, y
