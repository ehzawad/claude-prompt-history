"""Charts as plain HTML and inline SVG, for a page that allows neither scripts from elsewhere nor style attributes.

Widths are percentages and heights are pixels, so a chart fits a phone without shrinking its
text. A mark tells its value through `data-tip`, which insight.js shows, and every chart has the same
numbers in a table. `what` names one of the things counted. What comes in as text is escaped here,
except where a parameter is called html.
"""
from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from html import escape

from .wording import many

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
LEVELS = 5  # of colour in a map

_PLOT = 150              # height of a column chart, without its dates
_CELL, _PITCH = 13, 16   # height of a square in a map, and from one to the next


# --- Numbers and dates as people read them ---

def compact(value: float) -> str:
    """At most four digits: 9,999 or 12.3K or 4.5M."""
    for size, unit in ((1e9, "B"), (1e6, "M"), (1e4, "K")):
        if value >= size:
            return f"{value / (1e3 if unit == 'K' else size):,.1f}".removesuffix(".0") + unit
    return f"{value:,.0f}"


def share(part: float, whole: float) -> str:
    percent = 100 * part / whole if whole else 0
    return f"{percent:.1f}%" if 0 < percent < 10 else f"{percent:.0f}%"


def duration(milliseconds: float) -> str:
    minutes = round(milliseconds / 60_000)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60:02} min" if minutes < 6000 else f"{round(minutes / 60):,} h"


def long_date(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def _named(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]}, {long_date(day)}"


# --- Time ---

