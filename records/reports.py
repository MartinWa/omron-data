import calendar
import math
from collections import deque
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Min
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy, ngettext

from .models import (
    EVENING_HOURS,
    LOW_DIASTOLIC,
    LOW_SYSTOLIC,
    METRICS,
    MORNING_HOURS,
    PANEL,
    REFERENCE_BANDS,
    ImportRun,
    Measurement,
)
from .templatetags.formatting import axis_unit, num

MAX_BARS = 7
CHART_WIDTH = 720
CHART_HEIGHT = 240
TALL_CHART_HEIGHT = 380
CHART_LEFT = 54
CHART_RIGHT = 14
CHART_TOP = 14
CHART_BOTTOM = 34
MONTH_ABBR = (
    gettext_lazy("Jan"),
    gettext_lazy("Feb"),
    gettext_lazy("Mar"),
    gettext_lazy("Apr"),
    gettext_lazy("May"),
    gettext_lazy("Jun"),
    gettext_lazy("Jul"),
    gettext_lazy("Aug"),
    gettext_lazy("Sep"),
    gettext_lazy("Oct"),
    gettext_lazy("Nov"),
    gettext_lazy("Dec"),
)


def nice_max(value):
    if value is None or not math.isfinite(float(value)) or value <= 0:
        return 1.0
    exponent = math.floor(math.log10(value))
    for multiplier in (1, 2, 4, 5, 10):
        candidate = multiplier * (10**exponent)
        if candidate >= value:
            return float(candidate)
    return float(10 ** (exponent + 1))


def nice_step(raw, integer=False):
    if raw is None or not math.isfinite(float(raw)) or raw <= 0:
        return 1.0
    exponent = math.floor(math.log10(raw))
    for multiplier in (1, 2, 2.5, 5, 10):
        if integer and multiplier == 2.5 and exponent < 1:
            continue
        candidate = multiplier * (10**exponent)
        if integer and candidate < 1:
            continue
        if candidate >= raw:
            return float(candidate)
    return max(1.0, float(10 ** (exponent + 1))) if integer else float(10 ** (exponent + 1))


def nice_domain(lo, hi, integer=False):
    lo = float(lo)
    hi = float(hi)
    if not math.isfinite(lo):
        lo = 0.0
    if not math.isfinite(hi):
        hi = 1.0
    if hi < lo:
        lo, hi = hi, lo
    if hi == lo:
        span = max(abs(hi) * 0.1, 1.0)
        lo, hi = lo - span / 2, hi + span / 2
    step = nice_step((hi - lo) / 4, integer=integer)
    dmin = round(math.floor(lo / step + 1e-9) * step, 9)
    dmax = round(math.ceil(hi / step - 1e-9) * step, 9)
    steps = round((dmax - dmin) / step)
    if steps % 2:
        dmax = round(dmax + step, 9)
        steps += 1
    if steps < 2:
        dmax = round(dmin + 2 * step, 9)
        steps = 2
    return dmin, dmax, step


def _round_coord(value):
    if value is None or not math.isfinite(float(value)):
        return 0.0
    return round(float(value), 2)


def _tick_label(value, unit):
    return f"{num(round(value, 2))}{axis_unit(unit)}"


def axis_ticks(maximum, unit=""):
    return [
        {"value": 0, "label": _tick_label(0, unit)},
        {"value": maximum / 2, "label": _tick_label(maximum / 2, unit)},
        {"value": maximum, "label": _tick_label(maximum, unit)},
    ]


def _even_top(maximum):
    return max(2.0, 2 * math.ceil(maximum / 2))


def _short_date(value):
    return f"{value.day} {MONTH_ABBR[value.month - 1]} {value.year}"


def _shift_months(value, months):
    index = value.month - 1 + months
    year = value.year + index // 12
    month = index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _days_before(value, days):
    try:
        return value - timedelta(days=days)
    except OverflowError:
        return date.min


def _bucket_start(value, bucket):
    if bucket == "week":
        return _days_before(value, value.weekday())
    return value.replace(day=1)


def _bucket_end(current, bucket):
    if bucket == "week":
        return current + timedelta(days=6)
    return _shift_months(current, 1) - timedelta(days=1)


def _iter_buckets(start, end, bucket):
    current = _bucket_start(start, bucket)
    final = _bucket_start(end, bucket)
    while current <= final:
        yield current
        if current == final:
            return
        if bucket == "week":
            current += timedelta(days=7)
        else:
            current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)


def _bucket_count(start, end, bucket):
    first = _bucket_start(start, bucket)
    last = _bucket_start(end, bucket)
    if bucket == "week":
        return (last - first).days // 7 + 1
    return (last.year * 12 + last.month) - (first.year * 12 + first.month) + 1


def partial_buckets(start, end, bucket, today=None):
    label = bucket
    reference = end if today is None else today
    info = {}
    for current in _iter_buckets(start, end, bucket):
        final = _bucket_end(current, bucket)
        clipped_start = max(current, start)
        clipped_end = min(final, end)
        days = max(0, (clipped_end - clipped_start).days + 1)
        total = (final - current).days + 1
        in_progress = final > end >= current and end == reference
        partial = in_progress
        if in_progress:
            note = gettext("in progress")
        elif days < total:
            note = gettext("partial %(label)s, %(days)s of %(total)s days") % {
                "label": label,
                "days": days,
                "total": total,
            }
        else:
            note = ""
        info[current] = {
            "partial": partial,
            "in_progress": in_progress,
            "days": days,
            "total": total,
            "note": note,
        }
    return info


def _full_bucket_label(value, bucket):
    if bucket == "day":
        return _short_date(value)
    if bucket == "week":
        return gettext("Week of %(day)s %(month)s %(year)s") % {
            "day": value.day,
            "month": MONTH_ABBR[value.month - 1],
            "year": value.year,
        }
    if bucket == "month":
        return f"{MONTH_ABBR[value.month - 1]} {value.year}"
    return str(value.year)


def _tick_bucket_label(value, bucket, multi_year):
    if bucket in {"day", "week"}:
        label = f"{value.day} {MONTH_ABBR[value.month - 1]}"
        if multi_year and value.month == 1:
            label = f"{label} {value.year}"
        return label
    if bucket == "month":
        if multi_year and value.month == 1:
            return str(value.year)
        return MONTH_ABBR[value.month - 1]
    return str(value.year)


def thin_indexes(count, maximum=MAX_BARS):
    if count <= maximum:
        return list(range(count))
    indexes = []
    for step in range(maximum):
        index = round(step * (count - 1) / (maximum - 1))
        if index not in indexes:
            indexes.append(index)
    return indexes


def _plot_frame(height=None):
    height = CHART_HEIGHT if height is None else height
    plot_width = CHART_WIDTH - CHART_LEFT - CHART_RIGHT
    plot_height = height - CHART_TOP - CHART_BOTTOM
    return plot_width, plot_height


def bar_chart(
    points,
    *,
    unit="",
    bucket="week",
    multi_year=False,
    value_text=None,
    aria_label="",
    height=None,
    label_of=None,
):
    frame_height = CHART_HEIGHT if height is None else height
    plot_width, plot_height = _plot_frame(frame_height)
    values = [point["value"] for point in points]
    maximum = nice_max(max(values, default=0))
    empty = maximum <= 1.0 and all(value == 0 for value in values)
    maximum = _even_top(maximum)
    ticks = axis_ticks(maximum, unit)
    count = len(points)
    slot = plot_width / count if count else plot_width
    bar_width = max(1.0, slot * 0.62)
    bars = []
    for index, point in enumerate(points):
        value = point["value"]
        height = plot_height * (value / maximum) if maximum else 0
        x = CHART_LEFT + slot * index + (slot - bar_width) / 2
        y = CHART_TOP + plot_height - height
        label = label_of(point) if label_of else _full_bucket_label(point["date"], bucket)
        text = value_text(point) if value_text else _tick_label(value, unit)
        title = f"{label}: {text}"
        if point.get("note"):
            title = f"{title}, {point['note']}"
        bars.append(
            {
                "x": _round_coord(x),
                "y": _round_coord(y),
                "width": _round_coord(bar_width),
                "height": _round_coord(height),
                "title": title,
                "partial": point.get("partial", False),
                "in_progress": point.get("in_progress", False),
                "index": index,
            }
        )
    indexes = thin_indexes(count)
    xlabels = [
        {
            "x": _round_coord(CHART_LEFT + slot * index + slot / 2),
            "label": (
                label_of(points[index])
                if label_of
                else _tick_bucket_label(points[index]["date"], bucket, multi_year)
            ),
        }
        for index in indexes
    ]
    tick_positions = [
        {"y": _round_coord(CHART_TOP + plot_height), "label": ticks[0]["label"]},
        {"y": _round_coord(CHART_TOP + plot_height / 2), "label": ticks[1]["label"]},
        {"y": _round_coord(CHART_TOP), "label": ticks[2]["label"]},
    ]
    return {
        "kind": "bars",
        "width": CHART_WIDTH,
        "height": frame_height,
        "left": CHART_LEFT,
        "right": CHART_RIGHT,
        "top": CHART_TOP,
        "bottom": CHART_BOTTOM,
        "plot_bottom": _round_coord(CHART_TOP + plot_height),
        "plot_width": plot_width,
        "right_edge": CHART_WIDTH - CHART_RIGHT,
        "bars": bars,
        "xlabels": xlabels,
        "ticks": tick_positions,
        "aria_label": aria_label,
        "empty": empty,
    }


