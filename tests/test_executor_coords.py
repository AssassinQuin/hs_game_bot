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


def test_design_to_physical_scales_and_stays_inside_client():
    assert design_to_physical(960, 540, FULL) == (1280, 720)
    small = Rect(100, 50, 1280, 720)
    assert design_to_physical(1920, 1080, small) == (1379, 769)   # 右下角 = 最后一个像素
    assert design_to_physical(5000, 5000, FULL) == (2559, 1439)   # 越界的设计坐标被夹回客户区
