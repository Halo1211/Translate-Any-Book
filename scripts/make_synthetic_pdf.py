"""Build a synthetic 3-page, two-column PDF with a figure, a table and a portal watermark on every page.
Used for real end-to-end tests. All text is original and synthetic (not medical advice)."""
import sys
from pathlib import Path

import pymupdf

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "examples/synthetic/field_guide.pdf")
STAMP = "Downloaded from www.example-library-portal.org"
LEFT = [
    ("Chapter 1. Safe Water at Home", 15),
    ("Clean drinking water prevents many common illnesses. Boil water for at least 1 minute before drinking. "
     "At altitudes above 2000 m, boil it for 3 minutes instead.", 10),
    ("Do not store boiled water in open containers. Keep it covered and use it within 24 hours. Containers must be "
     "washed with soap before every refill, because a dirty container can contaminate water that was already safe "
     "to drink and the", 10),
]
RIGHT = [
    ("benefit of boiling is then lost completely.", 10),
    ("Chlorine tablets are an alternative when fuel is scarce. Use 1 tablet for every 20 litres and wait 30 "
     "minutes before drinking. Never use more tablets than the label allows.", 10),
]
P2 = [
    ("Chapter 2. Storing Food", 15),
    ("Cooked food should be eaten within 2 hours or cooled quickly. A refrigerator should stay below 5 °C. "
     "Do not refreeze food that has fully thawed.", 10),
]


def column(page, x, y, items, width=250):
    for text, size in items:
        rect = pymupdf.Rect(x, y, x + width, y + 400)
        h = page.insert_textbox(rect, text, fontsize=size, fontname="helv")
        used = 400 - h if h >= 0 else 400
        y += used + 8
    return y


def stamp(page):
    page.insert_text((180, 820), STAMP, fontsize=7, fontname="helv")


doc = pymupdf.open()
p = doc.new_page(width=595, height=842)
column(p, 40, 50, LEFT)
column(p, 310, 50, RIGHT)
pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 160, 100), False)
pix.clear_with(200)
for x in range(20, 140):
    for y in range(40, 60):
        pix.set_pixel(x, y, (30, 90, 200))
p.insert_image(pymupdf.Rect(330, 260, 530, 385), pixmap=pix)
p.insert_textbox(pymupdf.Rect(310, 392, 560, 430), "Figure 1. Steps for boiling water safely.", fontsize=9,
                 fontname="helv")
stamp(p)
p = doc.new_page(width=595, height=842)
y = column(p, 40, 50, P2, width=500)
rows = ["Food | Safe storage time | Temperature", "Cooked rice | 1 day | below 5 °C", "Fresh milk | 2 days | below 5 °C"]
for i, r in enumerate(rows):
    p.insert_text((50, y + 20 + i * 16), r.replace(" | ", "      "), fontsize=10, fontname="helv")
stamp(p)
p = doc.new_page(width=595, height=842)
column(p, 40, 50, [("Chapter 3. Records", 15),
                   ("Write down the date and what was stored. Records must be kept for at least 6 months.", 10)],
       width=500)
stamp(p)
OUT.parent.mkdir(parents=True, exist_ok=True)
doc.save(OUT)
print(OUT)