def _dot(shape, x, y, dot_class="", title=""):
    dot = {"x": x, "y": y, "class": dot_class, "title": title}
    if shape == "rect":
        dot["x"] = _round_coord(x - 3)
        dot["y"] = _round_coord(y - 3)
        dot["width"] = 6.0
        dot["height"] = 6.0
    elif shape == "polygon":
        dot["points"] = " ".join(
            f"{_round_coord(x + dx)},{_round_coord(y + dy)}"
            for dx, dy in ((0, -4), (4, 0), (0, 4), (-4, 0))
        )
    return dot


def line_chart(
    lines,
    *,
    x_max,
    x_ticks,
    y_unit="",
    aria_label="",
    y_min=None,
    y_max=None,
    max_gap=None,
    height=None,
    references=(),
):
    frame_height = CHART_HEIGHT if height is None else height
    plot_width, plot_height = _plot_frame(frame_height)
    x_max = x_max if x_max > 0 else 1
    values = [
        point[1]
        for line in lines
        for point in line["points"]
        if point[1] is not None and math.isfinite(point[1])
    ]
    if values:
        lo = min(values + ([y_min] if y_min is not None else []))
        hi = max(values + ([y_max] if y_max is not None else []))
    else:
        lo = 0.0 if y_min is None else float(y_min)
        hi = 1.0 if y_max is None else float(y_max)
        if hi <= lo:
            hi = lo + 1.0
    dmin, dmax, _step = nice_domain(lo, hi, integer=UNIT_PRECISION.get(y_unit, 1) == 0)

    def project(x_value, y_value):
        x = CHART_LEFT + plot_width * (x_value / x_max)
        y = CHART_TOP + plot_height - plot_height * (y_value - dmin) / (dmax - dmin)
        return _round_coord(x), _round_coord(y)

    drawn = []
    for index, line in enumerate(lines):
        points = []
        tones = []
        titles = []
        for point in line["points"]:
            if point[1] is None:
                continue
            points.append((point[0], point[1]))
            tones.append(point[2] if len(point) > 2 else "")
            titles.append(point[3] if len(point) > 3 else "")
        if not points:
            continue
        line_class = line.get("class") or f"series-{index + 1}"
        if "series-3" in line_class:
            shape = "polygon"
        elif "series-2" in line_class or "series-4" in line_class:
            shape = "rect"
        else:
            shape = "circle"
        projected = [
            (x, y, *project(x, y), tone, title)
            for (x, y), tone, title in zip(points, tones, titles, strict=True)
        ]
        runs = []
        run = []
        previous_x = None
        for item in projected:
            if (
                max_gap is not None
                and previous_x is not None
                and item[0] - previous_x > max_gap
                and run
            ):
                runs.append(run)
                run = []
            run.append(item)
            previous_x = item[0]
        if run:
            runs.append(run)
        segments = [" ".join(f"{px},{py}" for _, _, px, py, *_ in run) for run in runs]
        dots = []
        for run in runs:
            if line.get("dots_all") or len(run) == 1:
                for _, _, px, py, tone, title in run:
                    dots.append(_dot(shape, px, py, tone, title))
        if line.get("latest_title") and projected:
            if dots and (line.get("dots_all") or len(runs[-1]) == 1):
                dots[-1]["class"] = f"{dots[-1]['class']} dot-latest".strip()
                dots[-1]["title"] = line["latest_title"]
            else:
                _, _, px, py, tone, _ = projected[-1]
                dots.append(_dot(shape, px, py, f"{tone} dot-latest".strip(), line["latest_title"]))
        marks = []
        for mark_x, mark_y, title, *rest in line.get("marks", []):
            crisis = bool(rest and rest[0])
            marks.append(
                {
                    "x": project(mark_x, mark_y)[0],
                    "y": project(mark_x, mark_y)[1],
                    "class": f"{line_class} outlier-crisis" if crisis else line_class,
                    "title": title,
                    "crisis": crisis,
                }
            )
        drawn.append(
            {
                "label": line["label"],
                "title": line["label"],
                "class": line_class,
                "segments": segments,
                "dots": dots,
                "marks": marks,
            }
        )
    mid = (dmin + dmax) / 2
    tick_positions = [
        {"y": _round_coord(CHART_TOP + plot_height), "label": _tick_label(dmin, y_unit)},
        {"y": _round_coord(CHART_TOP + plot_height / 2), "label": _tick_label(mid, y_unit)},
        {"y": _round_coord(CHART_TOP), "label": _tick_label(dmax, y_unit)},
    ]
    xlabels = [
        {"x": _round_coord(CHART_LEFT + plot_width * (position / x_max)), "label": label}
        for position, label in x_ticks
    ]
    reference_lines = [
        {
            "y": _round_coord(
                CHART_TOP + plot_height - plot_height * (value - dmin) / (dmax - dmin)
            ),
            "label": label,
        }
        for value, label in references
        if dmin <= value <= dmax
    ]
    return {
        "kind": "lines",
        "width": CHART_WIDTH,
        "height": frame_height,
        "left": CHART_LEFT,
        "right": CHART_RIGHT,
        "top": CHART_TOP,
        "bottom": CHART_BOTTOM,
        "plot_bottom": _round_coord(CHART_TOP + plot_height),
        "plot_width": plot_width,
        "right_edge": CHART_WIDTH - CHART_RIGHT,
        "y_min": dmin,
        "y_max": dmax,
        "max_gap": max_gap,
        "lines": drawn,
        "references": reference_lines,
        "xlabels": xlabels,
        "ticks": tick_positions,
        "aria_label": aria_label,
        "empty": not values,
    }


RANGE_KEYS = ("7d", "30d", "90d", "1y", "all", "custom")
DEFAULT_RANGE = "30d"
RANGE_DAYS = {"7d": 7, "30d": 30, "90d": 90, "1y": 365}
RANGE_LABELS = {
    "7d": gettext_lazy("Last 7 days"),
    "30d": gettext_lazy("30 days"),
    "90d": gettext_lazy("90 days"),
    "1y": gettext_lazy("1 year"),
    "all": gettext_lazy("All time"),
    "custom": gettext_lazy("Custom"),
}
COUNT_NOUNS = {
    "day": (gettext_lazy("day"), gettext_lazy("days")),
    "week": (gettext_lazy("week"), gettext_lazy("weeks")),
    "month": (gettext_lazy("month"), gettext_lazy("months")),
    "reading": (gettext_lazy("reading"), gettext_lazy("readings")),
}
BUCKET_LABELS = {name: COUNT_NOUNS[name][0] for name in ("day", "week", "month")}
COMPOSITION_METRICS = (
    "body_fat_pct",
    "skeletal_muscle_pct",
    "visceral_fat",
    "resting_metabolism",
    "impedance",
    "body_water_pct",
    "fat_mass",
    "body_temperature",
)
COMBINED_COMPOSITION = ("body_fat_pct", "skeletal_muscle_pct")
WEIGHT_METRICS = ("body_weight", "bmi")
BOOKKEEPING_METRICS = ("average_weight_reported", "average_fat_mass")
DEFAULT_COMPOSITION = COMPOSITION_METRICS[0]
HEATMAP_WEEKS = 53
HEATMAP_DAYS = HEATMAP_WEEKS * 7
MAX_BAR_BUCKETS = 54
WEEKDAYS = (
    gettext_lazy("Mon"),
    gettext_lazy("Tue"),
    gettext_lazy("Wed"),
    gettext_lazy("Thu"),
    gettext_lazy("Fri"),
    gettext_lazy("Sat"),
    gettext_lazy("Sun"),
)
SEVEN_DAYS = 7
METRIC_ROW_LIMIT = 500
CARD_ROW_LIMIT = 200

