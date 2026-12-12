import os
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.core.paginator import Paginator
from django.template.backends.django import get_installed_libraries
from django.test import Client, override_settings
from django.urls import reverse

from omron_data.context_processors import REPOSITORY_URL
from omron_data.releases import RELEASES_URL
from records.templatetags.assets import asset
from records.templatetags.formatting import axis_unit, elided_pages, isodate, num

TEMPLATES = Path(settings.BASE_DIR) / "templates"
APP_CSS = Path(finders.find("records/app.css"))
STATIC = APP_CSS.parent
LOAD = re.compile(r"{%\s*load\s+([^%]*?)\s*%}")
ASSET_TAG = re.compile(r"{%\s*(?:asset|static)\s+(['\"])([^'\"]+)\1\s*%}")
URL = re.compile(r"https?://[^\s\"'<>)]+")
XMLNS = re.compile(r"xmlns(?::\w+)?=(?:\"[^\"]*\"|'[^']*')")
CURRENT = re.compile(
    r'<a [^>]*class="[^"]*\bactive\b[^"]*"[^>]*aria-current="page"[^>]*>([^<]+)</a>'
)


def template_files() -> list[Path]:
    return sorted(TEMPLATES.rglob("*.html"))


def static_files() -> list[Path]:
    return sorted(path for path in STATIC.rglob("*") if path.is_file())


def base_source() -> str:
    return (TEMPLATES / "base.html").read_text(encoding="utf-8")


def account_menu_source() -> str:
    source = base_source()
    start = source.index('<div id="account-menu"')
    end = source.index("</div>", source.index('<form class="logout"'))
    return source[start:end]


