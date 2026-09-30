"""Label sheet presets. Dimensions in millimetres; applied as CSS variables in labels/sheet.html."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Preset:
    key: str
    name: str
    page_width: float
    page_height: float
    columns: int
    rows: int
    label_width: float
    label_height: float
    margin_top: float
    margin_left: float
    gap_x: float
    gap_y: float

    @property
    def per_page(self):
        return self.columns * self.rows

    @property
    def roll(self):
        return self.rows == 1 and self.columns == 1


PRESETS = {
    p.key: p
    for p in [
        Preset(
            "avery5160",
            "Avery 5160 / 8160 — Letter, 30 per sheet (66.7 × 25.4 mm)",
            215.9,
            279.4,
            3,
            10,
            66.7,
            25.4,
            12.7,
            4.8,
            3.2,
            0,
        ),
        Preset(
            "l7160",
            "Avery L7160 — A4, 21 per sheet (63.5 × 38.1 mm)",
            210,
            297,
            3,
            7,
            63.5,
            38.1,
            15.1,
            7.2,
            2.5,
            0,
        ),
        Preset(
            "l7651",
            "Avery L7651 — A4, 65 per sheet (38.1 × 21.2 mm, tag + QR only)",
            210,
            297,
            5,
            13,
            38.1,
            21.2,
            10.7,
            4.7,
            2.5,
            0,
        ),
        Preset(
            "brother62", "Brother QL, 62 mm continuous roll (62 × 29 mm)", 62, 29, 1, 1, 62, 29, 0, 0, 0, 0
        ),
    ]
}
DEFAULT_PRESET = "l7160"


def pages(items, preset, skip=0):
    """Split items into pages of cells; the first ``skip`` cells stay blank (partly used sheets)."""
    cells = [None] * (skip if not preset.roll else 0) + list(items)
    size = preset.per_page
    if not preset.roll and len(cells) % size:
        cells += [None] * (size - len(cells) % size)  # draw the whole last sheet
    return [cells[i : i + size] for i in range(0, len(cells), size)] or [[]]
