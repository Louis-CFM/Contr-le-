#!/usr/bin/env python3
"""Menu bar icon — two overlapping document pages, outline style, fold top-left."""
from PIL import Image, ImageDraw

SIZE = 44
img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

BLACK = (0, 0, 0, 255)
CLEAR = (0, 0, 0, 0)
SW    = 3   # stroke width
R     = 4   # corner radius
FOLD  = 9   # fold notch size

# ── Back page (outline) ───────────────────────────────────────────────────────
bx1, by1, bx2, by2 = 13, 10, 42, 42
d.rounded_rectangle([bx1, by1, bx2, by2], radius=R, fill=BLACK)
d.rounded_rectangle([bx1+SW, by1+SW, bx2-SW, by2-SW], radius=max(1, R-SW), fill=CLEAR)

# ── Front page (outline + fold top-left) ─────────────────────────────────────
fx1, fy1, fx2, fy2 = 2, 2, 31, 36
d.rounded_rectangle([fx1, fy1, fx2, fy2], radius=R, fill=BLACK)
d.rounded_rectangle([fx1+SW, fy1+SW, fx2-SW, fy2-SW], radius=max(1, R-SW), fill=CLEAR)

# Clear top-left corner for fold
d.polygon([(fx1, fy1), (fx1+FOLD, fy1), (fx1, fy1+FOLD)], fill=CLEAR)
# Fold crease line
d.line([(fx1, fy1+FOLD), (fx1+FOLD, fy1)], fill=BLACK, width=SW)

# ── Lines on front page ───────────────────────────────────────────────────────
line_x1 = fx1 + SW + 3
line_x2 = fx2 - SW - 3
for y in [16, 22, 28]:
    d.rounded_rectangle([line_x1, y, line_x2, y + SW], radius=1, fill=BLACK)

# ── Lines on back page (right portion, not covered by front) ─────────────────
back_line_x1 = fx2 + 2
back_line_x2 = bx2 - SW - 2
for y in [22, 28, 34]:
    d.rounded_rectangle([back_line_x1, y, back_line_x2, y + SW], radius=1, fill=BLACK)

img.save("icon.png")
print("icon.png created")