def static_source(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def css_block(source: str, opener: str) -> str:
    start = source.index(opener) + len(opener)
    depth = 1
    for index in range(start, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start:index]
    raise AssertionError(f"unbalanced block after {opener!r}")


def declarations(block: str) -> list[str]:
    return [line.strip() for line in block.splitlines() if line.strip()]


def test_base_links_the_skip_link_to_the_main_region():
    assert (
        '<a class="skip-link" href="#main">{% translate "Skip to content" %}</a>' in base_source()
    )


def test_main_is_focusable_so_the_skip_link_lands():
    assert re.search(r'<main[^>]*\bid="main"[^>]*\btabindex="-1"', base_source())


def test_the_navigation_is_labelled_main():
    assert '<nav class="site-nav" aria-label="{% translate \'Main\' %}">' in base_source()


def test_the_messages_list_is_a_polite_status_region():
    assert '<ul class="messages" role="status" aria-live="polite">' in base_source()


@pytest.mark.django_db
def test_the_navigation_marks_the_current_page_and_nothing_else(client):
    visitor = get_user_model().objects.create_user(username="alice")
    client.force_login(visitor)

    for name, title in (("readings", "Readings"), ("imports", "Imports")):
        body = client.get(reverse(name)).content.decode()
        nav = re.search(r'<nav class="site-nav"[^>]*>(.*?)</nav>', body, re.S).group(1)
        assert CURRENT.findall(nav) == [title]
        assert body.count('aria-current="page"') == 1


@pytest.mark.django_db
def test_the_account_menu_marks_the_tokens_page_and_the_navigation_does_not(client):
    visitor = get_user_model().objects.create_user(username="tokenkeeper")
    client.force_login(visitor)

    body = client.get(reverse("tokens")).content.decode()
    nav = re.search(r'<nav class="site-nav"[^>]*>(.*?)</nav>', body, re.S).group(1)
    menu = re.search(r'<div id="account-menu".*?</div>', body, re.S).group(0)

    assert CURRENT.findall(nav) == []
    assert CURRENT.findall(menu) == ["Tokens"]
    assert body.count('aria-current="page"') == 1


@pytest.mark.django_db
def test_the_account_button_is_a_labelled_disclosure_that_opens_the_panel(client):
    visitor = get_user_model().objects.create_user(username="menukeeper")
    client.force_login(visitor)
    body = client.get(reverse("readings")).content.decode()
    button = re.search(r'<button class="account-toggle".*?</button>', body, re.S).group(0)

    assert 'popovertarget="account-menu"' in button
    assert 'aria-controls="account-menu"' in button
    assert '<span class="visually-hidden">Account</span>' in button
    assert 'aria-hidden="true"' in button
    assert "aria-haspopup" not in button
    assert "aria-expanded" not in button
    assert body.index('popovertarget="account-menu"') < body.index(
        '<div id="account-menu" popover="auto"'
    )


def test_the_account_menu_holds_tokens_the_api_reference_and_a_post_logout():
    menu = account_menu_source()

    assert "{% url 'tokens' %}" in menu
    assert "{{ api_docs_url }}" in menu
    assert '<form class="logout" action="{% url \'logout\' %}" method="post">' in menu
    assert "{% csrf_token %}" in menu
    assert "{% url 'admin:index' %}" in menu
    assert "{% if user.is_staff %}" in menu
    assert "account-meta" not in menu
    assert "app_version" not in menu
    assert "app_repository_url" not in menu


def test_the_language_selector_submits_without_a_visible_change_button():
    menu = account_menu_source()
    script = static_source("language.js")

    assert '<select id="language-select" name="language" data-language-select>' in menu
    assert "aria-describedby" not in menu
    assert "records/language.js" in base_source()
    assert "submit.hidden = true" in script
    assert "form.requestSubmit();" in script
    assert "api_docs_url" not in script


def test_the_language_selector_warns_that_choosing_a_language_reloads_the_page():
    menu = account_menu_source()
    script = static_source("language.js")

    assert (
        '<p class="language-hint" id="language-hint" data-language-hint hidden>'
        '{% translate "Choosing a language reloads the page" %}</p>' in menu
    )
    assert "aria-describedby" not in menu
    assert "hint.hidden = false;" in script
    assert 'select.setAttribute("aria-describedby", hint.id);' in script
    assert script.index("hint.hidden = false;") < script.index(
        'select.setAttribute("aria-describedby", hint.id);'
    )


def test_the_language_selector_keeps_the_button_where_request_submit_is_missing():
    script = static_source("language.js")

    guard = 'if (typeof form.requestSubmit !== "function") return;'
    assert script.index(guard) < script.index("submit.hidden = true")
    assert script.index(guard) < script.index("hint.hidden = false")


def test_the_account_menu_falls_back_to_the_header_without_the_popover_api():
    css = APP_CSS.read_text(encoding="utf-8")
    plain = css[: css.index("@supports selector(:popover-open) {")]

    assert re.search(
        r"^\.account-toggle \{\n  anchor-name: --account-button;\n  display: none;\n\}$",
        plain,
        re.M,
    )
    menu = css_block(plain, ".account-menu {\n")
    assert "position" not in menu
    assert "overflow" not in menu
    assert "background: none;" in menu
    assert "border: 0;" in menu
    assert "box-shadow: none;" in menu


def test_the_popover_api_block_restores_the_trigger_and_the_overlay():
    css = APP_CSS.read_text(encoding="utf-8")
    supported = css_block(css, "@supports selector(:popover-open) {")

    assert "display: inline-flex;" in css_block(supported, ".account-toggle {")
    assert "display: none;" in css_block(supported, ".account-menu:not(:popover-open) {")
    menu = css_block(supported, ".account-menu {")
    assert "position: fixed;" in menu
    assert "inset: 4.25rem 1.25rem auto auto;" in menu
    assert "inline-size: min(18rem, calc(100dvw - 2.5rem));" in menu
    assert "max-block-size: calc(100dvh - 6rem);" in menu
    assert "overflow: auto;" in menu
    assert "padding: 0.7rem;" in menu
    assert "background: var(--surface);" in menu
    assert "border: 1px solid var(--border);" in menu
    assert "border-radius: var(--radius);" in menu
    assert "box-shadow: var(--shadow), var(--shadow-pop);" in menu


def test_the_header_stays_sticky_where_the_popover_api_is_available():
    css = APP_CSS.read_text(encoding="utf-8")
    header = css_block(css, ".site-header {")

    assert css.index(".site-header {") < css.index("@supports")
    assert "position: sticky;" in header
    assert "top: 0;" in header
    assert "z-index: 10;" in header
    assert "background: color-mix(in srgb, var(--surface) 92%, transparent);" in header
    assert "border-bottom: 1px solid var(--border);" in header


def test_the_header_scrolls_away_where_the_popover_api_is_missing():
    css = APP_CSS.read_text(encoding="utf-8")
    header = css_block(css_block(css, "@supports not selector(:popover-open) {"), ".site-header {")

    assert css.index("@supports selector(:popover-open) {") < css.index(
        "@supports not selector(:popover-open) {"
    )
    assert declarations(header) == ["position: static;"]


def test_the_anchored_account_menu_still_wins_over_the_fixed_fallback():
    css = APP_CSS.read_text(encoding="utf-8")

    assert css.index("@supports selector(:popover-open) {") < css.index(
        "@supports (anchor-name: --account-button) {"
    )
    menu = css_block(
        css_block(css, "@supports (anchor-name: --account-button) {"),
        ".account-menu {",
    )
    assert "position-anchor: --account-button;" in menu
    assert "inset: auto;" in menu
    assert "top: anchor(bottom);" in menu


def test_the_footer_keeps_only_the_version_and_the_repository_link():
    source = base_source()
    footer = source[source.index('<footer class="site-footer">') : source.index("</footer>")]

    assert '<span class="footer-brand">' in footer
    assert "{{ app_version }}" in footer
    assert '<a href="{{ app_repository_url }}" rel="noreferrer">GitHub</a>' in footer
    assert "api_docs_url" not in footer
    assert "admin:index" not in footer
    assert "footer-links" not in footer


def test_the_footer_puts_the_version_and_the_repository_link_on_the_right():
    css = APP_CSS.read_text(encoding="utf-8")

    inner = css_block(css, ".footer-inner {")
    assert "justify-content: flex-end;" in inner
    assert "space-between" not in inner
    assert ".account-meta" not in css


def test_the_log_out_row_right_aligns_its_label():
    css = APP_CSS.read_text(encoding="utf-8")

    logout = css_block(css, ".account-menu .logout .btn {")
    assert "width: 100%;" in logout
    assert "justify-content: flex-end;" in logout
    assert "padding: 0.45rem 0.6rem;" in logout
    assert "font-size: 0.9rem;" in logout
    assert "line-height: 1.5;" in logout
    assert "color: var(--text);" in logout


@pytest.mark.django_db
def test_the_admin_link_is_offered_to_staff_only(client):
    assert reverse("admin:index") not in client.get(reverse("login")).content.decode()

    visitor = get_user_model().objects.create_user(username="plainreader")
    client.force_login(visitor)
    assert reverse("admin:index") not in client.get(reverse("readings")).content.decode()

    keeper = get_user_model().objects.create_user(username="keeper", is_staff=True)
    client.force_login(keeper)
    assert reverse("admin:index") in client.get(reverse("readings")).content.decode()


@pytest.mark.django_db
def test_logging_out_stays_a_csrf_protected_post(client):
    visitor = get_user_model().objects.create_user(username="leaver")
    client.force_login(visitor)
    body = client.get(reverse("readings")).content.decode()

    assert re.search(r'<form class="logout" action="/accounts/logout/" method="post">', body)
    assert 'name="csrfmiddlewaretoken"' in body

    unchecked = Client(enforce_csrf_checks=True)
    unchecked.force_login(visitor)
    assert unchecked.post(reverse("logout")).status_code == 403
    assert client.get(reverse("logout")).status_code == 405


def test_the_site_nav_covers_every_reports_route_in_the_base_template():
    anchor = re.search(
        r"""<a href="\{% url 'reports' %\}"(.*?)>\{% translate "Reports" %\}</a>""",
        base_source(),
        re.S,
    )

    assert anchor
    for name in (
        "reports",
        "report_metric",
        "report_weight",
        "report_composition",
        "report_consistency",
    ):
        assert f"url_name == '{name}'" in anchor.group(1)


@pytest.mark.django_db
def test_the_site_nav_marks_reports_active_on_the_dedicated_pages(client):
    visitor = get_user_model().objects.create_user(username="navdash")
    client.force_login(visitor)

    for name in ("reports", "report_weight", "report_composition", "report_consistency"):
        body = client.get(reverse(name)).content.decode()
        marked = re.findall(
            r'<a href="([^"]+)" class="active" aria-current="page">([^<]+)</a>', body
        )
        assert marked == [("/reports/", "Reports")], name


def _hex_luminance(value: str) -> float:
    value = value.lstrip("#")
    if len(value) == 3:
        value = "".join(char * 2 for char in value)
    channels = [int(value[i : i + 2], 16) / 255 for i in (0, 2, 4)]

    def linear(channel: float) -> float:
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4

    red, green, blue = (linear(channel) for channel in channels)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(first: str, second: str) -> float:
    low, high = sorted((_hex_luminance(first), _hex_luminance(second)))
    return (high + 0.05) / (low + 0.05)


def test_the_category_dot_colours_keep_a_3_to_1_contrast_on_the_card_surface():
    css = APP_CSS.read_text(encoding="utf-8")
    blocks = {
        "light": css_block(css, ":root {"),
        "dark-prefers": css_block(
            css_block(css, "@media (prefers-color-scheme: dark) {"),
            ':root:not([data-theme="light"]) {',
        ),
        "dark-pinned": css_block(css, ':root[data-theme="dark"] {'),
        "print-dark": css_block(css_block(css, "@media print {"), ':root[data-theme="dark"] {'),
    }
    for name, block in blocks.items():
        variables = dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{3,6});", block))
        for cat_key in ("success", "cat-elevated", "cat-stage1", "danger", "cat-low"):
            ratio = _contrast(variables[cat_key], variables["surface"])
            assert ratio >= 3, (name, cat_key, round(ratio, 2))
    for name, block in blocks.items():
        variables = dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{3,6});", block))
        ratio = _contrast(variables["avg-line"], variables["surface"])
        assert ratio >= 3, (name, "avg-line", round(ratio, 2))


