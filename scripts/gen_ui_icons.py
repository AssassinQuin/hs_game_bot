"""生成悬浮窗顶栏 PNG 图标资产(hsbot/assets/icons/)。

火石样式 v3(2026-11-29): PIL 矢量绘制, 4x 超采样后 LANCZOS 缩到 24px,
透明底; 重新生成: python scripts/gen_ui_icons.py。图标为原创几何绘制,
随仓库入库(见 .gitignore 无排除)。
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

SIZE = 24          # 输出边长(px)
SS = 4             # 超采样倍数(工作画布 SIZE*SS)
OUT = Path(__file__).resolve().parent.parent / "hsbot" / "assets" / "icons"


def _canvas() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGBA", (SIZE * SS, SIZE * SS), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def _fit(points: list[tuple[float, float]], pad_ratio: float = 0.12
         ) -> list[tuple[float, float]]:
    """点集等比缩放居中到工作画布(留边 pad_ratio)。"""
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    s = min((SIZE * SS * (1 - 2 * pad_ratio)) / w,
            (SIZE * SS * (1 - 2 * pad_ratio)) / h)
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    c = SIZE * SS / 2
    return [((x - cx) * s + c, (y - cy) * s + c) for x, y in points]


def _save(img: Image.Image, name: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    img.resize((SIZE, SIZE), Image.LANCZOS).save(OUT / f"{name}.png")


def gen_hp() -> None:
    """心形(生命): 经典心参数曲线, 红 #ff5f6d。"""
    img, d = _canvas()
    pts = []
    for i in range(240):
        t = 2 * math.pi * i / 240
        x = 16 * math.sin(t) ** 3
        y = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) \
            - math.cos(4 * t)
        pts.append((x, y))
    d.polygon(_fit(pts), fill=(255, 95, 109, 255))
    _save(img, "hp")


def gen_armor() -> None:
    """盾形(护甲): 钢蓝 #8fa8c8, 内缘高光。"""
    img, d = _canvas()
    s = SIZE * SS
    body = [(s * 0.22, s * 0.12), (s * 0.78, s * 0.12), (s * 0.78, s * 0.50),
            (s * 0.50, s * 0.90), (s * 0.22, s * 0.50)]
    d.polygon(body, fill=(143, 168, 200, 255))
    inner = [(s * 0.30, s * 0.20), (s * 0.70, s * 0.20), (s * 0.70, s * 0.48),
             (s * 0.50, s * 0.76), (s * 0.30, s * 0.48)]
    d.polygon(inner, fill=(178, 198, 222, 255))
    _save(img, "armor")


def gen_deck() -> None:
    """牌库(双牌背): 蓝牌叠深底牌, 前牌白描边+菱形花纹。"""
    img, d = _canvas()
    s = SIZE * SS
    d.rounded_rectangle([s * 0.16, s * 0.22, s * 0.62, s * 0.86], radius=int(s * 0.09),
                        fill=(30, 42, 60, 255), outline=(210, 220, 232, 255),
                        width=max(1, s // 34))
    d.rounded_rectangle([s * 0.36, s * 0.12, s * 0.82, s * 0.76], radius=int(s * 0.09),
                        fill=(47, 95, 143, 255), outline=(230, 237, 243, 255),
                        width=max(1, s // 30))
    d.polygon([(s * 0.59, s * 0.26), (s * 0.72, s * 0.44),
               (s * 0.59, s * 0.62), (s * 0.46, s * 0.44)],
              fill=(255, 255, 255, 225))
    _save(img, "deck")


def gen_attack() -> None:
    """交叉剑(场攻, 预留): 灰白双剑+护手+剑首圆钮。"""
    img, d = _canvas()
    s = SIZE * SS
    w = max(3, s // 10)
    d.line([(s * 0.22, s * 0.80), (s * 0.78, s * 0.20)],
           fill=(206, 214, 224, 255), width=w)
    d.line([(s * 0.22, s * 0.20), (s * 0.78, s * 0.80)],
           fill=(206, 214, 224, 255), width=w)
    r = s * 0.055
    for cx, cy in ((s * 0.20, s * 0.82), (s * 0.20, s * 0.18),
                   (s * 0.80, s * 0.18), (s * 0.80, s * 0.82)):
        d.ellipse([cx - r, cy - r, cx + r, cy + r],
                  fill=(150, 160, 176, 255))
    for x0, y0, x1, y1 in ((s * 0.34, s * 0.58, s * 0.46, s * 0.70),
                           (s * 0.54, s * 0.70, s * 0.66, s * 0.58)):
        d.line([(x0, y0), (x1, y1)], fill=(150, 160, 176, 255),
               width=max(2, s // 18))
    _save(img, "attack")


def main() -> int:
    gen_hp()
    gen_armor()
    gen_deck()
    gen_attack()
    made = sorted(p.name for p in OUT.glob("*.png"))
    print(f"图标资产已生成: {OUT}")
    for name in made:
        print(f"  {name} ({(OUT / name).stat().st_size}B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
