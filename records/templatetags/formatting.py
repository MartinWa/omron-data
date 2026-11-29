from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import template
from django.utils.formats import number_format

register = template.Library()

DASH = "—"


def _decimal(value):
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation, TypeError, ValueError:
        return None
    return number if number.is_finite() else None


@register.filter
def num(value, decimals=None):
    number = _decimal(value)
    if number is None:
        return DASH
    if decimals is None:
        text = f"{number.normalize():f}"
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        number = Decimal(text)
    else:
        places = int(decimals)
        number = number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    return number_format(number, force_grouping=True)


@register.filter
def kg(value):
    if _decimal(value) is None:
        return DASH
    return f"{num(value)} kg"


@register.filter
def axis_unit(unit):
    if not unit:
        return ""
    return unit if unit == "%" else f" {unit}"


@register.filter
def elided_pages(page):
    return page.paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)


@register.filter(expects_localtime=True)
def isominute(value):
    if not value:
        return DASH
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    try:
        return datetime.fromisoformat(str(value)).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(value)


@register.filter(expects_localtime=True)
def isodate(value, style="auto"):
    if not value:
        return DASH
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d" if style == "day" else "%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    return str(value)