def test_the_chart_series_colours_keep_a_3_to_1_contrast_on_the_card_surface():
    css = APP_CSS.read_text(encoding="utf-8")
    blocks = {
        "light": css_block(css, ":root {"),
        "dark-prefers": css_block(
            css_block(css, "@media (prefers-color-scheme: dark) {"),
            ':root:not([data-theme="light"]) {',
        ),
        "dark-pinned": css_block(css, ':root[data-theme="dark"] {'),
        "print-dark": css_block(css_block(css, "@media print {"), ':root[data-theme="dark"] {'),
    }
    for name, block in blocks.items():
        variables = dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{3,6});", block))
        for series_key in ("accent", "success", "warning", "series-alt", "avg-line"):
            ratio = _contrast(variables[series_key], variables["surface"])
            assert ratio >= 3, (name, series_key, round(ratio, 2))


def test_every_series_class_has_line_dot_and_legend_rules_with_its_dash_pattern():
    css = APP_CSS.read_text(encoding="utf-8")

    assert ".chart-line.series-4 {\n  stroke-dasharray: 7 4;\n}" in css
    for selector, paint in (
        (".chart-dot.series-4", "fill"),
        (".series-4", "stroke"),
        (".legend-swatch.series-4", "background"),
    ):
        assert re.search(
            rf"^{re.escape(selector)} \{{\n  {paint}: var\(--series-alt\);\n\}}$", css, re.M
        ), selector


