"""An answer's chart as a picture, for places that cannot draw one themselves (Slack). Teams draws its own.

The colours are the site's own series colours, in the same order, so a service has the same colour here as in CostLens.
The axis shows positions only: every amount a person reads is in the message's text, as the engine wrote it.
"""
from __future__ import annotations

import io
from decimal import Decimal

SERIES = ("#3d5af1", "#f47230", "#b03fc4", "#f2a600", "#1fa3c9")  # --c1 to --c5 in web/design.css
INK, SOFT, LINE, PAPER = "#14163a", "#6b6e8a", "#dfe0ec", "#ffffff"
WIDTH, HEIGHT = 1200, 630
LEFT, RIGHT, TOP, BOTTOM = 96, 40, 112, 64


def _ticks(top_cents: int) -> list[int]:
    """Four or five round steps from zero to at least the largest value, in cents."""
    if top_cents <= 0:
        return [0, 100]
    rough = top_cents / 4
    size = 10 ** (len(str(int(rough))) - 1)
    step = next(m * size for m in (1, 2, 5, 10) if m * size >= rough)
    return [step * i for i in range(0, -(-top_cents // step) + 1)]


def _label(cents: int) -> str:
    units = Decimal(cents) / 100
    for limit, letter in ((1_000_000, "M"), (1_000, "k")):
        if units >= limit:
            return f"{(units / limit).normalize():f}{letter}"
    return f"{units.normalize():f}" if units != units.to_integral() else str(int(units))


def png(chart: dict | None) -> bytes | None:
    """The chart of an answer (chat/answer.py) as a PNG, or None when there is nothing to draw or no drawing library."""
    if not chart or not chart.get("series") or not chart.get("x"):
        return None
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    image = Image.new("RGB", (WIDTH, HEIGHT), PAPER)
    draw = ImageDraw.Draw(image)
    font = lambda size: ImageFont.load_default(size=size)  # noqa: E731
    draw.text((LEFT - 56, 28), str(chart.get("title") or "")[:70], fill=INK, font=font(30))
    series, xs = chart["series"][:len(SERIES)], chart["x"]
    ticks = _ticks(max([c for s in series for c in s["cents"]] + [0]))
    x0, x1, y0, y1 = LEFT, WIDTH - RIGHT, HEIGHT - BOTTOM, TOP
    height = lambda cents: y0 - (y0 - y1) * max(cents, 0) / ticks[-1]  # noqa: E731
    for tick in ticks:
        y = height(tick)
        draw.line([(x0, y), (x1, y)], fill=LINE, width=1)
        draw.text((x0 - 12, y), _label(tick), fill=SOFT, font=font(20), anchor="rm")
    if chart["kind"] == "line":
        step = (x1 - x0) / max(len(xs) - 1, 1)
        at = lambda i: x0 + step * i  # noqa: E731
        offset = LEFT - 56
        for colour, one in zip(SERIES, series):  # the legend: a colour and a name, so a line is never told apart by colour alone
            draw.rectangle([offset, 76, offset + 16, 92], fill=colour)
            name = str(one["name"])[:28]
            draw.text((offset + 24, 84), name, fill=INK, font=font(20), anchor="lm")
            offset += 24 + int(draw.textlength(name, font=font(20))) + 28
        for colour, one in zip(SERIES, series):
            points = [(at(i), height(c)) for i, c in enumerate(one["cents"][:len(xs)])]
            if len(points) > 1:
                draw.line(points, fill=colour, width=4, joint="curve")
            for x, y in points[-1:]:
                draw.ellipse([x - 6, y - 6, x + 6, y + 6], fill=colour, outline=PAPER, width=2)
        every = max(1, -(-len(xs) // 8))
        for i, name in enumerate(xs):
            if i % every == 0 or i == len(xs) - 1 and i % every > every // 2:
                draw.text((at(i), y0 + 14), str(name)[-5:], fill=SOFT, font=font(20), anchor="mt")
    else:
        values = series[0]["cents"][:len(xs)]
        slot = (x1 - x0) / len(values)
        bar = min(slot * 0.6, 120)
        for i, (name, cents) in enumerate(zip(xs, values)):
            middle = x0 + slot * (i + 0.5)
            if cents > 0:
                draw.rounded_rectangle([middle - bar / 2, height(cents), middle + bar / 2, y0], radius=4, fill=SERIES[0], corners=(True, True, False, False))
            draw.text((middle, y0 + 14), str(name)[:int(slot // 12) or 1], fill=SOFT, font=font(20), anchor="mt")
    draw.line([(x0, y0), (x1, y0)], fill=SOFT, width=1)
    held = io.BytesIO()
    image.save(held, "PNG", optimize=True)
    return held.getvalue()