@dataclass(frozen=True)
class Axis:
    """Days, weeks or months in a row, so many that a column stays narrow and so few that it can be seen."""
    unit: str
    starts: tuple[date, ...]

    @classmethod
    def over(cls, first: date, last: date) -> Axis:
        days = (last - first).days + 1
        if days <= 45:
            count = max(days, 28)
            return cls("day", tuple(last - timedelta(back) for back in reversed(range(count))))
        monday = last - timedelta(last.weekday())
        weeks = (monday - (first - timedelta(first.weekday()))).days // 7 + 1
        if weeks <= 60:
            return cls("week", tuple(monday - timedelta(weeks=back) for back in reversed(range(max(weeks, 26)))))
        end = last.year * 12 + last.month - 1
        count = max(end - (first.year * 12 + first.month - 1) + 1, 24)
        return cls("month", tuple(date(month // 12, month % 12 + 1, 1) for month in range(end - count + 1, end + 1)))

    def sums(self, days: Counter[date]) -> list[int]:
        totals = [0] * len(self.starts)
        begin = self.starts[0]
        for day, amount in days.items():
            place = (day.year - begin.year) * 12 + day.month - begin.month if self.unit == "month" \
                else (day - begin).days // (7 if self.unit == "week" else 1)
            totals[place] += amount
        return totals

    def name(self, place: int) -> str:
        start = self.starts[place]
        if self.unit == "month":
            return f"{start:%B %Y}"
        return f"Week of {long_date(start)}" if self.unit == "week" else _named(start)

    def mark(self, place: int) -> str:
        start = self.starts[place]
        return f"{start:%b %Y}" if self.unit == "month" else f"{start.day} {start:%b}"


# --- Charts ---

@dataclass(frozen=True)
class Series:
    name: str
    colour: str  # a class of insight.css
    values: list[int]


def columns(axis: Axis, series: Sequence[Series], what: str) -> str:
    """One column for each stretch of time; several series stand on top of each other."""
    totals = [sum(values) for values in zip(*(one.values for one in series))]
    top = _round_up(max(totals))
    wide = 100 / len(totals)
    marks = []
    for place, total in enumerate(totals):
        base = float(_PLOT)
        for one in series:
            if value := one.values[place]:
                height = max(2.0, _PLOT * value / top)
                # The lowest reaches below the line, where it is cut off square. The others leave a gap.
                foot = 4 if base == _PLOT else -2
                marks.append(f'<rect class="{one.colour}" x="{(place + .15) * wide:.3f}%" y="{base - height:.1f}" '
                             f'width="{.7 * wide:.3f}%" height="{max(1.0, height + foot):.1f}" rx="2"/>')
                base -= height
        if total:
            parts = [f"{one.name}: {one.values[place]:,}" for one in series if one.values[place]]
            said = "\n".join(parts) if len(series) > 1 else ""
            marks.append(_target(place * wide, 0, wide, _PLOT, f"{axis.name(place)}: {many(total, what)}", said))
    lines = "".join(f'<line class="grid" x1="0" x2="100%" y1="{y}" y2="{y}"/>' for y in (.5, _PLOT / 2 + .5))
    step = math.ceil(len(totals) / (4 if axis.unit == "month" else 6))  # so that the dates have room on a phone
    dates = "".join(_label(axis.mark(place), (place + .5) * wide, _PLOT + 18)
                    for place in range((len(totals) - 1) % step, len(totals), step))
    drawing = (f'<svg class="plot" height="{_PLOT}">{lines}{"".join(marks)}</svg>'
               f'<line class="base" x1="0" x2="100%" y1="{_PLOT + .5}" y2="{_PLOT + .5}"/>{dates}')
    ticks = [compact(top), compact(top / 2) if top > 1 else "", "0"]
    rows = [(axis.name(place), *(f"{one.values[place]:,}" for one in series))
            for place, total in enumerate(totals) if total]
    names = [one.name for one in series] if len(series) > 1 else [f"{what.capitalize()}s"]
    key = legend((one.name, one.colour) for one in series) if len(series) > 1 else ""
    return (key + _chart("bars", ticks, drawing, _PLOT + 24, f"{what}s by {axis.unit}")
            + _twin((axis.unit.capitalize(), *names), rows))


def calendar(days: Counter[date], last: date, weeks: int, what: str) -> str:
    """A square for each day of the last weeks, a column for each week."""
    monday = last - timedelta(last.weekday())
    top, wide = max(days.values()), 100 / weeks
    marks, months, begun = [], [], None
    for place in range(weeks):
        week = monday - timedelta(weeks=weeks - 1 - place)
        if week.month != begun and place < weeks - 2 and (week + timedelta(weeks=3)).month == week.month:
            months.append(_label(f"{week:%b}", place * wide, 11, "start"))
            begun = week.month
        for number in range(7):
            day = week + timedelta(number)
            if day <= last:
                marks.append(_cell(place, number, wide, 20, days[day], top, f"{_named(day)}: {many(days[day], what)}"))
    shown = [(_named(day), f"{days[day]:,}") for day in sorted(days) if day > last - timedelta(weeks=weeks)]
    names = [name[:3] if place % 2 == 0 else "" for place, name in enumerate(WEEKDAYS)]
    return (_chart("map below", names, "".join(months + marks), 20 + 7 * _PITCH, f"{what}s on each day")
            + _scale() + _twin(("Day", f"{what.capitalize()}s"), shown))


def hours(counts: Counter[tuple[int, int]], what: str) -> str:
    """A square for each hour of each day of the week."""
    top, wide = max(counts.values()), 100 / 24
    marks = [_cell(hour, day, wide, 0, counts[day, hour], top,
                   f"{WEEKDAYS[day]}, {hour:02}:00 to {hour + 1:02}:00: {many(counts[day, hour], what)}")
             for day in range(7) for hour in range(24)]
    marks += [_label(f"{hour:02}:00", hour * wide, 7 * _PITCH + 14, "start") for hour in (0, 6, 12, 18)]
    rows = [(WEEKDAYS[day], f"{hour:02}:00", f"{counts[day, hour]:,}") for day, hour in sorted(counts)]
    names = [name[:3] for name in WEEKDAYS]
    return (_chart("map", names, "".join(marks), 7 * _PITCH + 20, f"{what}s by day of the week and hour")
            + _scale() + _twin(("Day", "Hour", f"{what.capitalize()}s"), rows))


@dataclass(frozen=True)
class Row:
    name_html: str
    value: float
    said: str           # the value as text
    note: str = ""
    failed: float = 0   # the part of the value that is drawn in red


def ranking(rows: Sequence[Row], shown: int, most: int) -> str:
    """Bars from the largest down: the first `shown` at once, others up to `most` when opened."""
    top = max((row.value for row in rows), default=0) or 1

    def listed(part: Sequence[Row]) -> str:
        return '<ol class="ranking">\n' + "".join(_row(row, top) for row in part) + "</ol>\n"

    more = rows[shown:most]
    if not more:
        return listed(rows)
    rest = f'<p class="quiet">and {len(rows) - most:,} more</p>\n' if len(rows) > most else ""
    return (f'{listed(rows[:shown])}<details class="twin"><summary>{len(more):,} more</summary>\n'
            f"{listed(more)}{rest}</details>\n")


def _row(row: Row, top: float) -> str:
    whole, bad = max(.4, 100 * row.value / top) if row.value else 0, 100 * row.failed / top
    bars = f'<rect class="one" height="10" rx="2" width="{whole:.2f}%"/>'
    if bad >= .2:  # a thinner one cannot be seen, and the note says it as well
        bars += f'<rect class="failed" height="10" rx="2" x="{whole - bad:.2f}%" width="{bad:.2f}%"/>'
    note = f'<small>{escape(row.note)}</small>' if row.note else ""
    return (f'<li><span class="name">{row.name_html}</span><svg class="bar" height="10" aria-hidden="true">{bars}</svg>'
            f'<b>{escape(row.said)}</b>{note}</li>\n')


def table(names: Iterable[str], rows: Iterable[Sequence[str]], colours: Sequence[str] = ()) -> str:
    """The first cell of each row is its name, with a mark in its colour when there are colours."""
    head = "".join(f'<th scope="col">{escape(name)}</th>' for name in names)
    lines = []
    for place, (name, *values) in enumerate(rows):
        lines.append(f'<tr><th scope="row">{_swatch(colours[place]) if colours else ""}{escape(name)}</th>'
                     + "".join(f"<td>{escape(value)}</td>" for value in values) + "</tr>\n")
    return f'<div class="wide"><table><thead><tr>{head}</tr></thead>\n<tbody>\n{"".join(lines)}</tbody></table></div>\n'


def legend(names: Iterable[tuple[str, str]]) -> str:
    return '<ul class="legend">' + "".join(f"<li>{_swatch(colour)}{escape(name)}</li>" for name, colour in names) + "</ul>\n"


# --- Parts of a chart ---

def _chart(kind: str, ticks: Sequence[str], drawing: str, height: int, label: str) -> str:
    side = "".join(f"<span>{tick}</span>" for tick in ticks)
    return (f'<div class="chart {kind}"><div class="ticks" aria-hidden="true">{side}</div>'
            f'<svg height="{height}" role="img" tabindex="0" aria-label="{escape(label.capitalize())}">{drawing}</svg></div>\n')


def _twin(names: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    return f'<details class="twin"><summary>As a table</summary>\n{table(names, rows)}</details>\n'


def _cell(column: int, row: int, wide: float, above: int, value: int, top: int, tip: str) -> str:
    level = math.ceil(LEVELS * math.sqrt(value / top))  # the root keeps ordinary days apart when one day has very many
    y = above + row * _PITCH
    return (f'<rect class="level{level}" x="{(column + .08) * wide:.3f}%" y="{y}" width="{.84 * wide:.3f}%" '
            f'height="{_CELL}" rx="2"/>' + _target(column * wide, y, wide, _PITCH, tip))


def _target(x: float, y: float, wide: float, high: float, tip: str, more: str = "") -> str:
    """What the pointer meets: larger than the mark, and nothing to see."""
    said = f' data-more="{escape(more)}"' if more else ""
    return f'<rect class="target" x="{x:.3f}%" y="{y}" width="{wide:.3f}%" height="{high}" data-tip="{escape(tip)}"{said}/>'


def _label(text: str, x: float, y: float, anchor: str = "middle") -> str:
    # A label in the middle of the first or last column would stick out.
    anchor, x = ("end", 100) if anchor == "middle" and x > 96 else ("start", 0) if anchor == "middle" and x < 4 else (anchor, x)
    return f'<text x="{x:.3f}%" y="{y}" text-anchor="{anchor}">{text}</text>'


def _scale() -> str:
    squares = "".join(_swatch(f"level{level}") for level in range(LEVELS + 1))
    return f'<p class="scale" aria-hidden="true">Less {squares} More</p>\n'


def _swatch(colour: str) -> str:
    return ('<svg class="swatch" width="12" height="12" aria-hidden="true">'
            f'<rect class="{colour}" width="12" height="12" rx="2"/></svg>')


def _round_up(value: int) -> int:
    """The next number that reads well at the top of an axis and whose half does too."""
    size = 10 ** max(0, len(str(value)) - 2)
    return next(step * size for step in (1, 2, 4, 6, 8, 10, 12, 16, 20, 30, 40, 50, 60, 80, 100) if step * size >= value)
