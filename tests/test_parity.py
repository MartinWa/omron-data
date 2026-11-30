"""Parity check over the sections of an OMRON connect export.

The committed run reads ``tests/fixtures/omron-export.txt``, a wholly synthetic export that
carries all four sections, a byte-order mark, Swedish month names, quoted decimal commas and
two overlapping windows. Setting ``OMRON_LOCAL_CSV`` to a directory of real exports runs the
same checks against those instead; nothing here ever reads a fixed real path, and no real
row is committed.
"""

from __future__ import annotations

import csv
import io
import os
from collections import Counter
from pathlib import Path

from parsing.report import parse_file
from records.models import METRICS

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "omron-export.txt"
DIRECTORY = os.environ.get("OMRON_LOCAL_CSV", "")
MARKERS = ("Systoliskt tryck (mmHg)", "Temperatur", "Mätdatum", "Vikt (kg)", "Vikt (lbs)")


def exports() -> list[Path]:
    if not DIRECTORY:
        return [FIXTURE]
    return sorted(Path(DIRECTORY).glob("*.csv"))


def rows(path: Path) -> list[list[str]]:
    text = path.read_text(encoding="utf-8-sig")
    return [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text))]


def sections(path: Path):
    header: list[str] | None = None
    for row in rows(path):
        if row and row[0] in ("Datum", "Mätdatum") and "Tid" in row:
            header = row
            continue
        if header is not None:
            yield header, row


def test_exports_are_present():
    assert exports()


def test_the_committed_export_carries_every_section_behind_a_bom():
    raw = FIXTURE.read_bytes()

    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    for header in (
        "Systoliskt tryck (mmHg)",
        "Mätdatum,Tid",
        "Datum,Tid,Temperatur (°C)",
        "Datum,Tid,Vikt (kg)",
    ):
        assert header in text
    assert "juli" in text
    assert "nov." in text
    assert '"82,4"' in text


def test_every_section_is_recognised():
    for path in exports():
        for header, _ in sections(path):
            joined = " ".join(header)
            assert any(marker in joined for marker in MARKERS), (path.name, header[:3])


def test_no_duplicate_reading_survives():
    for path in exports():
        keys = [(reading.at, reading.metric) for reading in parse_file(path)]
        duplicates = [key for key, count in Counter(keys).items() if count > 1]
        assert duplicates == [], path.name


def test_no_data_row_is_silently_dropped():
    for path in exports():
        expected = 0
        for header, row in sections(path):
            if not row or not row[0][:1].isdigit():
                continue
            if "Temperatur" in " ".join(header):
                continue
            expected += 1
        assert len(parse_file(path)) >= expected, path.name


def test_every_metric_is_registered():
    for path in exports():
        for reading in parse_file(path):
            assert reading.metric in METRICS, (path.name, reading.metric)