def test_the_avg_line_dash_is_pronounced_enough_to_read_at_small_widths():
    css = APP_CSS.read_text(encoding="utf-8")

    avg = css_block(css, ".chart-line.avg {")
    assert "stroke-dasharray: 10 6;" in avg
    assert "stroke-width: 1.5;" in avg
    assert "opacity: 0.85;" in avg


def test_the_toolbar_stays_on_one_scrollable_pills_row_on_narrow_screens():
    css = APP_CSS.read_text(encoding="utf-8")
    mobile = css_block(css, "@media (max-width: 640px) {")

    toolbar = css_block(mobile, ".report-toolbar {")
    assert "flex-wrap: nowrap;" in toolbar
    pills_range = css_block(mobile, ".report-toolbar-range {")
    assert "min-width: 0;" in pills_range
    assert "overflow-x: auto;" in pills_range
    assert "scrollbar-width: none;" in pills_range
    assert "scroll-snap-type: x proximity;" in pills_range
    segmented = css_block(mobile, ".report-toolbar-range .segmented {")
    assert "flex-wrap: nowrap;" in segmented
    actions = css_block(mobile, ".report-toolbar .filters-actions {")
    assert "flex-shrink: 0;" in actions
    assert "margin-left: auto;" in actions


def test_the_card_head_pills_keep_one_scrollable_row_on_narrow_screens():
    css = APP_CSS.read_text(encoding="utf-8")
    mobile = css_block(css, "@media (max-width: 640px) {")

    pills = css_block(mobile, ".card-head .segmented {")
    assert "min-width: 0;" in pills
    assert "max-width: 100%;" in pills
    assert "flex-wrap: nowrap;" in pills
    assert "overflow-x: auto;" in pills
    assert "scrollbar-width: none;" in pills
    assert "display: none;" in css_block(mobile, ".card-head .segmented::-webkit-scrollbar {")


