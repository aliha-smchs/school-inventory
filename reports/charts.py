"""
Server-side SVG chart geometry (no JavaScript chart library, works offline).

Colours were checked with the dataviz palette validator against the card surface
(#101a2e, dark): the two bar series pass lightness, chroma, colour-blind and
normal-vision separation; the donut uses the validated categorical order.
"""

import math

from django.utils.formats import date_format
from django.utils.html import format_html

SERIES = {"added": "#2254cd", "lent": "#5394eb"}
CATEGORICAL = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181"]
OTHER = "#5b6b8c"


def nice_ticks(maximum, count=4):
    """Round axis ticks: 0, step, 2·step … covering ``maximum``."""
    if maximum <= 0:
        return [0, 1]
    raw = maximum / count
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 5, 10) if m * magnitude >= raw)
    step = max(1, int(step)) if step >= 1 else step
    top = math.ceil(maximum / step) * step
    return [round(i * step, 6) for i in range(int(round(top / step)) + 1)]


def _column(x, y, w, h, r=4):
    """Bar path with rounded data-end (top) and square baseline."""
    if h <= 0:
        return ""
    r = min(r, w / 2, h)
    return (
        f"M{x:.1f},{y + h:.1f}V{y + r:.1f}Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f}"
        f"H{x + w - r:.1f}Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f}V{y + h:.1f}Z"
    )


def activity_bars(rows, width=640, height=250):
    """Grouped columns: items added vs loans per month."""
    left, right, top, bottom = 34, 6, 10, 26
    plot_w, plot_h = width - left - right, height - top - bottom
    ticks = nice_ticks(max([max(r["added"], r["lent"]) for r in rows] + [0]))
    top_value = ticks[-1] or 1
    band = plot_w / max(len(rows), 1)
    bar_w = min(14.0, (band - 10) / 2)
    gap = 2
    groups = []
    for i, row in enumerate(rows):
        cx = left + band * i + band / 2
        bars = []
        for j, key in enumerate(("added", "lent")):
            value = row[key]
            h = plot_h * value / top_value
            x = cx - bar_w - gap / 2 + j * (bar_w + gap)
            bars.append({"path": _column(x, top + plot_h - h, bar_w, h), "color": SERIES[key]})
        month = date_format(row["month"], "M Y")
        groups.append(
            {
                "bars": bars,
                "label": date_format(row["month"], "M"),
                "label_x": cx,
                "hit_x": left + band * i,
                "tip": format_html(
                    '<b>{}</b><br><span class="swatch" style="background:{}"></span>Items added: <b>{}</b>'
                    '<br><span class="swatch" style="background:{}"></span>Loans: <b>{}</b>',
                    month,
                    SERIES["added"],
                    row["added"],
                    SERIES["lent"],
                    row["lent"],
                ),
                "month": month,
                "added": row["added"],
                "lent": row["lent"],
            }
        )
    grid = [{"y": top + plot_h - plot_h * t / top_value, "label": f"{t:g}"} for t in ticks]
    return {
        "width": width,
        "height": height,
        "left": left,
        "right": width - right,
        "baseline": top + plot_h,
        "plot_top": top,
        "plot_h": plot_h,
        "band": band,
        "groups": groups,
        "grid": grid,
        "series": SERIES,
    }


def donut(dist, r=46, stroke=16):
    """Donut segments on a pathLength=100 circle, with a small surface gap between slices."""
    total = dist["total"] or 1
    gap = 0.8 if len(dist["slices"]) > 1 else 0
    offset = 0.0
    slices = []
    for i, s in enumerate(dist["slices"]):
        color = OTHER if s.get("other") else CATEGORICAL[i % len(CATEGORICAL)]
        share = 100 * s["count"] / total
        length = max(share - gap, 0.01)
        slices.append(
            {
                **s,
                "color": color,
                "pct": round(share),
                "dash": f"{length:.2f} {100 - length:.2f}",
                "offset": f"{-offset:.2f}",
                "tip": format_html(
                    '<span class="swatch" style="background:{}"></span><b>{}</b><br>{} items · {}%',
                    color,
                    s["label"],
                    s["count"],
                    round(share),
                ),
            }
        )
        offset += share
    return {**dist, "slices": slices, "r": r, "stroke": stroke}
