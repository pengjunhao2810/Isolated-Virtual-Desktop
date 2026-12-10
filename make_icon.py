# -*- coding: utf-8 -*-
"""生成隔离虚拟桌面复刻件的启动图标（多尺寸 ICO）。

设计：深色圆角窗口（宿主应用暗色 UI）+ 右下蓝色高亮画面块（隔离桌面）+ 蓝白光标箭头。
"""
import os
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'pip_replica.ico')
BG = (12, 12, 12)          # 宿主暗色底 #0C0C0C
BLUE = (43, 120, 228)      # 主题蓝
CURSOR = (235, 240, 250)   # 蓝白光标
SS = 4                     # 超采样


def draw(size):
    s = size * SS
    im = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    pad = int(s * 0.06)
    # 圆角暗色窗口
    d.rounded_rectangle([pad, pad, s - pad, s - pad],
                        radius=int(s * 0.18), fill=BG + (255,))
    # 右下「隔离桌面」画面块
    bx0, by0 = int(s * 0.40), int(s * 0.44)
    d.rounded_rectangle([bx0, by0, s - pad, s - pad],
                        radius=int(s * 0.08), fill=BLUE + (255,))
    # 画面块里画桌面图标点
    for i in range(3):
        x = bx0 + int(s * (0.10 + 0.20 * i))
        d.ellipse([x, by0 + int(s * 0.12), x + int(s * 0.08),
                   by0 + int(s * 0.20)], fill=(235, 245, 255, 255))
    # 蓝白光标箭头（左上区域）
    ax, ay = int(s * 0.20), int(s * 0.16)
    k = s / 256.0
    arrow = [(0, 0), (0, 118), (30, 92), (52, 140), (66, 132), (45, 86), (82, 84)]
    pts = [(ax + int(x * k * 1.5), ay + int(y * k * 1.5)) for x, y in arrow]
    d.polygon(pts, fill=CURSOR + (255,))
    d.line(pts + [pts[0]], fill=(20, 60, 130, 255), width=max(1, SS))
    im = im.resize((size, size), Image.LANCZOS)
    return im


def main():
    sizes = [16, 24, 32, 48, 64, 128, 256]
    imgs = [draw(sz) for sz in sizes]
    imgs[-1].save(OUT, format='ICO', sizes=[(s, s) for s in sizes])
    print('icon ->', OUT, os.path.getsize(OUT), 'bytes')
    # 预览图
    preview = Image.new('RGBA', (256 + 64 + 32 + 16 + 12, 256 + 8), (40, 40, 46, 255))
    x = 4
    for sz in (256, 64, 32, 16):
        preview.paste(draw(sz), (x, 4), draw(sz))
        x += sz + 4
    png = os.path.join(HERE, 'pip_replica_preview.png')
    preview.save(png)
    print('preview ->', png)


if __name__ == '__main__':
    main()