def test_the_heatmap_cells_grow_to_a_cap_and_center_but_never_shrink_below_the_minimum():
    css = APP_CSS.read_text(encoding="utf-8")

    scroll = css_block(css, ".heatmap-scroll {")
    assert "overflow-x: auto;" in scroll
    grid = css_block(css, ".heatmap-grid {")
    assert "display: flex;" in grid
    assert "flex: 1 1 auto;" in grid
    assert "justify-content: safe center;" in grid
    col = css_block(css, ".heatmap-col {")
    assert "flex: 1 1 14px;" in col
    assert "min-width: 14px;" in col
    assert "max-width: 26px;" in col
    cell = css_block(css, ".heatmap-grid .heat-cell {")
    assert "width: 100%;" in cell
    assert "aspect-ratio: 1;" in cell
    weeks = css_block(css, ".heatmap-weeks {")
    assert "display: flex;" in weeks
    assert "justify-content: safe center;" in weeks
    assert "flex: 1 1 14px;" in css_block(css, ".heatmap-weeks span {")
    assert "max-width: 26px;" in css_block(css, ".heatmap-weeks span {")


def test_the_avg_line_and_tip_have_their_own_styles():
    css = APP_CSS.read_text(encoding="utf-8")

    avg = css_block(css, ".chart-line.avg {")
    assert "stroke: var(--avg-line);" in avg
    assert "stroke-dasharray: 10 6;" in avg
    assert "stroke-width: 1.5;" in avg
    assert "opacity: 0.85;" in avg
    assert "background: var(--avg-line);" in css_block(css, ".legend-swatch.avg {")
    assert "pointer-events: none;" in css_block(css, ".chart-tip {")
    assert "fill: var(--surface);" in css_block(css, ".chart-tip-box {")
    assert "fill: var(--text);" in css_block(css, ".chart-tip-text {")
    assert "stroke: var(--surface);" in css_block(css, ".chart-dot {")
    assert "stroke-width: 1;" in css_block(css, ".chart-dot {")
    assert "pointer-events: all;" in css_block(css, ".chart-dot {")
    assert "pointer-events: none;" in css_block(css, ".chart-dot.avg {")
    active = css_block(css, ".chart-dot.chart-point-active {")
    assert "stroke: var(--text);" in active
    assert "stroke-width: 2;" in active
    outlier = css_block(css, ".chart-dot.outlier {")
    assert "fill: none;" in outlier
    assert "pointer-events: none;" in outlier
    assert "stroke: var(--danger);" in outlier


