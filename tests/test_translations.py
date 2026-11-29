"""Every marked message must exist in the Swedish catalogue, and compile."""

import ast
from pathlib import Path

import polib
from django.template import engines
from django.templatetags.i18n import BlockTranslateNode, TranslateNode

from tools.compile_translations import catalogue_paths, catalogue_problems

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