METRIC_DOMAINS = {
    "body_fat_pct": (20, 45),
    "skeletal_muscle_pct": (15, 45),
    "visceral_fat": (1, 20),
    "resting_metabolism": (1500, 2500),
    "impedance": (200, 600),
}

UNIT_PRECISION = {"mmHg": 0, "kg": 1, "%": 1, "°C": 1, "/min": 0, "kcal": 0, "ohm": 0}

BP_REFERENCES = ((130, "130"), (80, "80"))

METRIC_LABELS = {
    "blood_pressure": gettext_lazy("Blood pressure"),
    "systolic_bp": gettext_lazy("Systolic"),
    "diastolic_bp": gettext_lazy("Diastolic"),
    "pulse": gettext_lazy("Pulse"),
    "body_weight": gettext_lazy("Weight"),
    "bmi": gettext_lazy("BMI"),
    "body_fat_pct": gettext_lazy("Body fat"),
    "skeletal_muscle_pct": gettext_lazy("Skeletal muscle"),
    "body_water_pct": gettext_lazy("Body water"),
    "visceral_fat": gettext_lazy("Visceral fat"),
    "resting_metabolism": gettext_lazy("Resting metabolism"),
    "impedance": gettext_lazy("Impedance"),
    "fat_mass": gettext_lazy("Fat mass"),
    "average_weight_reported": gettext_lazy("Average weight as reported"),
    "average_fat_mass": gettext_lazy("Average fat mass"),
    "body_temperature": gettext_lazy("Body temperature"),
}

COMPOSITION_SWITCHER = (
    ("body_fat_pct", gettext_lazy("Body fat & muscle")),
    ("visceral_fat", METRIC_LABELS["visceral_fat"]),
    ("resting_metabolism", METRIC_LABELS["resting_metabolism"]),
    ("impedance", METRIC_LABELS["impedance"]),
    ("body_water_pct", METRIC_LABELS["body_water_pct"]),
    ("fat_mass", METRIC_LABELS["fat_mass"]),
    ("body_temperature", METRIC_LABELS["body_temperature"]),
)


def counts_phrase(noun: str, count: int) -> str:
    singular, plural = COUNT_NOUNS[noun]
    return f"{num(count)} {singular if count == 1 else plural}"


def metric_lede(period, readings_total: int, unit: str) -> str:
    readings = counts_phrase("reading", readings_total)
    if unit:
        return gettext("%(period)s · %(readings)s in %(unit)s") % {
            "period": period,
            "readings": readings,
            "unit": unit,
        }
    return gettext("%(period)s · %(readings)s") % {"period": period, "readings": readings}


def reports_lede(context, *, last_reading=False, last_import=False) -> str:
    lede = gettext("%(period)s · %(readings)s") % {
        "period": context["period_label"],
        "readings": counts_phrase("reading", context["readings_total"]),
    }
    days = context["last_reading_days"] if last_reading else None
    if days is not None:
        if days == 0:
            when = gettext("today")
        else:
            when = ngettext("%(days)s day ago", "%(days)s days ago", days) % {"days": num(days)}
        lede = gettext("%(lede)s · last reading %(when)s") % {"lede": lede, "when": when}
    if last_import and context["last_import"]:
        lede = gettext("%(lede)s · last import %(date)s") % {
            "lede": lede,
            "date": context["last_import"].isoformat(),
        }
    return lede


def _param(params, key, allowed, default):
    value = "" if params is None else str(params.get(key) or "").strip()
    return value if value in allowed else default