def test_the_custom_range_popover_is_a_toolbar_wide_card_hidden_in_print():
    css = APP_CSS.read_text(encoding="utf-8")

    card = css_block(css, ".range-popover {")
    assert "background: var(--surface);" in card
    assert "border: 1px solid var(--border);" in card
    assert "box-shadow: var(--shadow), var(--shadow-pop);" in card
    assert "padding:" in card
    assert "display:" not in card

    light = css_block(css, ":root {")
    assert (
        "--shadow-pop: 0 8px 24px rgba(16, 24, 40, 0.18), 0 2px 6px rgba(16, 24, 40, 0.12);"
        in light
    )
    dark = css_block(css, ':root[data-theme="dark"] {')
    assert "--shadow-pop: 0 8px 24px rgba(0, 0, 0, 0.55), 0 2px 6px rgba(0, 0, 0, 0.45);" in dark
    prefers = css_block(
        css_block(css, "@media (prefers-color-scheme: dark) {"),
        ':root:not([data-theme="light"]) {',
    )
    assert "--shadow-pop: 0 8px 24px rgba(0, 0, 0, 0.55), 0 2px 6px rgba(0, 0, 0, 0.45);" in prefers
    print_block = css[css.index("@media print {") :]
    assert "--shadow-pop: none;" in css_block(print_block, ":root,")

    popover_open = css_block(
        css,
        'body:has(#custom-range-popover:popover-open) button[popovertarget="custom-range-popover"] {',
    )
    assert "background: var(--surface);" in popover_open
    assert "color: var(--text);" in popover_open
    assert "font-weight: 600;" in popover_open
    assert "box-shadow: var(--shadow);" in popover_open

    toolbar = css_block(css, ".report-toolbar {")
    assert "anchor-name: --dash-toolbar;" in toolbar
    assert "position: relative;" in toolbar

    form = css_block(css, ".range-popover form {")
    assert "display: flex;" in form
    assert "flex-wrap: wrap;" in form
    assert "align-items: flex-end;" in form
    field = css_block(css, ".range-popover .range-field {")
    assert "display: flex;" in field
    assert "flex-direction: column;" in field

    anchored = css_block(css_block(css, "@supports (top: anchor(bottom)) {"), ".range-popover {")
    assert "position-anchor: --dash-toolbar;" in anchored
    assert "inset: auto;" in anchored
    assert "margin: 0;" in anchored
    assert "top: anchor(bottom);" in anchored
    assert "left: anchor(left);" in anchored
    assert "inline-size: anchor-size(inline);" in anchored
    assert "position-try-fallbacks: flip-block;" in anchored
    assert "right:" not in anchored
    assert "position-area" not in css
    assert "@supports not (top: anchor(bottom))" not in css
    assert "position: absolute" not in card

    print_block = css[css.index("@media print {") :]
    popover_print = css_block(print_block, "[popover] {")
    assert "display: none !important;" in popover_print


