"""
Build static/vendor/fonts/dirham-sign.woff2: a one-glyph web font for the UAE dirham sign (U+20C3).

The sign is too new for system fonts and Inter, so browsers would show an empty box.
app.css adds this file to the "Inter Variable" family with unicode-range U+20C3,
so the sign renders wherever the app's text does.

The outline is our own drawing of the Central Bank of the UAE design: a bold Latin D
with two horizontal bars (curved ends, inspired by the flag) running through it.

Run from the project root:
    uv run --no-project --with fonttools --with brotli python scripts/build_dirham_font.py
"""

from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen

OUT = Path(__file__).resolve().parent.parent / "static" / "vendor" / "fonts" / "dirham-sign.woff2"

UPM = 1000
CAP = 700  # height of the D, close to Inter's cap height
# The drawing below is in a 0..611 x 197..730 grid (y grows downwards).
SCALE = CAP / (730 - 197)
LSB, RSB = 40, 70  # a little more room on the right, before the amount
ADVANCE = round(LSB + (633 - 22) * SCALE + RSB)


def draw(pen):
    """The sign in drawing coordinates; the TransformPen flips it into font units."""
    # Letter D, outer edge (clockwise on screen)
    pen.moveTo((75, 197))
    pen.lineTo((270, 197))
    pen.curveTo((430, 197), (555, 300), (555, 465))
    pen.curveTo((555, 630), (430, 730), (270, 730))
    pen.lineTo((75, 730))
    pen.curveTo((92, 715), (100, 690), (100, 640))  # flared foot
    pen.lineTo((100, 290))
    pen.curveTo((100, 240), (92, 212), (75, 197))  # flared head
    pen.closePath()

    # Counter of the D (opposite direction, so it is a hole)
    pen.moveTo((180, 225))
    pen.lineTo((180, 705))
    pen.lineTo((280, 705))
    pen.curveTo((400, 705), (462, 610), (462, 465))
    pen.curveTo((462, 320), (400, 225), (280, 225))
    pen.closePath()

    # Two bars, each flicking up on the left and hooking down on the right.
    # They are drawn in the same direction as the outer edge, so they fill the counter too.
    for dy in (0, 108):
        pen.moveTo((24, 368 + dy))
        pen.curveTo((45, 378 + dy), (75, 384 + dy), (110, 384 + dy))
        pen.lineTo((540, 384 + dy))
        pen.curveTo((590, 384 + dy), (626, 412 + dy), (633, 452 + dy))
        pen.curveTo((612, 441 + dy), (585, 437 + dy), (552, 437 + dy))
        pen.lineTo((60, 437 + dy))
        pen.curveTo((38, 437 + dy), (24, 410 + dy), (24, 368 + dy))
        pen.closePath()


def font_transform():
    # x' = (x - 22) * SCALE + LSB ; y' = (730 - y) * SCALE
    return (SCALE, 0, 0, -SCALE, LSB - 22 * SCALE, 730 * SCALE)


def build():
    tt_pen = TTGlyphPen(None)
    draw(TransformPen(Cu2QuPen(tt_pen, max_err=1.0, reverse_direction=True), font_transform()))
    glyph = tt_pen.glyph()
    notdef = TTGlyphPen(None).glyph()

    fb = FontBuilder(UPM, isTTF=True)
    fb.setupGlyphOrder([".notdef", "dirham"])
    fb.setupCharacterMap({0x20C3: "dirham"})
    fb.setupGlyf({".notdef": notdef, "dirham": glyph})
    metrics = {".notdef": (500, 0)}
    glyph.recalcBounds(fb.font["glyf"])
    metrics["dirham"] = (ADVANCE, glyph.xMin)
    fb.setupHorizontalMetrics(metrics)
    fb.setupHorizontalHeader(ascent=950, descent=-250)
    fb.setupNameTable({"familyName": "Dirham Sign", "styleName": "Regular"})
    fb.setupOS2(sTypoAscender=950, sTypoDescender=-250, usWinAscent=950, usWinDescent=250, sCapHeight=CAP)
    fb.setupPost()
    fb.font.flavor = "woff2"
    fb.save(OUT)
    return glyph


def preview_svg():
    """SVG of the glyph in font units (y up), handy for checking the drawing."""
    pen = SVGPathPen(None)
    draw(TransformPen(pen, font_transform()))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -760 {ADVANCE} 820">'
        f'<g transform="scale(1,-1)"><path d="{pen.getCommands()}"/></g></svg>'
    )


if __name__ == "__main__":
    build()
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes, advance {ADVANCE})")
