"""Every marked message must exist in the Swedish catalogue, and compile."""

import ast
import os
import sys
from pathlib import Path

import polib
import pytest
from django.template import engines
from django.templatetags.i18n import BlockTranslateNode, TranslateNode
from django.test import override_settings

from records.checks import compiled_catalogues
from tools import compile_translations
from tools.compile_translations import (
    catalogue_paths,
    catalogue_problems,
    entry_problems,
)

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ("omron_data", "records", "parsing")
PYTHON_CALLS = {"_", "gettext", "gettext_lazy", "ngettext", "ngettext_lazy"}


def python_messages() -> set[str]:
    messages = set()
    for folder in SOURCES:
        for path in (ROOT / folder).rglob("*.py"):
            if "migrations" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if name not in PYTHON_CALLS:
                    continue
                for argument in node.args[:2]:
                    if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                        messages.add(argument.value)
    return messages


def template_messages() -> set[str]:
    engine = engines["django"]
    messages = set()
    for path in (ROOT / "templates").rglob("*.html"):
        template = engine.from_string(path.read_text(encoding="utf-8")).template
        for node in template.nodelist.get_nodes_by_type(TranslateNode):
            literal = getattr(node.filter_expression.var, "literal", None)
            if isinstance(literal, str):
                messages.add(literal)
        for node in template.nodelist.get_nodes_by_type(BlockTranslateNode):
            messages.add(node.render_token_list(node.singular)[0])
            if node.plural:
                messages.add(node.render_token_list(node.plural)[0])
    return messages


def catalogue():
    return polib.pofile(str(catalogue_paths()[0]))


def translated_identities() -> set[str]:
    identities = set()
    for entry in catalogue():
        if not entry.translated():
            continue
        identities.add(entry.msgid)
        if entry.msgid_plural:
            identities.add(entry.msgid_plural)
    return identities


def test_the_source_marks_messages_in_both_python_and_templates():
    assert python_messages()
    assert template_messages()
    assert "Remember me" in python_messages()
    assert "Skip to content" in template_messages()


def test_every_marked_message_has_a_swedish_translation():
    missing = (python_messages() | template_messages()) - translated_identities()

    assert missing == set()


def test_every_translated_entry_is_still_marked_in_the_source():
    obsolete = translated_identities() - (python_messages() | template_messages())

    assert obsolete == set()


def test_every_plural_entry_carries_both_swedish_forms():
    plurals = [entry for entry in catalogue() if entry.msgid_plural]

    assert plurals
    for entry in plurals:
        forms = list(entry.msgstr_plural.values())
        assert len(forms) == 2, entry.msgid
        assert all(form.strip() for form in forms), entry.msgid


def test_the_catalogue_is_complete_and_clean():
    problems = [problem for source in catalogue_paths() for problem in catalogue_problems(source)]

    assert problems == []


def test_every_gettext_call_passes_a_literal_message():
    dynamic = []
    for folder in SOURCES:
        for path in (ROOT / folder).rglob("*.py"):
            if "migrations" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if name not in PYTHON_CALLS:
                    continue
                for argument in node.args[:2]:
                    literal = isinstance(argument, ast.Constant) and isinstance(argument.value, str)
                    if not literal:
                        dynamic.append(f"{path.relative_to(ROOT)}:{node.lineno}")

    assert dynamic == []


def plural(msgid, msgid_plural, forms):
    entry = polib.POEntry(msgid=msgid, msgid_plural=msgid_plural)
    entry.msgstr_plural = forms
    return entry


def test_the_compiler_accepts_plural_forms_whose_placeholders_differ_by_number():
    entry = plural("%(day)s day", "%(days)s days", {0: "%(day)s dag", 1: "%(days)s dagar"})

    assert entry_problems(entry) == []


def test_the_compiler_rejects_a_plural_form_that_takes_the_other_forms_placeholders():
    entry = plural("%(day)s day", "%(days)s days", {0: "%(days)s dag", 1: "%(days)s dagar"})

    assert entry_problems(entry) == ["plural form 0 has different placeholders"]


def test_the_compiler_rejects_a_plural_entry_that_skips_the_singular_form():
    entry = plural("%(days)s days", "%(days)s days", {1: "%(days)s dagar"})

    assert entry_problems(entry) == ["plural form 0 is missing"]


def test_the_compiler_rejects_a_plural_entry_that_stops_at_the_singular_form():
    entry = plural("%(day)s day", "%(days)s days", {0: "%(day)s dag"})

    assert entry_problems(entry) == ["plural form 1 is missing"]