def test_the_category_dot_and_legend_styles_exist_for_every_category_class():
    css = APP_CSS.read_text(encoding="utf-8")

    assert "chart-band" not in css
    for cat, variable in (
        ("cat-ok", "success"),
        ("cat-low", "cat-low"),
        ("cat-elevated", "cat-elevated"),
        ("cat-stage1", "cat-stage1"),
        ("cat-danger", "danger"),
    ):
        assert re.search(
            rf"^\.chart-dot\.{cat} \{{\n  fill: var\(--{variable}\);\n\}}$", css, re.M
        ), cat
        assert re.search(
            rf"^\.legend-swatch\.{cat} \{{\n  background: var\(--{variable}\);\n\}}$", css, re.M
        ), cat


def test_the_theme_bootstrap_runs_before_the_stylesheet_is_requested():
    source = base_source()

    assert source.index("omron-data:theme") < source.index('rel="stylesheet"')


def test_the_rendered_page_puts_the_theme_bootstrap_before_the_stylesheet(client):
    body: str = client.get(reverse("login")).content.decode()

    assert body.index("omron-data:theme") < body.index("records/app.css")


def test_the_two_dark_palettes_declare_the_same_values():
    css = APP_CSS.read_text(encoding="utf-8")
    prefers = declarations(
        css_block(
            css_block(css, "@media (prefers-color-scheme: dark) {"),
            ':root:not([data-theme="light"]) {',
        )
    )
    pinned = declarations(css_block(css, ':root[data-theme="dark"] {'))

    assert "--bg: #12151a;" in pinned
    assert prefers == pinned


def test_the_theme_and_filter_storage_keys_keep_the_omron_data_namespace():
    theme = static_source("theme.js")
    filters = static_source("filters.js")

    assert '"omron-data:theme"' in base_source()
    assert '"omron-data:theme"' in theme
    assert '"omron-data:filter-focus"' in filters
    assert theme.count("window.localStorage.getItem(KEY)") == 1
    assert theme.count("window.localStorage.setItem(KEY, value)") == 1
    assert "sessionStorage" not in theme
    assert re.findall(r"sessionStorage\.(?:getItem|setItem|removeItem)\(storageKey\)", filters)


def test_every_storage_call_in_the_filter_and_scroll_scripts_is_guarded():
    for name in ("filters.js", "scroll.js"):
        lines = static_source(name).splitlines()
        unguarded = [
            line
            for index, line in enumerate(lines)
            if "sessionStorage." in line
            and not any("try {" in earlier for earlier in lines[max(0, index - 4) : index])
        ]

        assert unguarded == [], f"{name} reaches storage outside a try block"


def test_the_confirm_button_takes_its_busy_label_from_the_template():
    script = static_source("submit-once.js")
    preview = (TEMPLATES / "records" / "import_preview.html").read_text(encoding="utf-8")

    assert "button.dataset.doneLabel" in script
    assert "Importing" not in script
    assert "pageshow" in script
    assert "data-done-label=\"{% translate 'Importing…' %}\"" in preview


def test_the_print_block_never_pushes_a_report_card_onto_a_page_of_its_own():
    css = APP_CSS.read_text(encoding="utf-8")
    print_block = css[css.index("@media print {") :]

    assert ".report-card" not in print_block
    assert "break-inside: avoid" in print_block


def test_every_loaded_template_library_exists_in_an_installed_app():
    available = set(get_installed_libraries())
    loaded = set()
    unknown = {}

    for path in template_files():
        for match in LOAD.finditer(path.read_text(encoding="utf-8")):
            for name in match.group(1).split():
                loaded.add(name)
                if name not in available:
                    unknown.setdefault(path.name, set()).add(name)

    assert loaded
    assert loaded <= available
    assert unknown == {}


def test_no_template_or_static_file_reaches_out_to_an_external_url():
    offenders = {}

    for path in [*template_files(), *static_files()]:
        if path.suffix not in {".html", ".css", ".js", ".svg"}:
            continue
        text = path.read_text(encoding="utf-8")
        found = URL.findall(XMLNS.sub("", text))
        if found:
            offenders[path.name] = found

    assert offenders == {}