def _date_param(params, key):
    value = "" if params is None else str(params.get(key) or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def parse_report_params(params):
    return {
        "range": _param(params, "range", RANGE_KEYS, DEFAULT_RANGE),
        "metric": _param(params, "metric", COMPOSITION_METRICS, DEFAULT_COMPOSITION),
        "from": _date_param(params, "from"),
        "to": _date_param(params, "to"),
    }


def _options(keys, labels, current):
    return [
        {"key": key, "label": str(labels.get(key, key)), "current": key == current} for key in keys
    ]


def _composition_options(current):
    return [
        {
            "key": key,
            "label": str(label),
            "current": key == current
            or (key == COMBINED_COMPOSITION[0] and current in COMBINED_COMPOSITION),
        }
        for key, label in COMPOSITION_SWITCHER
    ]


def period_label(start, end):
    left = f"{start.day} {MONTH_ABBR[start.month - 1]}"
    right = f"{end.day} {MONTH_ABBR[end.month - 1]}"
    if start == end:
        return f"{left} {end.year}"
    if start.year == end.year:
        return gettext("%(from)s – %(to)s %(year)s") % {
            "from": left,
            "to": right,
            "year": end.year,
        }
    return gettext("%(from)s %(from_year)s – %(to)s %(to_year)s") % {
        "from": left,
        "from_year": start.year,
        "to": right,
        "to_year": end.year,
    }


def resolve_range(key, today, earliest, date_from=None, date_to=None):
    if key not in RANGE_KEYS:
        key = DEFAULT_RANGE
    if key == "custom":
        if date_from is None or date_to is None or date_from > date_to:
            return resolve_range(DEFAULT_RANGE, today, earliest)
        start = date_from
        end = min(date_to, today)
        if start > end:
            return resolve_range(DEFAULT_RANGE, today, earliest)
        days = (end - start).days + 1
        try:
            previous = {"start": start - timedelta(days=days), "end": start - timedelta(days=1)}
        except OverflowError:
            previous = None
        return {
            "key": "custom",
            "start": start,
            "end": end,
            "bucket": "week",
            "previous": previous,
            "label": period_label(start, end),
        }
    previous = None
    if key == "all":
        start = earliest or today
    else:
        days = RANGE_DAYS[key]
        start = _days_before(today, days - 1)
        previous_end = _days_before(start, 1)
        previous = {"start": _days_before(previous_end, days - 1), "end": previous_end}
    return {
        "key": key,
        "start": start,
        "end": today,
        "bucket": "week",
        "previous": previous,
        "label": period_label(start, today),
    }


def filtered_url(path, query):
    return f"{path}?{urlencode({key: str(value) for key, value in query.items() if value})}"


def _range_query(key, date_from=None, date_to=None):
    query = {"range": key}
    if key == "custom":
        if date_from is not None:
            query["from"] = date_from.isoformat()
        if date_to is not None:
            query["to"] = date_to.isoformat()
    return query


def _readings_url(metric, resolved):
    return filtered_url(
        reverse("readings"),
        {
            "metric": metric,
            "from": resolved["start"].isoformat(),
            "to": resolved["end"].isoformat(),
        },
    )


def delta(
    current,
    previous,
    *,
    suffix="",
    spoken_suffix=None,
    precision=1,
    harm="none",
    comparison="",
):
    if current is None or previous is None:
        return None
    if harm not in {"none", "up", "down"}:
        harm = "none"
    spoken_unit = suffix if spoken_suffix is None else spoken_suffix

    def tone_of(direction):
        if direction == "flat" or harm == "none":
            return "neutral"
        worse = "up" if harm == "up" else "down"
        return "worse" if direction == worse else "better"

    change = current - previous
    if abs(change) < 0.5 * 10 ** (-precision):
        change = 0.0
    if change > 0:
        text = f"+{num(change, precision)}{suffix}"
        direction = "up"
        spoken = gettext("up %(value)s") % {"value": f"{num(abs(change), precision)}{spoken_unit}"}
    elif change < 0:
        text = f"−{num(abs(change), precision)}{suffix}"
        direction = "down"
        spoken = gettext("down %(value)s") % {
            "value": f"{num(abs(change), precision)}{spoken_unit}"
        }
    else:
        text = "—"
        direction = "flat"
        spoken = gettext("unchanged")
    return {
        "text": text,
        "direction": direction,
        "tone": tone_of(direction),
        "aria": gettext("%(change)s versus %(comparison)s")
        % {"change": spoken, "comparison": comparison},
    }


def _week_start(day):
    return day - timedelta(days=day.weekday())


def _day_start(day):
    try:
        local = datetime.combine(day, time.min, tzinfo=ZoneInfo(settings.OMRON_TIME_ZONE))
        return local.astimezone(UTC)
    except OverflowError, ValueError:
        return datetime.min.replace(tzinfo=UTC)


def _history(owner, window=None):
    series = {}
    rows = Measurement.objects.filter(owner=owner)
    if window:
        start, end = window
        rows = rows.filter(at__gte=_day_start(start), at__lt=_day_start(end + timedelta(days=1)))
    for metric, at, value, note in rows.order_by("at", "id").values_list(
        "metric", "at", "value", "note"
    ):
        if value is None:
            continue
        moment = timezone.localtime(at) if timezone.is_aware(at) else at
        series.setdefault(metric, []).append(
            {
                "at": at,
                "date": moment.date(),
                "hour": moment.hour,
                "value": float(value),
                "note": note,
                "stamp": f"{_short_date(moment.date())} {moment:%H:%M}",
            }
        )
    return series


def _first_date(owner):
    earliest = Measurement.objects.filter(owner=owner, value__isnull=False).aggregate(
        first=Min("at")
    )["first"]
    if earliest is None:
        return None
    moment = timezone.localtime(earliest) if timezone.is_aware(earliest) else earliest
    return moment.date()


def _strip_end(end):
    return end + timedelta(days=6 - end.weekday())


def _fetch_window(resolved):
    starts = [resolved["start"], _days_before(resolved["end"], HEATMAP_DAYS)]
    if resolved["previous"]:
        starts.append(resolved["previous"]["start"])
    return min(starts), _strip_end(resolved["end"])


def _in_window(points, start, end):
    return [point for point in points if start <= point["date"] <= end]


def _range_readings(series, start, end):
    moments = {}
    for metric, points in series.items():
        if metric == PANEL:
            continue
        for point in _in_window(points, start, end):
            moments.setdefault(point["at"], point)
    return list(moments.values())


def _last_import(owner):
    moment = (
        ImportRun.objects.filter(owner=owner)
        .order_by("-imported_at", "-id")
        .values_list("imported_at", flat=True)
        .first()
    )
    return None if moment is None else timezone.localtime(moment).date()


def _imports_card(owner):
    run = ImportRun.objects.filter(owner=owner).order_by("-imported_at", "-id").first()
    if run is None:
        return None

    def local_date(moment):
        return None if moment is None else timezone.localtime(moment).date()

    return {
        "imported": local_date(run.imported_at),
        "first": local_date(run.first_at),
        "last": local_date(run.last_at),
        "created": run.created,
        "skipped": run.skipped,
        "conflicts": run.conflicts,
        "overwritten": run.overwritten,
    }


def _pressure_text(systolic, diastolic):
    if systolic is None or diastolic is None:
        return "—"
    return f"{num(systolic, 0)}/{num(diastolic, 0)} mmHg"


def _metric_value_text(unit, value):
    text = num(value, UNIT_PRECISION.get(unit, 1))
    return f"{text}{axis_unit(unit)}"


def _kg_text(value):
    return _metric_value_text("kg", value)


def _pct_text(value):
    return _metric_value_text("%", value)


def _day_ticks(start, end, maximum=4, multi_year=False):
    span = (end - start).days
    ticks = []
    for index in thin_indexes(span + 1, maximum):
        day = start + timedelta(days=index)
        ticks.append((index, _tick_bucket_label(day, "day", multi_year)))
    return ticks


def _rolling_average(points, minimum=1):
    by_day = {}
    for point in points:
        by_day.setdefault(point["date"], []).append(point["value"])
    window = deque()
    total = 0.0
    averages = {}
    for day in sorted(by_day):
        for value in by_day[day]:
            window.append((day, value))
            total += value
        cutoff = _days_before(day, SEVEN_DAYS - 1)
        while window and window[0][0] < cutoff:
            _, old_value = window.popleft()
            total -= old_value
        if len(window) >= minimum:
            averages[day] = total / len(window)
    return averages


def _reference_tone(value):
    value = _whole(value)
    if value < LOW_SYSTOLIC:
        return "cat-low"
    for band in REFERENCE_BANDS["blood_pressure"]:
        if band["from"] <= value and (band["to"] is None or value < band["to"]):
            return band["tone"]
    return "cat-ok"


def _diastolic_tone(value):
    value = _whole(value)
    if value < LOW_DIASTOLIC:
        return "cat-low"
    if value >= 90:
        return "cat-danger"
    if value >= 80:
        return "cat-stage1"
    return "cat-ok"


def _category_legend():
    legend = [
        {"label": gettext("Low: systolic <90 or diastolic <60"), "class": "cat-low"},
        {"label": gettext("Normal <120 mmHg"), "class": "cat-ok"},
    ]
    for band in REFERENCE_BANDS["blood_pressure"]:
        legend.append(
            {
                "label": gettext("%(band)s mmHg") % {"band": band["short"]},
                "class": band["tone"],
            }
        )
    return legend


LOW_RANK = -1
CRISIS_RANK = 4
AVERAGE_READINGS = 3
RANK_TONES = {
    LOW_RANK: "cat-low",
    0: "cat-ok",
    1: "cat-elevated",
    2: "cat-stage1",
    3: "cat-danger",
    4: "cat-danger",
}


def _whole(value):
    return int(Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _hours_text(hours):
    return f"{hours.start:02d}:00–{hours.stop - 1:02d}:59"


def _category_rank(systolic, diastolic):
    systolic = _whole(systolic)
    diastolic = _whole(diastolic)

    def rank_systolic(value):
        if value > 180:
            return 4
        if value >= 140:
            return 3
        if value >= 130:
            return 2
        if value >= 120:
            return 1
        return 0

    def rank_diastolic(value):
        if value > 120:
            return 4
        if value >= 90:
            return 3
        if value >= 80:
            return 2
        return 0

    rank = max(rank_systolic(systolic), rank_diastolic(diastolic))
    if rank == 0 and (systolic < LOW_SYSTOLIC or diastolic < LOW_DIASTOLIC):
        return LOW_RANK
    return rank


def _bp_category(systolic, diastolic):
    rank = _category_rank(systolic, diastolic)
    if rank == LOW_RANK:
        return {"text": gettext("Low"), "class": "band-low"}
    if rank == 4:
        return {"text": gettext("Hypertensive crisis"), "class": "band-danger"}
    if rank == 3:
        return {"text": gettext("Stage 2"), "class": "band-danger"}
    if rank == 2:
        return {"text": gettext("Stage 1"), "class": "band-warn"}
    if rank == 1:
        return {"text": gettext("Elevated"), "class": "band-warn"}
    return {"text": gettext("Normal"), "class": "band-ok"}


def _blood_pressure_card(series, resolved):
    start = resolved["start"]
    end = resolved["end"]
    multi_year = start.year != end.year
    x_max = (end - start).days
    x_ticks = _day_ticks(start, end, multi_year=multi_year)
    systolic = _in_window(series.get("systolic_bp", []), start, end)
    diastolic = _in_window(series.get("diastolic_bp", []), start, end)
    pulse = _in_window(series.get("pulse", []), start, end)

    def points_of(readings, unit, label, tone_of=None):
        points = []
        for point in readings:
            tone = tone_of(point["value"]) if tone_of else ""
            title = f"{point['stamp']} — {label} {_metric_value_text(unit, point['value'])}"
            points.append(((point["date"] - start).days, point["value"], tone, title))
        return points

    pairs = {}
    for point in systolic:
        pairs.setdefault(point["at"], {})["systolic"] = point
    for point in diastolic:
        pairs.setdefault(point["at"], {})["diastolic"] = point
    pair_tone = {}
    pair_text = {}
    pair_rank = {}
    for at, pair in pairs.items():
        sys_point = pair.get("systolic")
        dia_point = pair.get("diastolic")
        if sys_point is None or dia_point is None:
            continue
        rank = _category_rank(sys_point["value"], dia_point["value"])
        pair_rank[at] = rank
        pair_tone[at] = RANK_TONES[rank]
        pair_text[at] = (
            f"{_pressure_text(sys_point['value'], dia_point['value'])}"
            f" — {_bp_category(sys_point['value'], dia_point['value'])['text']}"
        )

    def bp_points(readings, label, fallback_tone):
        points = []
        for point in readings:
            tone = pair_tone.get(point["at"]) or fallback_tone(point["value"])
            if point["at"] in pair_text:
                title = f"{point['stamp']} — {pair_text[point['at']]}"
            else:
                title = f"{point['stamp']} — {label} {_metric_value_text('mmHg', point['value'])}"
            points.append(((point["date"] - start).days, point["value"], tone, title))
        return points

    complete = [
        pair for _, pair in sorted(pairs.items()) if "systolic" in pair and "diastolic" in pair
    ]
    systolic_average = _rolling_average(
        [pair["systolic"] for pair in complete] or systolic, minimum=AVERAGE_READINGS
    )
    diastolic_average = _rolling_average(
        [pair["diastolic"] for pair in complete] or diastolic, minimum=AVERAGE_READINGS
    )
    systolic_marks = [
        (
            (point["date"] - start).days,
            point["value"],
            gettext("Systolic %(value)s on %(stamp)s")
            % {
                "value": _metric_value_text("mmHg", point["value"]),
                "stamp": point["stamp"],
            },
            _whole(point["value"]) > 180 or pair_rank.get(point["at"], 0) == CRISIS_RANK,
        )
        for point in systolic
        if _whole(point["value"]) >= 140
    ]
    diastolic_marks = [
        (
            (point["date"] - start).days,
            point["value"],
            gettext("Diastolic %(value)s on %(stamp)s")
            % {
                "value": _metric_value_text("mmHg", point["value"]),
                "stamp": point["stamp"],
            },
            _whole(point["value"]) > 120 or pair_rank.get(point["at"], 0) == CRISIS_RANK,
        )
        for point in diastolic
        if _whole(point["value"]) >= 90
    ]

    def average_of(entries):
        if not entries:
            return None
        count = len(entries)
        systolic_mean = sum(entry["systolic"]["value"] for entry in entries) / count
        diastolic_mean = sum(entry["diastolic"]["value"] for entry in entries) / count
        return {
            "text": _pressure_text(systolic_mean, diastolic_mean),
            "category": _bp_category(systolic_mean, diastolic_mean),
            "count": count,
        }

    def moment_note(label, hours, average):
        if average is None:
            return ""
        return gettext("%(label)s %(hours)s: %(pressure)s · %(category)s · %(readings)s") % {
            "label": label,
            "hours": _hours_text(hours),
            "pressure": average["text"],
            "category": average["category"]["text"],
            "readings": counts_phrase("reading", average["count"]),
        }

    average = average_of(complete) if len(complete) > 1 else None
    morning = average_of([pair for pair in complete if pair["systolic"]["hour"] in MORNING_HOURS])
    evening = average_of([pair for pair in complete if pair["systolic"]["hour"] in EVENING_HOURS])
    moments_note = " · ".join(
        note
        for note in (
            moment_note(gettext("Morning"), MORNING_HOURS, morning),
            moment_note(gettext("Evening"), EVENING_HOURS, evening),
        )
        if note
    )
    chart = line_chart(
        [
            {
                "label": str(METRIC_LABELS["systolic_bp"]),
                "points": bp_points(systolic, str(METRIC_LABELS["systolic_bp"]), _reference_tone),
                "dots_all": True,
                "marks": systolic_marks,
            },
            {
                "label": str(METRIC_LABELS["diastolic_bp"]),
                "points": bp_points(diastolic, str(METRIC_LABELS["diastolic_bp"]), _diastolic_tone),
                "dots_all": True,
                "marks": diastolic_marks,
            },
            {
                "label": gettext("%(metric)s 7-day average")
                % {"metric": METRIC_LABELS["systolic_bp"]},
                "points": [
                    ((day - start).days, value) for day, value in sorted(systolic_average.items())
                ],
                "class": "series-1 avg",
            },
            {
                "label": gettext("%(metric)s 7-day average")
                % {"metric": METRIC_LABELS["diastolic_bp"]},
                "points": [
                    ((day - start).days, value) for day, value in sorted(diastolic_average.items())
                ],
                "class": "series-2 avg",
            },
        ],
        x_max=x_max,
        x_ticks=x_ticks,
        y_unit="mmHg",
        max_gap=SEVEN_DAYS,
        height=TALL_CHART_HEIGHT,
        aria_label=gettext("Systolic and diastolic blood pressure from %(period)s")
        % {"period": resolved["label"]},
        references=BP_REFERENCES,
    )
    pulse_chart = line_chart(
        [
            {
                "label": str(METRIC_LABELS["pulse"]),
                "points": points_of(pulse, "/min", str(METRIC_LABELS["pulse"])),
                "dots_all": True,
            }
        ],
        x_max=x_max,
        x_ticks=x_ticks,
        y_unit="/min",
        max_gap=SEVEN_DAYS,
        height=TALL_CHART_HEIGHT,
        aria_label=gettext("Pulse from %(period)s") % {"period": resolved["label"]},
    )
    legend = [
        {"label": line["label"], "class": line["class"], "unit": "mmHg"} for line in chart["lines"]
    ]
    pulse_legend = [
        {"label": line["label"], "class": line["class"], "unit": "/min"}
        for line in pulse_chart["lines"]
    ]

    moments = {}
    for code, key in (
        ("systolic_bp", "systolic"),
        ("diastolic_bp", "diastolic"),
        ("pulse", "pulse"),
    ):
        for point in _in_window(series.get(code, []), start, end):
            row = moments.setdefault(
                point["at"],
                {
                    "date": point["stamp"],
                    "day": point["date"],
                    "systolic": None,
                    "diastolic": None,
                    "pulse": None,
                    "note": "",
                },
            )
            row[key] = point["value"]
            if point["note"] and not row["note"]:
                row["note"] = point["note"]
    rows_all = []
    latest_text = None
    category = None
    for moment in sorted(moments):
        row = moments[moment]
        systolic_mean = systolic_average.get(row["day"])
        diastolic_mean = diastolic_average.get(row["day"])
        rows_all.append(
            {
                "date": row["date"],
                "systolic": "—" if row["systolic"] is None else num(row["systolic"], 0),
                "diastolic": "—" if row["diastolic"] is None else num(row["diastolic"], 0),
                "pulse": "—" if row["pulse"] is None else num(row["pulse"]),
                "average": (
                    "—"
                    if systolic_mean is None or diastolic_mean is None
                    else f"{num(systolic_mean, 0)}/{num(diastolic_mean, 0)}"
                ),
                "note": row["note"],
            }
        )
        if row["systolic"] is not None and row["diastolic"] is not None:
            latest_text = _pressure_text(row["systolic"], row["diastolic"])
            category = _bp_category(row["systolic"], row["diastolic"])
    return {
        "chart": chart,
        "pulse_chart": pulse_chart,
        "legend": legend,
        "pulse_legend": pulse_legend,
        "category_legend": _category_legend(),
        "rows": rows_all[-CARD_ROW_LIMIT:],
        "rows_total": len(rows_all),
        "rows_url": filtered_url(reverse("readings"), {"metric": PANEL}),
        "has_points": bool(rows_all),
        "latest": latest_text,
        "category": category,
        "average": average,
        "moments": moments_note,
    }


def _weight_card(series, resolved):
    start = resolved["start"]
    end = resolved["end"]
    points = _in_window(series.get("body_weight", []), start, end)
    averages = _rolling_average(points)
    latest_title = None
    if points:
        last = points[-1]
        latest_title = gettext("Latest %(weight)s on %(date)s") % {
            "weight": _kg_text(last["value"]),
            "date": _short_date(last["date"]),
        }
    chart = line_chart(
        [
            {
                "label": gettext("Daily weight"),
                "points": [
                    (
                        (point["date"] - start).days,
                        point["value"],
                        "",
                        f"{point['stamp']} — {_kg_text(point['value'])}",
                    )
                    for point in points
                ],
                "dots_all": True,
                "latest_title": latest_title,
            },
            {
                "label": gettext("7-day average"),
                "points": [((day - start).days, value) for day, value in sorted(averages.items())],
                "class": "series-2 avg",
            },
        ],
        x_max=(end - start).days,
        x_ticks=_day_ticks(start, end, multi_year=start.year != end.year),
        y_unit="kg",
        max_gap=SEVEN_DAYS,
        height=TALL_CHART_HEIGHT,
        aria_label=gettext("Daily weight and 7-day average from %(period)s")
        % {"period": resolved["label"]},
    )
    rows_all = [
        {
            "date": point["stamp"],
            "value": _kg_text(point["value"]),
            "average": "—" if point["date"] not in averages else _kg_text(averages[point["date"]]),
            "note": point["note"],
        }
        for point in points
    ]
    return {
        "chart": chart,
        "legend": [
            {"label": line["label"], "class": line["class"], "unit": "kg"}
            for line in chart["lines"]
        ],
        "rows": rows_all[-CARD_ROW_LIMIT:],
        "rows_total": len(rows_all),
        "rows_url": filtered_url(reverse("readings"), {"metric": "body_weight"}),
        "has_points": bool(points),
        "has_average": any("avg" in line["class"] for line in chart["lines"]),
        "readings": len(points),
    }


def _combined_composition_card(series, metric, resolved):
    start = resolved["start"]
    end = resolved["end"]
    domains = [METRIC_DOMAINS[code] for code in COMBINED_COMPOSITION]
    readings = {code: _in_window(series.get(code, []), start, end) for code in COMBINED_COMPOSITION}
    lines = [
        {
            "label": METRIC_LABELS[code],
            "points": [
                (
                    (point["date"] - start).days,
                    point["value"],
                    "",
                    f"{point['stamp']} — {METRIC_LABELS[code]} {_pct_text(point['value'])}",
                )
                for point in readings[code]
            ],
            "dots_all": True,
            "class": "series-1" if code == COMBINED_COMPOSITION[0] else "series-4",
        }
        for code in COMBINED_COMPOSITION
    ]
    lines += [
        {
            "label": gettext("%(metric)s 7-day average") % {"metric": METRIC_LABELS[code]},
            "points": [
                ((day - start).days, value)
                for day, value in sorted(_rolling_average(readings[code]).items())
            ],
            "class": ("series-1" if code == COMBINED_COMPOSITION[0] else "series-4") + " avg",
        }
        for code in COMBINED_COMPOSITION
    ]
    chart = line_chart(
        lines,
        x_max=(end - start).days,
        x_ticks=_day_ticks(start, end, multi_year=start.year != end.year),
        y_unit="%",
        y_min=min(domain[0] for domain in domains),
        y_max=max(domain[1] for domain in domains),
        max_gap=SEVEN_DAYS,
        height=TALL_CHART_HEIGHT,
        aria_label=gettext("Body fat and skeletal muscle, both in percent, from %(period)s")
        % {"period": resolved["label"]},
    )
    moments = {}
    for code in COMBINED_COMPOSITION:
        for point in _in_window(series.get(code, []), start, end):
            row = moments.setdefault(
                point["at"],
                {
                    "date": point["stamp"],
                    "body_fat_pct": None,
                    "skeletal_muscle_pct": None,
                    "note": "",
                },
            )
            row[code] = point["value"]
            if point["note"] and not row["note"]:
                row["note"] = point["note"]
    rows_all = [
        {
            "date": row["date"],
            "body_fat_pct": "—" if row["body_fat_pct"] is None else _pct_text(row["body_fat_pct"]),
            "skeletal_muscle_pct": (
                "—" if row["skeletal_muscle_pct"] is None else _pct_text(row["skeletal_muscle_pct"])
            ),
            "note": row["note"],
        }
        for row in (moments[moment] for moment in sorted(moments))
    ]
    return {
        "metric": metric,
        "combined": True,
        "label": gettext("Body fat & skeletal muscle"),
        "unit": "%",
        "chart": chart,
        "legend": [
            {"label": line["label"], "class": line["class"], "unit": "%"} for line in chart["lines"]
        ],
        "note": gettext(
            "Body fat and skeletal muscle are both percentages, so they share one axis; "
            "a percentage never shares an axis with a kilogram."
        ),
        "links": [
            {
                "label": gettext("All %(metric)s readings")
                % {"metric": METRIC_LABELS[code].lower()},
                "url": _readings_url(code, resolved),
            }
            for code in COMBINED_COMPOSITION
        ],
        "rows": rows_all[-CARD_ROW_LIMIT:],
        "rows_total": len(rows_all),
        "rows_url": _readings_url(metric, resolved),
        "has_points": bool(rows_all),
        "readings": len(rows_all),
    }


def _composition_card(series, metric, resolved):
    if metric in COMBINED_COMPOSITION:
        return _combined_composition_card(series, metric, resolved)
    card = _single_metric_card(series, metric, resolved)
    card["note"] = gettext(
        "%(metric)s only, so a percentage never shares an axis with a kilogram."
    ) % {"metric": card["label"]}
    return card


def _single_metric_card(series, metric, resolved):
    start = resolved["start"]
    end = resolved["end"]
    label = str(METRIC_LABELS.get(metric, metric))
    unit = METRICS[metric].unit
    domain = METRIC_DOMAINS.get(metric)
    readings = _in_window(series.get(metric, []), start, end)
    averages = _rolling_average(readings)
    lines = [
        {
            "label": label,
            "points": [
                (
                    (point["date"] - start).days,
                    point["value"],
                    "",
                    f"{point['stamp']} — {label} {_metric_value_text(unit, point['value'])}",
                )
                for point in readings
            ],
            "dots_all": True,
        },
        {
            "label": gettext("%(metric)s 7-day average") % {"metric": label},
            "points": [((day - start).days, value) for day, value in sorted(averages.items())],
            "class": "series-2 avg",
        },
    ]
    chart = line_chart(
        lines,
        x_max=(end - start).days,
        x_ticks=_day_ticks(start, end, multi_year=start.year != end.year),
        y_unit=unit,
        y_min=domain[0] if domain else None,
        y_max=domain[1] if domain else None,
        max_gap=SEVEN_DAYS,
        height=TALL_CHART_HEIGHT,
        aria_label=gettext("%(metric)s from %(period)s")
        % {"metric": label, "period": resolved["label"]},
    )
    rows_all = [
        {
            "date": point["stamp"],
            "value": _metric_value_text(unit, point["value"]),
            "note": point["note"],
        }
        for point in readings
    ]
    return {
        "metric": metric,
        "combined": False,
        "label": label,
        "unit": unit,
        "chart": chart,
        "legend": [
            {"label": line["label"], "class": line["class"], "unit": unit}
            for line in chart["lines"]
        ],
        "links": [],
        "rows": rows_all[-CARD_ROW_LIMIT:],
        "rows_total": len(rows_all),
        "rows_url": _readings_url(metric, resolved),
        "has_points": bool(readings),
        "readings": len(readings),
    }


def _heat_level(count):
    if count <= 0:
        return 0
    return min(count, 3)


def _consistency_card(series, resolved, today):
    start = resolved["start"]
    end = resolved["end"]
    grid_end = _strip_end(end)
    last_active = min(grid_end, today)
    grid_start = _days_before(grid_end, HEATMAP_DAYS - 1)
    highlighted = start > grid_start or end < last_active
    counts = {}
    for point in _range_readings(series, grid_start, last_active):
        counts[point["date"]] = counts.get(point["date"], 0) + 1
    weeks = []
    current = grid_start
    while current <= grid_end:
        cells = []
        for offset in range(7):
            day = current + timedelta(days=offset)
            active = day <= last_active
            count = counts.get(day, 0)
            if not active:
                title = ""
            elif count:
                title = ngettext(
                    "%(date)s: %(count)s reading", "%(date)s: %(count)s readings", count
                ) % {"date": _short_date(day), "count": count}
            else:
                title = gettext("%(date)s: no readings") % {"date": _short_date(day)}
            cells.append(
                {
                    "date": day,
                    "level": _heat_level(count) if active else None,
                    "count": count if active else None,
                    "title": title,
                    "label": _short_date(day),
                    "dimmed": highlighted and active and (day < start or day > end),
                }
            )
        weeks.append({"cells": cells, "label": ""})
        current += timedelta(days=7)
    multi_year = grid_start.year != grid_end.year
    step = max(1, math.ceil(len(weeks) / 8))
    for column, week in enumerate(weeks):
        if column % step == 0:
            week["label"] = _tick_bucket_label(week["cells"][0]["date"], "day", multi_year)
    heat_rows = [
        {
            "date": _short_date(day),
            "weekday": WEEKDAYS[day.weekday()],
            "readings": counts[day],
        }
        for day in sorted(counts)
        if counts[day] > 0
    ]
    window = period_label(grid_start, last_active)
    days = len(heat_rows)
    total = sum(counts.values())
    summary = gettext("%(window)s · %(days)s with readings · %(readings)s") % {
        "window": window,
        "days": counts_phrase("day", days),
        "readings": counts_phrase("reading", total),
    }
    return {
        "weeks": weeks,
        "heat_rows": heat_rows,
        "days": days,
        "readings": total,
        "highlighted": highlighted,
        "window_label": window,
        "summary": summary,
        "explanation": gettext(
            "Heatmap of %(window)s: %(days)s with readings, %(readings)s in total. "
            "The table below lists each day."
        )
        % {
            "window": window,
            "days": counts_phrase("day", days),
            "readings": counts_phrase("reading", total),
        },
    }


def _reading_text(point):
    count = int(point["value"])
    return ngettext("%(count)s reading", "%(count)s readings", count) % {"count": count}


def _weekly_card(series, resolved, today):
    start = resolved["start"]
    end = resolved["end"]
    bucket = "week"
    aggregate_note = ""
    if _bucket_count(start, end, "week") > MAX_BAR_BUCKETS:
        bucket = "month"
        aggregate_note = gettext(
            "Bars aggregated per month: the range spans more than %(weeks)s weeks."
        ) % {"weeks": MAX_BAR_BUCKETS}
        if _bucket_count(start, end, "month") > MAX_BAR_BUCKETS:
            start = _shift_months(_bucket_start(end, "month"), 1 - MAX_BAR_BUCKETS)
            aggregate_note = gettext(
                "Bars aggregated per month and capped to the most recent %(months)s months."
            ) % {"months": MAX_BAR_BUCKETS}
    partial = partial_buckets(start, end, bucket, today=today)
    counts = {}
    for point in _range_readings(series, start, end):
        key = _bucket_start(point["date"], bucket)
        counts[key] = counts.get(key, 0) + 1
    points = []
    for key in sorted(partial):
        info = partial[key]
        points.append(
            {
                "date": key,
                "value": counts.get(key, 0),
                "partial": info["partial"],
                "in_progress": info["in_progress"],
                "note": info["note"],
            }
        )
    chart = bar_chart(
        points,
        bucket=bucket,
        multi_year=start.year != end.year,
        value_text=_reading_text,
        height=TALL_CHART_HEIGHT,
        aria_label=gettext("Readings per %(bucket)s from %(period)s")
        % {"bucket": BUCKET_LABELS[bucket], "period": resolved["label"]},
    )
    rows_all = [
        {
            "date": _full_bucket_label(point["date"], bucket),
            "text": _reading_text(point),
            "note": point["note"],
        }
        for point in points
    ]
    total = sum(counts.values())
    return {
        "chart": chart,
        "rows": rows_all[-CARD_ROW_LIMIT:],
        "rows_total": len(rows_all),
        "rows_url": reverse("readings"),
        "total": total,
        "buckets": len(points),
        "noun": BUCKET_LABELS[bucket],
        "summary": gettext("%(total)s in %(buckets)s")
        % {
            "total": num(total),
            "buckets": counts_phrase(bucket, len(points)),
        },
        "in_progress_note": gettext("Shaded bar: the current %(bucket)s, still in progress.")
        % {"bucket": BUCKET_LABELS[bucket]},
        "rows_note": gettext("Showing the %(shown)s most recent of %(total)s")
        % {
            "shown": num(CARD_ROW_LIMIT),
            "total": counts_phrase(bucket, len(rows_all)),
        },
        "aggregate_note": aggregate_note,
        "has_points": bool(points),
        "in_progress": any(point["in_progress"] and point["value"] for point in points),
    }


def _weekday_card(series, resolved):
    start = resolved["start"]
    end = resolved["end"]
    counts = [0] * len(WEEKDAYS)
    for point in _range_readings(series, start, end):
        counts[point["date"].weekday()] += 1
    anchor = _week_start(start)
    points = [
        {"date": anchor + timedelta(days=offset), "value": counts[offset]}
        for offset in range(len(WEEKDAYS))
    ]
    chart = bar_chart(
        points,
        bucket="day",
        value_text=_reading_text,
        label_of=lambda point: WEEKDAYS[point["date"].weekday()],
        height=TALL_CHART_HEIGHT,
        aria_label=gettext("Readings per weekday from %(period)s") % {"period": resolved["label"]},
    )
    rows_all = [
        {"date": WEEKDAYS[offset], "text": _reading_text(points[offset])}
        for offset in range(len(WEEKDAYS))
    ]
    return {
        "chart": chart,
        "rows": rows_all[-CARD_ROW_LIMIT:],
        "rows_total": len(rows_all),
        "rows_url": reverse("readings"),
        "total": sum(counts),
        "has_points": bool(sum(counts)),
    }


def _extreme(point, unit):
    return {"value": _metric_value_text(unit, point["value"]), "date": _short_date(point["date"])}


REPORT_NAV_ITEMS = (
    ("overview", gettext_lazy("Overview"), "reports"),
    ("blood_pressure", METRIC_LABELS["blood_pressure"], "report_metric"),
    ("weight", gettext_lazy("Weight"), "report_weight"),
    ("composition", gettext_lazy("Body composition"), "report_composition"),
    ("consistency", gettext_lazy("Consistency"), "report_consistency"),
)


def _report_nav(parsed, active, composition_metric):
    query = _range_query(parsed["range"], parsed["from"], parsed["to"])
    items = []
    for key, label, name in REPORT_NAV_ITEMS:
        if name == "report_metric":
            path = reverse("report_metric", kwargs={"metric": PANEL})
        else:
            path = reverse(name)
        carries_metric = key == "composition" and composition_metric
        item_query = {**query, "metric": composition_metric} if carries_metric else query
        items.append(
            {
                "key": key,
                "label": str(label),
                "url": filtered_url(path, item_query),
                "current": key == active,
            }
        )
    return items


def _nav_active_for_metric(metric):
    if metric == PANEL:
        return "blood_pressure"
    if metric == "body_weight":
        return "weight"
    if metric in COMPOSITION_METRICS:
        return "composition"
    return ""


def _toolbar_dates(resolved, today):
    start = resolved["start"] if resolved is not None else today - timedelta(days=29)
    end = resolved["end"] if resolved is not None else today
    return start.isoformat(), end.isoformat()


def _report_scaffold(owner, params, today, active, nav_metric=""):
    parsed = parse_report_params(params)
    earliest = _first_date(owner)
    resolved = (
        resolve_range(parsed["range"], today, earliest, parsed["from"], parsed["to"])
        if earliest is not None
        else None
    )
    custom_from, custom_to = _toolbar_dates(resolved, today)
    query_metric = "" if params is None else str(params.get("metric") or "").strip()
    if not nav_metric and query_metric in COMPOSITION_METRICS:
        nav_metric = query_metric
    context = {
        "has_data": earliest is not None,
        "today": today,
        "range_key": parsed["range"],
        "metric": parsed["metric"],
        "query_metric": query_metric,
        "custom_from": custom_from,
        "custom_to": custom_to,
        "range_options": _options(RANGE_KEYS, RANGE_LABELS, parsed["range"]),
        "metric_options": _composition_options(parsed["metric"]),
        "report_nav": _report_nav(parsed, active, nav_metric),
    }
    if earliest is None:
        return context, parsed, None, None
    series = _history(owner, _fetch_window(resolved))
    start = resolved["start"]
    end = resolved["end"]
    readings = _range_readings(series, start, end)
    last_import = _last_import(owner)
    last_dates = [
        point["date"] for points in series.values() for point in points if point["date"] <= end
    ]
    context.update(
        {
            "range": resolved,
            "period_label": resolved["label"],
            "last_import": last_import,
            "readings_total": len(readings),
            "range_empty": not readings,
            "last_reading_days": (today - max(last_dates)).days if last_dates else None,
        }
    )
    return context, parsed, resolved, series


def _window_note(start, end, count=0):
    note = period_label(start, end)
    if not count:
        return note
    return gettext("%(period)s · %(readings)s") % {
        "period": note,
        "readings": counts_phrase("reading", count),
    }


def _bp_summary(series, resolved):
    start = resolved["start"]
    end = resolved["end"]
    diastolic = {
        point["at"]: point["value"]
        for point in _in_window(series.get("diastolic_bp", []), start, end)
    }
    pairs = [
        (point["value"], diastolic[point["at"]])
        for point in _in_window(series.get("systolic_bp", []), start, end)
        if point["at"] in diastolic
    ]
    if not pairs:
        return {
            "latest": None,
            "category": None,
            "average": None,
            "change": None,
            "change_label": str(METRIC_LABELS["systolic_bp"]),
            "note": "",
            "empty": gettext("No readings in %(period)s.") % {"period": period_label(start, end)},
        }
    change = None
    if len(pairs) >= 2:
        change = delta(
            pairs[-1][0],
            pairs[0][0],
            suffix=" mmHg",
            precision=0,
            harm="up",
            comparison=gettext("the first reading in the range"),
        )
    average = None
    if len(pairs) > 1:
        systolic_mean = sum(pair[0] for pair in pairs) / len(pairs)
        diastolic_mean = sum(pair[1] for pair in pairs) / len(pairs)
        average = {
            "text": _pressure_text(systolic_mean, diastolic_mean),
            "category": _bp_category(systolic_mean, diastolic_mean),
            "count": len(pairs),
        }
    return {
        "latest": _pressure_text(*pairs[-1]),
        "category": _bp_category(*pairs[-1]),
        "average": average,
        "change": change,
        "change_label": str(METRIC_LABELS["systolic_bp"]),
        "note": _window_note(start, end, len(pairs)),
        "empty": "",
    }


def _weight_summary(series, resolved):
    start = resolved["start"]
    end = resolved["end"]
    points = _in_window(series.get("body_weight", []), start, end)
    if not points:
        return {
            "latest": None,
            "change": None,
            "note": "",
            "empty": gettext("No readings in %(period)s.") % {"period": period_label(start, end)},
        }
    change = None
    if len(points) >= 2:
        change = delta(
            points[-1]["value"],
            points[0]["value"],
            suffix=" kg",
            precision=1,
            harm="none",
            comparison=gettext("the first reading in the range"),
        )
    return {
        "latest": _kg_text(points[-1]["value"]),
        "change": change,
        "note": _window_note(start, end, len(points)),
        "empty": "",
    }


def _composition_summary(series, resolved):
    start = resolved["start"]
    end = resolved["end"]
    query = _range_query(resolved["key"], start, end)
    rows = []
    moments = set()
    for code in COMBINED_COMPOSITION:
        points = _in_window(series.get(code, []), start, end)
        moments.update(point["at"] for point in points)
        row = {
            "key": code,
            "label": str(METRIC_LABELS[code]),
            "url": filtered_url(reverse("report_composition"), {**query, "metric": code}),
            "latest": None,
            "change": None,
            "empty": gettext("No readings in %(period)s.") % {"period": period_label(start, end)},
        }
        if points:
            row["latest"] = _pct_text(points[-1]["value"])
            row["empty"] = ""
            if len(points) >= 2:
                row["change"] = delta(
                    points[-1]["value"],
                    points[0]["value"],
                    suffix="",
                    spoken_suffix=" " + gettext("percentage points"),
                    precision=1,
                    harm="none",
                    comparison=gettext("the first reading in the range"),
                )
        rows.append(row)
    return {"rows": rows, "note": _window_note(start, end, len(moments))}


def build_reports(owner, params, today):
    context, _, resolved, series = _report_scaffold(owner, params, today, "overview")
    if resolved is None:
        return context
    context["lede"] = reports_lede(context, last_reading=True, last_import=True)
    if context["range_empty"]:
        return context
    context.update(
        {
            "urls": {item["key"]: item["url"] for item in context["report_nav"]},
            "blood_pressure": _bp_summary(series, resolved),
            "weight": _weight_summary(series, resolved),
            "composition": _composition_summary(series, resolved),
            "imports": _imports_card(owner),
        }
    )
    return context


def build_report_weight(owner, params, today):
    context, _, resolved, series = _report_scaffold(owner, params, today, "weight")
    if resolved is None:
        return context
    metric = _param(params, "metric", WEIGHT_METRICS, "body_weight")
    context.update(
        {
            "lede": reports_lede(context, last_reading=True),
            "metric": metric,
            "metric_options": _options(WEIGHT_METRICS, METRIC_LABELS, metric),
        }
    )
    if metric == "bmi":
        card = _single_metric_card(series, metric, resolved)
        card["note"] = gettext(
            "%(metric)s as your export reported it, not a calculated figure."
        ) % {"metric": card["label"]}
        context["single"] = card
        return context
    context["weight"] = _weight_card(series, resolved)
    return context


def build_report_composition(owner, params, today):
    context, parsed, resolved, series = _report_scaffold(owner, params, today, "composition")
    if resolved is None:
        return context
    context.update(
        {
            "lede": reports_lede(context, last_reading=True),
            "composition": _composition_card(series, parsed["metric"], resolved),
        }
    )
    return context


def build_report_consistency(owner, params, today):
    context, parsed, resolved, series = _report_scaffold(owner, params, today, "consistency")
    if resolved is None:
        return context
    context.update(
        {
            "lede": reports_lede(context, last_reading=True),
            "consistency": _consistency_card(series, resolved, today),
            "weekly": _weekly_card(series, resolved, today),
            "weekday": _weekday_card(series, resolved),
        }
    )
    return context


def _build_panel_report(owner, params, today):
    context, parsed, resolved, series = _report_scaffold(owner, params, today, "blood_pressure")
    context.update(
        {
            "metric": PANEL,
            "metric_label": str(METRIC_LABELS[PANEL]),
            "unit": METRICS[PANEL].unit,
        }
    )
    if resolved is None:
        return context
    card = _blood_pressure_card(series, resolved)
    context.update(
        {
            "blood_pressure": card,
            "has_points": card["has_points"],
            "range_empty": not card["has_points"],
            "readings_total": card["rows_total"],
            "lede": metric_lede(context["period_label"], card["rows_total"], context["unit"]),
        }
    )
    return context


def build_metric_report(owner, metric, params, today):
    if metric not in METRICS:
        return None
    if metric == PANEL:
        return _build_panel_report(owner, params, today)
    label = str(METRIC_LABELS.get(metric, metric))
    unit = METRICS[metric].unit
    composition_metric = metric if metric in COMPOSITION_METRICS else ""
    context, _, resolved, series = _report_scaffold(
        owner, params, today, _nav_active_for_metric(metric), composition_metric
    )
    context.update({"metric": metric, "metric_label": label, "unit": unit})
    if resolved is None:
        return context
    start = resolved["start"]
    end = resolved["end"]
    points = _in_window(series.get(metric, []), start, end)
    domain = METRIC_DOMAINS.get(metric)
    averages = _rolling_average(points) if metric == "body_weight" else {}
    lines = []
    if metric == "body_weight":
        latest_title = None
        if points:
            last = points[-1]
            latest_title = gettext("Latest %(weight)s on %(date)s") % {
                "weight": _kg_text(last["value"]),
                "date": _short_date(last["date"]),
            }
        lines.append(
            {
                "label": gettext("Daily weight"),
                "points": [
                    (
                        (point["date"] - start).days,
                        point["value"],
                        "",
                        f"{point['stamp']} — {_kg_text(point['value'])}",
                    )
                    for point in points
                ],
                "dots_all": True,
                "latest_title": latest_title,
            }
        )
        if averages:
            lines.append(
                {
                    "label": gettext("7-day average"),
                    "points": [
                        ((day - start).days, value) for day, value in sorted(averages.items())
                    ],
                    "class": "series-2 avg",
                }
            )
    else:
        lines.append(
            {
                "label": label,
                "points": [
                    (
                        (point["date"] - start).days,
                        point["value"],
                        "",
                        f"{point['stamp']} — {label} {_metric_value_text(unit, point['value'])}",
                    )
                    for point in points
                ],
                "dots_all": True,
            }
        )
    chart = line_chart(
        lines,
        x_max=(end - start).days,
        x_ticks=_day_ticks(start, end, multi_year=start.year != end.year),
        y_unit=unit,
        y_min=domain[0] if domain else None,
        y_max=domain[1] if domain else None,
        max_gap=SEVEN_DAYS,
        height=TALL_CHART_HEIGHT,
        aria_label=gettext("%(metric)s from %(period)s")
        % {"metric": label, "period": resolved["label"]},
    )
    rows = []
    for point in reversed(points):
        row = {
            "date": point["stamp"],
            "value": _metric_value_text(unit, point["value"]),
            "note": point["note"],
        }
        if metric == "body_weight":
            row["average"] = (
                "—" if point["date"] not in averages else _kg_text(averages[point["date"]])
            )
        rows.append(row)
    context.update(
        {
            "chart": chart,
            "legend": (
                [{"label": line["label"], "class": line["class"]} for line in chart["lines"]]
                if metric == "body_weight"
                else None
            ),
            "has_points": bool(points),
            "range_empty": not points,
            "readings_total": len(points),
            "rows": rows[:METRIC_ROW_LIMIT],
            "hidden_rows": max(0, len(rows) - METRIC_ROW_LIMIT),
            "extremes": None
            if not points
            else {
                "high": _extreme(
                    max(points, key=lambda point: (point["value"], point["at"])), unit
                ),
                "low": _extreme(min(points, key=lambda point: (point["value"], point["at"])), unit),
                "latest": _extreme(points[-1], unit),
            },
            "lede": metric_lede(resolved["label"], len(points), unit),
        }
    )
    return context
