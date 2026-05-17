#!/usr/bin/env python3
"""Tray icon for Windows - two overlapping pages, white outline (visible on dark tray)."""
from PIL import Image, ImageDraw

SIZE  = 64
img   = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
d     = ImageDraw.Draw(img)

WHITE = (255, 255, 255, 255)
CLEAR = (0, 0, 0, 0)
SW    = 4
R     = 6
FOLD  = 13

bx1, by1, bx2, by2 = 19, 15, 61, 61
d.rounded_rectangle([bx1, by1, bx2, by2], radius=R, fill=WHITE)
d.rounded_rectangle([bx1+SW, by1+SW, bx2-SW, by2-SW], radius=max(1, R-SW), fill=CLEAR)

fx1, fy1, fx2, fy2 = 3, 3, 45, 53
d.rounded_rectangle([fx1, fy1, fx2, fy2], radius=R, fill=WHITE)
d.rounded_rectangle([fx1+SW, fy1+SW, fx2-SW, fy2-SW], radius=max(1, R-SW), fill=CLEAR)

d.polygon([(fx1, fy1), (fx1+FOLD, fy1), (fx1, fy1+FOLD)], fill=CLEAR)
d.line([(fx1, fy1+FOLD), (fx1+FOLD, fy1)], fill=WHITE, width=SW)

line_x1 = fx1 + SW + 4
line_x2 = fx2 - SW - 4
for y in [23, 32, 41]:
    d.rounded_rectangle([line_x1, y, line_x2, y + SW], radius=1, fill=WHITE)

back_line_x1 = fx2 + 3
back_line_x2 = bx2 - SW - 3
for y in [32, 41, 50]:
    d.rounded_rectangle([back_line_x1, y, back_line_x2, y + SW], radius=1, fill=WHITE)

img.save("icon_win.png")
print("icon_win.png created")