def test_the_compiler_rejects_a_format_field_where_the_source_takes_a_percent_placeholder():
    entry = plural(
        "%(count)s reading", "%(count)s readings", {0: "{count} mätning", 1: "{count} mätningar"}
    )

    assert entry_problems(entry) == [
        "plural form 0 has different placeholders",
        "plural form 1 has different placeholders",
    ]


def test_the_compiler_asks_for_every_form_the_catalogue_header_declares(tmp_path):
    source = tmp_path / "sv" / "LC_MESSAGES" / "django.po"
    source.parent.mkdir(parents=True)
    source.write_text(
        "\n".join(
            [
                'msgid ""',
                'msgstr ""',
                '"Content-Type: text/plain; charset=UTF-8\\n"',
                '"Plural-Forms: nplurals=3; plural=(n == 1 ? 0 : n == 2 ? 1 : 2);\\n"',
                "",
                'msgid "{count} reading"',
                'msgid_plural "{count} readings"',
                'msgstr[0] "{count} mätning"',
                'msgstr[1] "{count} mätningar"',
                "",
            ]
        ),
        encoding="utf-8",
    )

    problems = catalogue_problems(source)

    assert problems == [f"{source}: '{{count}} reading' is plural form 2 is missing"]


def test_the_compiler_rejects_a_mistyped_braced_field():
    entry = polib.POEntry(msgid="Up to {size} MB.", msgstr="Upp till {storlek} MB.")

    assert entry_problems(entry) == ["different placeholders"]


def test_the_compiler_rejects_a_named_placeholder_whose_conversion_type_changes():
    entry = polib.POEntry(msgid="%(count)s readings", msgstr="%(count)d mätningar")

    assert entry_problems(entry) == ["different placeholders"]


def test_the_compiler_rejects_a_positional_placeholder_whose_conversion_type_changes():
    entry = polib.POEntry(msgid="%s readings", msgstr="%d mätningar")

    assert entry_problems(entry) == ["different placeholders"]


def test_the_compiler_accepts_named_placeholders_that_keep_their_conversion_type():
    entry = polib.POEntry(msgid="%(count)s readings", msgstr="%(count)s mätningar")

    assert entry_problems(entry) == []


def test_the_compiler_accepts_positional_placeholders_that_keep_their_order():
    entry = polib.POEntry(msgid="%s in %s", msgstr="%s i %s")

    assert entry_problems(entry) == []


def test_the_compiler_accepts_a_braced_field_that_matches_its_source():
    entry = polib.POEntry(msgid="Up to {size} MB.", msgstr="Upp till {size} MB.")

    assert entry_problems(entry) == []


def test_the_compiler_refuses_to_pass_without_a_catalogue(monkeypatch, tmp_path):
    monkeypatch.setattr(compile_translations, "SOURCE_DIR", tmp_path / "locale")
    monkeypatch.setattr(sys, "argv", ["compile_translations.py", "--check"])

    assert compile_translations.main() == 1
    with pytest.raises(ValueError):
        compile_translations.compile_catalogs(output=tmp_path / "compiled")


def catalogue_pair(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "sv" / "LC_MESSAGES" / "django.po"
    source.parent.mkdir(parents=True)
    source.write_text("", encoding="utf-8")
    return source, source.with_suffix(".mo")


def catalogue_warnings(tmp_path: Path):
    with override_settings(LOCALE_PATHS=[tmp_path]):
        return compiled_catalogues(None)


def test_a_catalogue_without_a_compiled_mo_warns(tmp_path):
    catalogue_pair(tmp_path)

    warnings = catalogue_warnings(tmp_path)

    assert [warning.id for warning in warnings] == ["records.W001"]
    assert "tools/compile_translations.py" in warnings[0].hint


def test_a_compiled_mo_beside_its_source_warns_about_nothing(tmp_path):
    source, compiled = catalogue_pair(tmp_path)
    compiled.write_bytes(b"")
    os.utime(compiled, (1_000_000, 1_000_000))
    os.utime(source, (900_000, 900_000))

    assert catalogue_warnings(tmp_path) == []


def test_a_compiled_mo_older_than_its_source_warns(tmp_path):
    source, compiled = catalogue_pair(tmp_path)
    compiled.write_bytes(b"")
    os.utime(compiled, (900_000, 900_000))
    os.utime(source, (1_000_000, 1_000_000))

    assert [warning.id for warning in catalogue_warnings(tmp_path)] == ["records.W001"]
