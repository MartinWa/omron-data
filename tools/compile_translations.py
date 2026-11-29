"""Validate and compile the maintained gettext catalogue.

GNU gettext is not installed on the development host or in the image, so the
catalogue is maintained by hand in ``locale/sv/LC_MESSAGES/django.po`` and
compiled here with polib. Only the ``.po`` file is committed.
"""

import argparse
import re
import sys
from pathlib import Path

import polib

ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = ROOT / "locale"
PLACEHOLDER = re.compile(r"%\((\w+)\)([sd])|%([sd])|\{(\w+)\}")
PLURAL_COUNT = re.compile(r"nplurals\s*=\s*(\d+)")
DEFAULT_PLURALS = 2


def catalogue_paths() -> list[Path]:
    return sorted(SOURCE_DIR.glob("*/LC_MESSAGES/*.po"))


def _plural_forms(catalogue: polib.POFile) -> int:
    match = PLURAL_COUNT.search(catalogue.metadata.get("Plural-Forms", ""))
    if not match:
        return DEFAULT_PLURALS
    count = int(match.group(1))
    return count if count > 0 else DEFAULT_PLURALS


def _placeholders(text: str) -> tuple[frozenset[tuple[str, str, str]], tuple[str, ...]]:
    named = set()
    positional = []
    for match in PLACEHOLDER.finditer(text):
        if match.group(1):
            named.add(("%", match.group(1), match.group(2)))
        elif match.group(4):
            named.add(("{", match.group(4), "f"))
        else:
            positional.append(match.group(3))
    return frozenset(named), tuple(positional)


def entry_problems(entry: polib.POEntry, plurals: int = DEFAULT_PLURALS) -> list[str]:
    """Report every reason this entry cannot be compiled into the catalogue."""
    if entry.obsolete:
        return []
    reasons = []
    if entry.fuzzy:
        reasons.append("fuzzy")
    if not entry.msgid_plural:
        if not entry.msgstr.strip():
            reasons.append("untranslated")
        elif _placeholders(entry.msgstr) != _placeholders(entry.msgid):
            reasons.append("different placeholders")
        return reasons
    forms = sorted(entry.msgstr_plural.items(), key=lambda item: int(item[0]))
    if not forms:
        reasons.append("no plural forms")
    else:
        required = set(range(plurals))
        present = {int(index) for index, _ in forms}
        for number in sorted(required - present):
            reasons.append(f"plural form {number} is missing")
        for number in sorted(present - required):
            reasons.append(f"plural form {number} is unexpected")
    for index, text in forms:
        number = int(index)
        source = entry.msgid if number == 0 else entry.msgid_plural
        if not text.strip():
            reasons.append(f"plural form {number} is empty")
        elif _placeholders(text) != _placeholders(source):
            reasons.append(f"plural form {number} has different placeholders")
    return reasons


def catalogue_problems(source: Path) -> list[str]:
    catalogue = polib.pofile(str(source), check_for_duplicates=True)
    plurals = _plural_forms(catalogue)
    label = source.relative_to(ROOT) if source.is_relative_to(ROOT) else source
    problems = []
    for entry in catalogue:
        reasons = entry_problems(entry, plurals)
        if reasons:
            problems.append(f"{label}: {entry.msgid!r} is {', '.join(reasons)}")
    return problems


def compile_catalogs(output: Path | None = None) -> list[Path]:
    destination_root = SOURCE_DIR if output is None else output
    sources = catalogue_paths()
    if not sources:
        raise ValueError("No translation catalogue found under locale/.")
    written = []
    for source in sources:
        problems = catalogue_problems(source)
        if problems:
            raise ValueError("The translation catalogue is incomplete:\n" + "\n".join(problems))
        catalogue = polib.pofile(str(source), check_for_duplicates=True)
        destination = destination_root / source.relative_to(SOURCE_DIR).with_suffix(".mo")
        destination.parent.mkdir(parents=True, exist_ok=True)
        catalogue.save_as_mofile(str(destination))
        written.append(destination)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="report incomplete entries and write nothing",
    )
    arguments = parser.parse_args(argv)
    if arguments.check:
        sources = catalogue_paths()
        if not sources:
            print("No translation catalogue found under locale/.", file=sys.stderr)
            return 1
        problems = [problem for source in sources for problem in catalogue_problems(source)]
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            return 1
        print("Translation catalogue is complete.")
        return 0
    try:
        written = compile_catalogs()
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    for path in written:
        print(f"Compiled {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