def test_the_only_external_links_a_rendered_page_carries_reach_this_project(client):
    body: str = client.get(reverse("login")).content.decode()

    assert f'<a href="{REPOSITORY_URL}" rel="noreferrer">GitHub</a>' in body
    assert f'<a href="{RELEASES_URL}" rel="noreferrer"' in body
    assert set(URL.findall(body)) == {REPOSITORY_URL, RELEASES_URL}


@override_settings(DEBUG=False)
def test_the_asset_tag_returns_a_plain_url_when_debug_is_off():
    url = asset("records/app.css")

    assert url == "/static/records/app.css"
    assert "?" not in url


@override_settings(DEBUG=True)
def test_the_asset_tag_stamps_the_modification_time_when_debug_is_on():
    found = finders.find("records/app.css")

    assert found
    assert asset("records/app.css") == f"/static/records/app.css?v={os.stat(found).st_mtime_ns}"


def test_every_static_file_a_template_references_exists():
    referenced = {}

    for path in template_files():
        for match in ASSET_TAG.finditer(path.read_text(encoding="utf-8")):
            referenced.setdefault(match.group(2), set()).add(path.name)

    assert referenced
    assert {name: where for name, where in referenced.items() if finders.find(name) is None} == {}


def test_num_renders_an_em_dash_for_a_missing_value():
    assert num(None) == "—"
    assert num("") == "—"
    assert num("not a number") == "—"


def test_a_decimal_comma_is_not_silently_misread():
    assert num("72,4") == "—"
    assert num("1 234,5") == "—"


def test_num_survives_nan_and_infinity():
    assert num(Decimal("NaN")) == "—"
    assert num(float("nan")) == "—"
    assert num(Decimal("Infinity")) == "—"
    assert num(float("-inf")) == "—"
    assert num("Infinity", 2) == "—"


def test_num_groups_thousands_and_honours_the_asked_for_decimals():
    assert num(Decimal("1234.5")) == "1,234.5"
    assert num(Decimal("1234.500")) == "1,234.5"
    assert num(Decimal("1234.5"), 2) == "1,234.50"
    assert num(Decimal("0.005"), 2) == "0.01"
    assert num(Decimal("100")) == "100"


def test_num_keeps_an_unrepresentable_magnitude_brief():
    for value in ("1E+999999", "-1E+999999", "1E-999999"):
        text = num(value)

        assert num(Decimal(value)) == text
        assert len(text) < 20
        assert re.search(r"\d{20}", text) is None


def test_num_still_renders_an_ordinary_value_and_a_grouped_one():
    assert num(Decimal("3365")) == "3,365"
    assert num(Decimal("3365"), 1) == "3,365.0"
    assert num(Decimal("0.0004")) == "0.0004"
    assert num(Decimal("72.4")) == "72.4"


def test_axis_unit_keeps_the_percent_tight_and_spaces_every_other_unit():
    assert axis_unit("") == ""
    assert axis_unit(None) == ""
    assert axis_unit("%") == "%"
    assert axis_unit("kg") == " kg"
    assert axis_unit("mmHg") == " mmHg"
    assert axis_unit("/min") == " /min"


def test_isodate_renders_the_day_or_the_minute_and_passes_other_values_through():
    moment = datetime(2024, 6, 10, 8, 30, 15, tzinfo=UTC)

    assert isodate(moment) == "2024-06-10 08:30"
    assert isodate(moment, "day") == "2024-06-10"
    assert isodate(date(2024, 6, 10)) == "2024-06-10"
    assert isodate("10 June 2024") == "10 June 2024"
    assert isodate(None) == "—"


def test_elided_pages_keeps_the_ends_and_elides_the_middle():
    pages = Paginator(range(100), 10)

    assert list(elided_pages(pages.page(5))) == [1, pages.ELLIPSIS, 4, 5, 6, pages.ELLIPSIS, 10]
    assert list(elided_pages(pages.page(1))) == [1, 2, pages.ELLIPSIS, 10]
