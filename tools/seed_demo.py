"""Write wholly synthetic OMRON connect reports for the documentation screenshots.

Every value comes from a seeded generator, never from a real measurement, so the output is
reproducible and safe to keep in a working tree. The reports carry the headers, Swedish month
names, quoted decimal commas, byte-order mark and overlapping windows of a real export, so
seeding a database with them goes through the parser, the importer and the ledger exactly as
an import does.

The body section carries one column whose Swedish name misleads: ``Fettfri massa (kg)`` holds
fat mass, not fat-free mass, which is why the metric it feeds is called ``fat_mass``.
"""

import argparse
import csv
import io
import random
from datetime import date, timedelta
from pathlib import Path

SEED = 20261125
FIRST_DAY = date(2025, 2, 1)
LAST_DAY = date(2026, 11, 25)
HEIGHT_M = 1.81
MONTHS = (
    "januari",
    "februari",
    "mars",
    "april",
    "maj",
    "juni",
    "juli",
    "augusti",
    "september",
    "oktober",
    "november",
    "december",
)
WINDOWS = (
    (date(2025, 2, 1), date(2025, 8, 6)),
    (date(2025, 6, 20), date(2026, 1, 14)),
    (date(2025, 12, 4), date(2026, 11, 25)),
    (date(2026, 5, 12), date(2026, 6, 24)),
)
BLOOD_PRESSURE_HEADER = (
    "Datum",
    "Tid",
    "Systoliskt tryck (mmHg)",
    "Diastoliskt tryck (mmHg)",
    "Puls (slag/min)",
    "Anmärkningar",
    "Mätläge",
)
TEMPERATURE_HEADER = ("Datum", "Tid", "Temperatur (°C)", "Anmärkningar", "Mätläge")
BODY_HEADER = (
    "Mätdatum",
    "Tid",
    "Vikt (kg)",
    "BMI",
    "Kroppsfett (%)",
    "Skelettmuskulatur %",
    "Kroppsvatten (%)",
    "Genomsnittlig vikt (kg)",
    "Fettfri massa (kg)",
    "Visceral fettnivå",
    "Ämnesomsättning vid vila",
    "Impedans",
)


def label(day: date) -> str:
    return f"{day.day:02d} {MONTHS[day.month - 1]} {day.year}"


def number(value: float, places: int = 1) -> str:
    return f"{value:.{places}f}".replace(".", ",")


def days() -> list[date]:
    span = (LAST_DAY - FIRST_DAY).days
    return [FIRST_DAY + timedelta(days=offset) for offset in range(span + 1)]


def drift(day: date, start: float, end: float) -> float:
    span = (LAST_DAY - FIRST_DAY).days
    return start + (end - start) * (day - FIRST_DAY).days / span


def cold_season(day: date) -> float:
    return 1.0 if day.month in (11, 12, 1, 2, 3) else -1.0


def blood_pressure(rng: random.Random) -> list[tuple[date, list[str]]]:
    rows: list[tuple[date, list[str]]] = []
    for day in days():
        for clock in ("07:20", "20:35"):
            if rng.random() < 0.06:
                continue
            systolic = round(drift(day, 134, 124) + 3.2 * cold_season(day) + rng.uniform(-7, 7))
            diastolic = round(drift(day, 86, 78) + 1.6 * cold_season(day) + rng.uniform(-4, 4))
            pulse = round(drift(day, 68, 62) + rng.uniform(-5, 5))
            note = "AFib" if rng.random() < 0.004 else ""
            rows.append(
                (
                    day,
                    [label(day), clock, str(systolic), str(diastolic), str(pulse), note, ""],
                )
            )
    return rows


def temperature(rng: random.Random) -> list[tuple[date, list[str]]]:
    rows: list[tuple[date, list[str]]] = []
    for day in days():
        if rng.random() > 0.035:
            continue
        rows.append((day, [label(day), "07:45", number(36.2 + rng.uniform(0, 1.3)), "", ""]))
    return rows


def body(rng: random.Random) -> list[tuple[date, list[str]]]:
    rows: list[tuple[date, list[str]]] = []
    for index, day in enumerate(days()):
        if day.weekday() != 6 and index % 9 != 4:
            continue
        weight = drift(day, 80.6, 76.4) + rng.uniform(-0.4, 0.4)
        fat = drift(day, 23.6, 21.1) + rng.uniform(-0.3, 0.3)
        muscle = drift(day, 36.6, 38.2) + rng.uniform(-0.2, 0.2)
        water = drift(day, 55.0, 56.2) + rng.uniform(-0.2, 0.2)
        visceral = round(drift(day, 9, 8) + rng.uniform(-0.3, 0.3))
        metabolism = round(drift(day, 1715, 1650) + rng.uniform(-12, 12))
        impedance = round(drift(day, 505, 468) + rng.uniform(-6, 6))
        bmi = weight / (HEIGHT_M * HEIGHT_M)
        rows.append(
            (
                day,
                [
                    label(day),
                    "07:35",
                    number(weight),
                    number(bmi),
                    number(fat),
                    number(muscle),
                    number(water),
                    number(weight + rng.uniform(-0.2, 0.2)),
                    number(weight * fat / 100),
                    str(visceral),
                    str(metabolism),
                    str(impedance),
                ],
            )
        )
    return rows


def section(
    header: tuple[str, ...], rows: list[tuple[date, list[str]]], start: date, end: date
) -> list[list[str]]:
    body_rows = [fields for day, fields in rows if start <= day <= end]
    return [list(header), *body_rows, []] if body_rows else []


def report(
    start: date,
    end: date,
    pressure: list[tuple[date, list[str]]],
    heat: list[tuple[date, list[str]]],
    composition: list[tuple[date, list[str]]],
) -> str:
    rows = [
        *section(BLOOD_PRESSURE_HEADER, pressure, start, end),
        *section(TEMPERATURE_HEADER, heat, start, end),
        *section(BODY_HEADER, composition, start, end),
    ]
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\n").writerows(rows)
    return "\ufeff" + buffer.getvalue()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="directory for the reports")
    parser.add_argument("--seed", type=int, default=SEED, help="generator seed")
    options = parser.parse_args()

    rng = random.Random(options.seed)
    pressure = blood_pressure(rng)
    heat = temperature(rng)
    composition = body(rng)
    options.out.mkdir(parents=True, exist_ok=True)

    for start, end in WINDOWS:
        text = report(start, end, pressure, heat, composition)
        name = f"Rapport ({label(start)} – {label(end)}).csv"
        path = options.out / name
        path.write_text(text, encoding="utf-8", newline="")
        print(f"{name}: {len([line for line in text.splitlines()[1:] if line.strip()])} readings")
    print(f"{len(days())} days of synthetic history, {len(pressure)} blood-pressure readings")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
