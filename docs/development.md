# Development

Local setup and the checks a change has to pass. The project is a Django application with a
parser that has no Django imports (`parsing/`), the models, importer, management commands
and JSON API (`records/`), settings and the WSGI entry point (`omron_data/`), and a test
suite that builds every fixture synthetically. Python is pinned by `.python-version` and
`uv` installs it.

## Setup

From the repository root, install the dependencies and configure the local environment
before running Django commands.

```sh
uv sync
export OMRON_DEBUG=true
export OMRON_SECRET_KEY="$(uv run python -c 'import secrets; print(secrets.token_urlsafe(48))')"
uv run python manage.py migrate
uv run python manage.py collectstatic --noinput
```

Debug mode supplies a fixed development key if `OMRON_SECRET_KEY` is unset. The default
allowed hosts are `127.0.0.1` and `localhost`.
`OMRON_TIME_ZONE` decides the zone the export's wall-clock timestamps are read in and the
zone every date is rendered in, and it defaults to `Europe/Stockholm`. The default database
is `.data/db.sqlite3` and the default static directory is `staticfiles/`; both are
gitignored.

The test suite supplies its own settings through `tests/settings.py`, so `uv run pytest -q`
needs no environment and never touches `.data/`.

To load an export and issue an API token for its owner, run these commands in the same shell.

```sh
uv run python manage.py import_omron /path/to/exports --owner alice --create-user
uv run python manage.py make_token --owner alice --name laptop
```

You can add `--dry-run` to preview the import. Run the import without that flag to save
the account and readings before issuing a token. See [command-line usage](usage.md#from-the-command-line).

For browser sign-in, set a password with `uv run python manage.py changepassword alice`.
To create an account before you have an export, use `uv run python manage.py createsuperuser`.

Start the app with the same entry point the image uses.

```sh
uv run python -m tools.serve
```

The entry point verifies the data directory, applies migrations and serves on `OMRON_PORT`
(8000) with `OMRON_THREADS` workers (8). Debug mode binds to `127.0.0.1`, so the default
local URL is `http://127.0.0.1:8000`. Production mode binds all interfaces and requires
`OMRON_TRUSTED_PROXY` at startup. See [Proxy headers](deployment.md#proxy-headers).

`collectstatic` puts the stylesheets and scripts where the server looks for them.
See [Static files and the read-only root](deployment.md#static-files-and-the-read-only-root).

## Language and the Swedish catalogue

The interface is English and Swedish. `UiLocaleMiddleware` in `omron_data/middleware.py` reads the
language from the `django_language` cookie alone: `Accept-Language` is ignored, a missing or
unsupported cookie means English, and `/admin/` and `/api/v1/` are forced to English. It sets
`Content-Language` on every page and API response and adds `Vary: Cookie` to the responses that
actually vary by the cookie.

GNU gettext is not installed here or in the image, so there is no `makemessages` and no
`compilemessages`: the catalogue is maintained by hand in `locale/sv/LC_MESSAGES/django.po` and
compiled with `tools/compile_translations.py`, which uses `polib`. Only the `.po` is in Git and
`*.mo` is ignored.

```sh
uv run python tools/compile_translations.py          # writes the .mo beside the .po
uv run python tools/compile_translations.py --check  # reports and writes nothing
```

Run the compiler after `uv sync` and after every catalogue edit, then restart a running server so
it reloads the new `.mo`. `--check` writes nothing and fails on a fuzzy, untranslated or
placeholder-mismatched entry, on a plural entry missing one of the forms the catalogue's own
`Plural-Forms` header requires, and on a translation that swaps a `%(name)s` placeholder for a
`{name}` field, because the check compares each placeholder's syntax, name and conversion type,
and the conversion types of positional placeholders in order, so `%(count)d` where the source has
`%(count)s` is a mismatch as well; CI runs it, and the build compiles the catalogue with the same
refusal. `tests/test_translations.py` extracts every marked message from the Python and the
templates and fails when one has no Swedish translation, when the catalogue carries an entry
the source no longer marks, or when a `gettext` call takes its message from a variable, which
would hide the string from the extraction. Adding a translated string means adding its entry to
the `.po`. The
suite compiles the catalogue into a temporary directory of its own, so `uv run pytest -q` renders
Swedish from a clean checkout without a local `.mo`. `uv run python manage.py check` warns when a
catalogue has no compiled sibling or when the `.mo` is older than the `.po` it came from, and
`--tag translation` narrows it to that check alone, so a working copy that forgot the compile says
so instead of rendering English under a Swedish language header. `runserver` shows the same
warning at startup; nothing in a deployed container runs the check, see
[Language](deployment.md#language).

## Commands

Run from the repository root:

| Command | What it checks |
| --- | --- |
| `uv sync` | Installs the locked dependencies, including the `dev` group |
| `uv run python manage.py migrate` | Applies the migrations to the local database |
| `uv run pytest -q` | The whole suite |
| `uv run ruff check .` | Lint, with the rule set in `pyproject.toml` |
| `uv run ruff format --check .` | Formatting, 100 columns |

Three more worth running before a pull request or a release, all runnable the same way:

| Command | What it checks |
| --- | --- |
| `uv run python manage.py check` | Django's own system checks |
| `uv run python tools/check_production.py` | That the installation is ready to serve: `OMRON_DEBUG` off, a declared trusted proxy, `OMRON_ALLOWED_HOSTS` no longer the `127.0.0.1,localhost` default the reverse proxy cannot reach, a writable database directory and no pending migration. A missing or placeholder secret is refused by `omron_data/settings.py` when it is imported, before any command runs |
| `uv run python tools/check_no_private_data.py` | That the working tree carries no private data |

## Releasing

A release is an annotated `X.Y.Z` tag on `main` with a clean working tree; pushing the tag
triggers `.github/workflows/release.yml`, which builds, attests and publishes the image and
then creates the GitHub Release for that tag with GitHub generated notes, which is what the
release badge in `README.md` resolves against. The run refuses a tag whose commit has no
successful CI push run on `main` and a tag that is not new, such as a moved or reused one,
and it skips a tag deletion, so only a tested commit can carry a release and re-running the
workflow finishes a release whose image is already published. The workflow that runs is the
copy on the tagged commit, so `.github/workflows/promote-latest.yml` runs from the default
branch after every release run and reconciles `latest` to the highest published version.

`tools/tag_release.ps1` creates the tag on a clean `main` that is already pushed to `origin`,
bumping the patch version of the latest stable tag unless `-Version X.Y.Z` is given, and `-Push`
pushes it:

```powershell
pwsh tools/tag_release.ps1 -Push
```

It is a host-side maintainer script and is not copied into the image.

That tested-commit requirement is why `.github/workflows/dependabot-auto-merge.yml` merges with
the `AUTOMERGE_TOKEN` Dependabot secret: a fine-grained token limited to this repository with
`contents: write` and `pull requests: write`. A merge made with `GITHUB_TOKEN` starts no push
workflow, so its commit reaches `main` with no CI push run and then cannot carry a release.
Actions secrets are not visible to workflows that Dependabot triggers, so the token belongs
under Dependabot secrets, and without it that job fails before merging.

## Container development

`compose.development.yaml` is a standalone development stack. It builds the `development`
target of the Dockerfile, publishes `127.0.0.1:8030` only, needs no `.env`, and bind-mounts
your working copy at `/app`:

```sh
docker compose -f compose.development.yaml up --build
```

That target carries the dependencies but no application code, because the bind mount
provides the code; it sets `OMRON_DEBUG=true`, keeps the database at `.data/db.sqlite3` and
the collected static files in `staticfiles/` inside your working copy, and runs
`collectstatic`, `migrate` and the Django development server on start. It runs as uid 1000
with every capability dropped and `no-new-privileges`, so a file it creates is owned by
1000 on the host. Rebuild after a dependency change so the virtual environment baked into
the image is refreshed.

It also compiles the translation catalogue at startup, after the bind mount has put your
working copy at `/app`, so an edited `.po` needs a restart and no rebuild.

## Layout

| Path | Contents |
| --- | --- |
| `omron_data/` | Settings, URLs, the locale and security-header middleware, WSGI entry point, context processors |
| `parsing/` | The OMRON connect report parser, with no Django imports |
| `records/` | Models, metric registry, importer, management commands, JSON API, pages |
| `templates/` | The shell, the pages and their partials |
| `records/static/records/` | The stylesheet and the scripts, copied to `staticfiles/` by `collectstatic` |
| `locale/sv/LC_MESSAGES/django.po` | The Swedish catalogue, maintained by hand and compiled to a `.mo` that Git ignores |
| `tests/` | Parser, import, page and API tests with synthetic fixtures |
| `tools/` | The operational scripts that ship inside the image |
| `docs/` | This documentation |

On the database: `records/db.py` switches every file database to write-ahead logging on
connect, so while the database is open an `omron.sqlite3-wal` and an `omron.sqlite3-shm`
sit next to it and the newest committed rows live in the `-wal` file; the same module sets
`synchronous=NORMAL`, and the 20-second busy timeout in `omron_data/settings.py` means a
second writer waits for the first rather than failing with "database is locked". That is
why a backup uses SQLite's online backup API rather than a file copy — see
[why not copy the file alone](backup-and-recovery.md#why-not-copy-the-file-alone).

## The chart convention

A chart is computed in Python, never in a template. `records/reports.py` turns a list of
points into **one dict** and `templates/partials/report_chart.html` renders that dict; no
page computes a coordinate, and no template does arithmetic.

- `bar_chart(points, ...)` and `line_chart(lines, ...)` return the same frame: `kind`,
  `width`, `height`, `left`, `right`, `top`, `bottom`, `plot_bottom`, `plot_width`,
  `right_edge`, `ticks`, `xlabels`, `aria_label` and `empty`, plus `bars` for a bar chart.
  A line chart's frame also carries `y_min`, `y_max` (the resolved domain), `max_gap` and
  `lines`; every line carries `label`, `title`, `class`, `segments`, `dots` and `marks`.
  `bar_chart` takes an optional `label_of(point)` to override the bucket labels in both the
  bar `<title>`s and the x tick labels — the weekday chart uses it to label its seven bars
  Mon–Sun. A single-point line is never dropped: its one-point segment is invisible, but the
  lone dot still renders (a zero-point line is the only one skipped, so an empty series
  never reaches the legend).
  Both take an optional keyword `height=None`: the default frame is a 720 × 240 viewBox
  (`CHART_HEIGHT`) with three labelled y ticks, and the report card builders pass
  `height=TALL_CHART_HEIGHT` (380) so every chart on a dedicated reports page renders a
  720 × 380 viewBox — except the readings-per-weekday chart, which keeps the default frame —
  and the returned `height` is the value actually used, and the SVG scales
  responsively (`width: 100%; height: auto`, so no CSS caps it).
- **Units are raw in Python and spaced once in the template layer.** `bar_chart` and
  `line_chart` take the raw unit (`"kg"`, `"%"`, `"mmHg"`), `_tick_label` appends it through
  the `axis_unit` filter in `records/templatetags/formatting.py` — `%` stays tight, every
  other unit gets one leading space, an empty unit stays empty — and the same filter is used
  in the markup wherever a unit follows a value. `_metric_value_text(unit, value)` in
  `reports.py` formats a value with the per-unit precision map (`mmHg` 0, `kg` 1, `%` 1,
  `°C` 1) plus that unit, and is what card heads, chart notes and table rows use, so a
  rendered number never shows raw float precision.
- **Display numbers follow the language; machine-readable values do not.** `num` in
  `records/templatetags/formatting.py` formats through Django's `number_format` with
  `force_grouping=True`, so one value reads `1 234,5` in Swedish and `1,234.5` in English, and
  the chart ticks, card heads, deltas and table cells all go through it. Anything a browser or a
  script reads back stays unlocalised — SVG coordinates keep `width="9.25"` and the upload card
  keeps `data-max-bytes="..."`, so a Swedish page never renders a decimal comma where a number
  is a number. Table cells and API responses keep ISO dates; the short dates in report and
  chart copy take their month and weekday names from the catalogue.
- **Domains.** A bar chart keeps a zero baseline, because every bar left on the page is a
  count and a bar is a magnitude from zero, and `_even_top` rounds the top of that axis up to
  an even number so the middle gridline of a count axis is a whole count (`1` ticks
  `0, 1, 2`, `5` ticks `0, 3, 6`) instead of `maximum / 2` in half readings. A line chart
  derives its domain from the data —
  `lo = min(values + [y_min])`, `hi = max(values + [y_max])` — and `nice_domain` pads it
  outward to a round step (`nice_step` over 1, 2, 2.5, 5, 10 × 10^e) with an even number of
  steps, so the three ticks land at `y_min`, the middle and `y_max`, all multiples of the
  step. A truncated line axis is legitimate when the story is change over time, so both end
  ticks stay on the chart and the numbers stay behind *Show the numbers*; a flat series gets
  a span of `max(abs(value) * 0.1, 1.0)` so the domain never degenerates. For units whose
  `UNIT_PRECISION` is 0 (`mmHg`, `/min`, `kcal`, `ohm`) `line_chart` calls
  `nice_domain(lo, hi, integer=True)`, which skips the fractional 2.5×10⁰ step candidate in
  `nice_step` and never returns a step below 1, so the y ticks are whole numbers.
- **Segments, dots, marks and per-point tones.** A line splits into `segments` wherever
  consecutive x differ by more than `max_gap` (x is days from the range start) or a y is
  `None`; a single-point segment still produces a dot. `dots_all` on a line draws a dot per
  point, and the dot's shape follows the series class — `series-1` a circle, `series-2` and
  `series-4` a rect, `series-3` a polygon — so colour-vision-deficient readers can tell the
  series apart by shape as well as hue, and the line styles differ by dash pattern
  (`series-2` and `series-4` dashed, `series-3` dotted, an `avg` line stroked in its own
  `--avg-line` slate colour, dashed `10 6`, thinner at 0.85 opacity, with a matching
  `.legend-swatch.avg`, so it stays distinct from every series colour at small widths). A point
  may also be a 3-tuple `(x, y, tone)`, and the tone becomes the dot's extra class —
  `cat-ok`/`cat-warn`/`cat-danger` for the blood-pressure AHA categories — combined with
  `dot-latest` on the emphasised last dot; a 4-tuple `(x, y, tone, title)` also carries a
  human label per point, which becomes that dot's `<title>` (for example
  `25 Nov 2026 08:00 — Systolic 141 mmHg`). Every drawn line carries its label as `title`,
  rendered as a `<title>` inside each `<polyline>`, so hovering the line names the series. The
  `<svg>` itself is the single tab stop (`tabindex="0"`, it already carries the `aria-label`);
  dots and marks carry no tabindex — `chart-tips.js` moves an internal active point across the
  navigable markers (`.chart-dot:not(.avg):not(.outlier)`, `.chart-bar` — decorative outlier
  rings and average markers are skipped, and the tip hides when the active point has no
  `<title>`) with the arrow keys (Home/End jump to the ends) and marks it with
  `.chart-point-active`. A line may carry `marks` — outlier readings —
  rendered as decorative `chart-dot … outlier` rings (`fill: none; pointer-events: none`, no
  `<title>`, so the category-coloured dot underneath keeps the hover and AT text); a mark whose
  fourth element is true draws as `outlier-crisis` with a thicker ring, which the blood-pressure
  card sets for a crisis reading. A `references` tuple of `(value, label)` pairs draws one
  dashed horizontal line per value that falls inside the axis, and `line_chart` drops the ones
  the domain does not reach (`BP_REFERENCES` is 130 and 80). The
  `<svg>` only gets `tabindex="0"` when the chart actually has markers (any bars, or lines with
  dots), and `chart-tips.js` no-ops on keydown when there are none. The blood-pressure category
  thresholds are data in `records/models.py` (`REFERENCE_BANDS`), never hex in Python, and each
  band also carries a `tone` class (`cat-elevated` / `cat-stage1` / `cat-danger`, with `cat-ok`
  below 120 and `cat-low` under the low thresholds) that `_reference_tone`, `_diastolic_tone`
  and the category legend use for the dot and legend-swatch fills, so all five AHA categories
  are visually distinct and no two legend swatches share a colour; dots get a thin
  surface-coloured halo stroke so the fill reads clearly. `_reference_tone`, `_diastolic_tone`,
  the outlier filters and `_category_rank` all classify `_whole(value)`, never the raw decimal,
  so a `129.5` that prints as `130` also colours, rings and reads as stage 1. Systolic and diastolic are paired by
  timestamp and both dots of a reading get the higher category (`_category_rank` +
  `RANK_TONES`), with the pair and category name in the dot's `<title>` (`141/92 mmHg —
  Stage 2`); single-component readings fall back to their own value's band. The
  y domain derives from the data (and any explicit `y_min`/`y_max`) alone, so colouring a
  point never moves the axis.
- Geometry is pure Python and stays finite: coordinates are rounded to two decimals, and a
  non-finite or missing value plots as `0` rather than `nan`.
- A bucket that only partly overlaps the range carries a note in the dict, but only the
  bucket that contains today and has not run out yet (`end == today` and its last day later
  than that, `partial`/`in_progress`) renders as `bar-partial`; a week that ends today is
  complete, and a bucket truncated by the range start
  keeps its `partial <bucket>, N of M days` note in the bar's `<title>` and table row yet
  renders solid. The note becomes the bar's `<title>`, which is how a partial period is
  explained without a legend.
- **Tick labels omit the year** unless the range crosses a year boundary and the tick lands in
  January (`multi_year` on `_day_ticks` and `_tick_bucket_label`); full dates with the year
  stay in tooltips and tables. X tick labels anchor `start` on the first tick and `end` on the
  last (`middle` in between), so the edge labels never clip outside the card.
- **Colours come from CSS only.** Neither the Python nor the partial writes a colour: the
  only paint attribute is `fill="none"` on a polyline. The partial emits classes
  (`chart-bar`, `bar-partial`, `chart-line`, `series-1` to `series-4`, `avg`, `chart-dot`,
  `outlier`, `dot-latest`, and the category tones `cat-ok`/`cat-warn`/`cat-danger` on dots
  and `legend-swatch`es) and the palette lives in `records/static/records/app.css` — one
  variable per series (`--accent`, `--success`, `--warning`, `--series-alt`, plus `--danger`
  for the tones) declared for the light, both dark and the print palettes, each keeping at
  least 3:1 contrast on the card surface — so both themes and the print stylesheet get a
  readable chart for free.
- The SVG carries `role="img"`, a non-empty `aria-label` and a `<title>` per bar, line, dot
  and mark, so a screen reader and a printed page get the numbers even without hover. Each
  SVG also ends with a hidden `.chart-tip` group (a rect and a text); `records/chart-tips.js`,
  loaded via `{% block scripts %}` on all six report templates, listens for
  `mouseover`/`focusin` on `.chart-dot`, `.chart-bar` and `.chart-line`, shows the tip above the
  shape with its child `<title>` text clamped inside the viewBox (flipping below near the top),
  and hides it again on `mouseout`/`focusout` — the native `<title>` stays as the fallback. The
  line chart renders all polylines in a `<g class="chart-lines">` first and every dot and mark in
  a separate `<g class="chart-dots">` after it, with `pointer-events: all` on `.chart-dot`, so at
  line crossings the dots always win pointer events over the strokes and the tooltip fires on
  the dot, not the line. Average-line markers (`.chart-dot.avg`) set `pointer-events: none`,
  so a lone rolling-average marker at the same coordinates as a reading never swallows its
  hover.
- The card builders (`_blood_pressure_card`, `_weight_card`, `_composition_card`,
  `_consistency_card`, `_weekly_card`, `_weekday_card`) sit on top of those
  two functions. `_rolling_average(points, minimum=1)` is a single pass: points are grouped by
  day, sorted once, and a `deque` with a running sum keeps the trailing 7-day window, averaging
  every reading day from the first one on unless the caller raises `minimum`, as the
  blood-pressure card does with `AVERAGE_READINGS` (3) so a single reading is never called an
  average; that card also feeds it complete pairs only, falling back to the metric's own series
  when the window holds no pair at all; an `avg` line only breaks where `max_gap` splits it.
  `_consistency_card` always grids the same strip: `HEATMAP_WEEKS` (53) whole Monday-to-Sunday
  columns — a year and a week — running from the Monday 370 days before the Sunday of the week
  that holds the resolved end. That strip ends on or up to six days after the resolved end, so a
  preset range shows the year and a week up to the Sunday of the current week while a custom
  range ending in the past shows the year and a week up to the Sunday of that week, whatever
  range is selected. A cell is active when its day is on or before `min(grid_end, today)`, which
  leaves the trailing days of the current week blank but paints a past-ending strip whole, and
  the card reads its counts to that day. `_fetch_window` returns the strip end rather than the
  resolved end, so the DB fetch covers those days too (every other card still filters with
  `_in_window` over its own resolved range, and the last-reading lookback reads only days up to
  the resolved end); `HEATMAP_DAYS` (`HEATMAP_WEEKS * 7`) stays the start bound. The selection is
  not the grid but a highlight inside it: the card flags `highlighted` when either bound of the
  selection falls inside the strip, `resolved["start"] > grid_start or resolved["end"] <
  last_active`, and only then does every active day outside `[start, end]` render `is-dimmed` —
  dimming is the whole highlight, there is no separate
  selected marker — and one note under the grid names the highlighted period. `days`, `readings`,
  `window_label`, the summary and the table all describe the painted strip,
  `period_label(grid_start, min(grid_end, today))`, never the toolbar's range. A reading is one
  measurement moment, not one row: `_range_readings` keys the points it returns by `at`, so the
  systolic, diastolic and pulse rows a cuff press writes at one timestamp count once, and the
  heatmap level, the weekly and weekday bars and the `readings_total` on every page that uses it
  all mean the same thing.
  Date arithmetic that can approach `date.min` (`resolve_range`'s previous-window subtraction,
  `_bucket_start`, `_fetch_window`, the strip's start) goes through `_days_before`, which
  clamps to `date.min` instead of raising `OverflowError`. The consistency page stacks the heatmap card
  (`_consistency_card`, full width like the blood-pressure and weight pages, rendered
  unconditionally once the owner has any reading at all — not on a flag such as the removed
  `has_heatmap`, because an empty strip is exactly the evidence of the gap — with the notice for
  an empty selection above the strip, while the weekly and weekday cards stay inside the
  non-empty branch because they follow the selection. The card has a heading row above the grid
  labeling week columns by their week-start date, thinned to every `step`-th column (`step = max(1, ceil(columns / 8))`, eight headings at most on
  the 53-column strip, so labels never sit on adjacent columns), and the grid stretches to the
  card width — each week is a `.heatmap-col` flex column (`flex: 1 1 14px; min-width: 14px`)
  of square `.heatmap-grid .heat-cell`s (`aspect-ratio: 1`), so cells grow with the card up to a
  26px `max-width` and the grid centers itself (`justify-content: safe center`) when narrower,
  while the whole grid scrolls horizontally in `.heatmap-scroll` once the 53 columns no longer
  fit the 14px minimum, with the `.heatmap-weeks` heading row stretching the same way and Mon–Sun
  labels on the left) above a `.report-grid` holding the
  `_weekly_card` and `_weekday_card` side by side, both on the tall 380 frame.
  `_weekly_card` bounds itself before allocating anything: `_bucket_count` counts the buckets of
  the resolved range arithmetically, and only when that exceeds `MAX_BAR_BUCKETS` (54) weeks
  does it switch to month buckets (`partial_buckets(..., "month")`), clamping the window to the
  most recent 54 months if even that exceeds 54. That cap is its own number, one bucket above the
  53-week heatmap strip, so the bar aggregation and the grid geometry never move together by
  accident — the full weekly bucket map is never built for
  a long range (`resolve_range` no longer carries one), the heading and table caption switch to
  "Readings per month", and an `aggregate_note` sits under the chart.
  `_day_start` converts local midnight to UTC itself and clamps to `datetime.min` UTC on
  overflow, so a `date.min` bound can never raise while preparing a query. Drill-down charts
  (`build_metric_report`) draw a dot per point (`dots_all`) with a per-point `<title>`, so
  every chart's tab stop is useful. When the combined composition table is capped, the notice
  links both metrics' readings views (`/readings/?metric=…&from=…&to=…`) instead of one
  combined link.
  `_composition_card` draws the two percentage metrics in `COMBINED_COMPOSITION` (body fat
  and skeletal muscle) together on one shared percent axis when the selected metric is one
  of them — a `series-1` and a `series-4` line, so colour, dash pattern and dot shape all
  differ, each followed by its `_rolling_average()` line (`series-1 avg` / `series-4 avg`,
  dashed thinner, named in the legend) — and otherwise delegates to
  `_single_metric_card(series, metric, resolved)`, which returns the chart, legend, rows, counts
  and links for one metric plus its own `series-2 avg` 7-day-average line without deciding the
  note: the composition page attaches its own percentage note and the weight page attaches the
  BMI one, so the same card serves the weight page's *BMI* pill — it is body_weight's neighbour,
  not a composition metric. Only `METRIC_DOMAINS` holds a fixed display domain (visceral fat,
  resting metabolism, impedance); the metrics added to the switcher later have none and scale to
  the readings of the selected window. Both branches return the card's `chart` dict plus its
  `rows` for the table behind *Show the numbers*, capped at `CARD_ROW_LIMIT` most recent rows
  with a `rows_total` and a `rows_url` for the full list.
  `_report_scaffold(owner, params, today, active, nav_metric="")` builds the shared page context — `parse_report_params` reads `range`, `metric` and the ISO dates `from`/`to`
  (invalid ones become `None`); `resolve_range` resolves them: `custom` uses `from`/`to` as
  the window, clamps the end to today, falls back to `DEFAULT_RANGE` when they are missing,
  invalid or reversed, and records the equal-length window immediately before `from` as
  `previous` for the pages that compare against it (the previous-window subtraction is
  guarded by `_days_before`, so a `from` near `date.min` cannot raise `OverflowError`);
  `RANGE_DAYS` drives the day-based keys; the range options (`RANGE_KEYS`, `7d` first, `custom` last) come
  with `custom_from`/`custom_to`/`query_metric` for the shared toolbar partial
  (`templates/partials/report_toolbar.html`, included by all six report templates:
  the range pills, where Custom is a `popovertarget` button that opens the
  `custom-range-popover` popover — a GET form with the hidden `range=custom` (plus `metric`
  when the query carries one), the two date inputs and the Apply button laid out in one row —
  opened at the full width of the toolbar bar and aligned under it (the toolbar carries
  `anchor-name: --dash-toolbar` and the popover anchors to it with `top: anchor(bottom)` and
  `left: anchor(left)` plus `inline-size: anchor-size(inline)`, so the explicit width makes
  it stretch exactly to the bar width while staying aligned under its left edge; browsers
  without anchor positioning keep the UA-centered popover, so no fallback repositions it). The
  popover is elevated with a layered
  `box-shadow: var(--shadow), var(--shadow-pop)` — `--shadow-pop` is a stronger shadow in the
  light and both dark palettes and `none` in print — and while it is open the Custom button
  takes the `.is-current` look via
  `body:has(#custom-range-popover:popover-open) button[popovertarget="custom-range-popover"]`,
  with `scroll.js` syncing the button's `aria-expanded` from the popover's `toggle` event. At
  `max-width: 640px` the toolbar keeps a single row: the pills container scrolls horizontally
  (`flex-wrap: nowrap` on the toolbar and the `.segmented`, `overflow-x: auto` with a hidden
  scrollbar and `scroll-snap-type: x proximity` on `.report-toolbar-range`) and *Print* stays
  right-aligned and unshrunk, so the page never overflows horizontally; the
  composition switcher (`COMPOSITION_SWITCHER`: one *Body fat & muscle* pill for the
  `COMBINED_COMPOSITION` pair, marked current for either of its two `?metric=` values, plus the
  six single-metric pills — *Visceral fat*, *Resting metabolism*, *Impedance*, *Body water*,
  *Fat mass*, *Body temperature* — all of them members of `COMPOSITION_METRICS`, the tuple that
  validates `?metric=` and feeds the cookie; the weight page's own `WEIGHT_METRICS`
  (`body_weight`, `bmi`) switches between the weight card and a single-metric BMI card the same
  way), the
  `report_nav` sub-navigation (whose links keep `range` — and, for a custom range, `from`/`to` —
  via `filtered_url` and `_range_query`; only the *Body composition* item carries `metric`, because
  a metric on the weight address is what the redirect below answers, and only when the page's own
  address carried one — from the query, or from the `nav_metric` the drill-down passes because its
  own address carries the metric in the path — so the remembered metric in the cookie is not
  overridden) and the window
  bookkeeping. No report page carries a back link to the overview any more: every report
  template's page head starts with its `h1`, and the *Overview* item in the sub-navigation above
  it is the way back. Each of the six report templates loads
  `records/print.js` and `records/scroll.js` in its `{% block scripts %}`; `scroll.js` stores
  `window.scrollY` under `omron-scroll:<pathname>` in `sessionStorage` when a link to the same
  path is clicked and restores it on `DOMContentLoaded`/`pageshow`, so switching range pills
  or composition pills does not jump back to the top, and before that it centres every
  `.segmented` row that overflows on its `.segmented-item.is-current`, so a metric picked from
  the right-hand end of the row is still visible after the page reloads — and
  `build_reports(owner, params, today)` (overview: four cards of numbers — blood
  pressure, weight, body composition, imports),
  `build_report_weight(...)` (the weight card, or the BMI card when `?metric=bmi`, plus its
  `WEIGHT_METRICS` pills),
  `build_report_composition(...)` (the composition card and its metric pills),
  `build_report_consistency(...)` (heatmap + weekly + weekday cards) and
  `build_metric_report(owner, metric, params, today)` (drill-down; `metric == PANEL` is
  special-cased to the blood-pressure panel page, and `body_weight` gets a second,
  `series-2 avg` 7-day-average line with a legend and an `average` column) assemble the whole
  page context without a request object, so a page test and a shell check can call them
  directly. The drill-down builds on that same scaffold instead of repeating it: it passes its own
  nav item and composition metric, so it shares the toolbar dates, the range options, the metric
  pills and the sub-navigation with every other report page — and therefore offers the same
  custom-range dates, even for an account that holds no readings at all, where both pages fall
  back to `_toolbar_dates(None, today)` — and overrides only what genuinely differs: the metric,
  its label and its unit, plus the point-derived `chart`, `legend`, `rows`, `extremes`,
  `has_points`, `range_empty`, `readings_total` and `lede`. `report_weight` answers a request whose `metric` is a composition metric with a
  redirect to `report_composition`, keeping the window and the metric, so a link written before
  the two pages were split still finds its chart; `report_composition` remembers the chosen
  metric in the `omron_composition_metric` cookie (a year, `httponly`, `Lax`, secure except in
  development) and uses it when the URL carries none, so leaving the page and coming back shows
  the same chart. The overview draws nothing of its own and calls none of the card builders —
  the section pages already chart exactly this data — so `build_reports` is three small summary
  helpers over the series and the resolved window: `_bp_summary(series, resolved)` pairs each
  systolic reading with the diastolic one stored at the same moment, and returns the latest
  pair with `_pressure_text` and `_bp_category`, the first-to-latest change of the systolic
  value as `delta(..., suffix=" mmHg", precision=0, harm="up")`, the mean of those pairs with
  its own category under `average` (left `None` for a single pair, which `latest` already
  names), the number of pairs and the window; `_weight_summary(series, resolved)` returns the latest weight through
  `_kg_text` with the first-to-last change in kilograms (`harm="none"`) and the same count and
  window; `_composition_summary(series, resolved)` returns one row per metric in
  `COMBINED_COMPOSITION` with `_pct_text`, its own first-to-last change in percent
  (`harm="none"`), spoken as `percentage points` because the delta is a difference between two
  percentages, or the empty-window sentence when it has none. `delta(..., spoken_suffix=...)`
  changes only the aria sentence, never the visible text; the visible unit is not part of the
  delta at all — the composition rows pass `suffix=""` and append
  `<abbr title="percentage points">pp</abbr>` in the template only when the change is not flat,
  so a flat change stays a bare `—`. The `pp` itself is an untranslated literal; the abbreviation's
  `title` is the translatable message, and the spoken unit is
  `" " + gettext("percentage points")`, so the tooltip and the aria sentence cannot drift apart. The card's foot line is one
  `_window_note(start, end, count)` over the distinct moments the two series share — the helper
  that words the
  quiet line under each card as the window and the count, through
  `period_label` and `counts_phrase` and the existing `"%(period)s · %(readings)s"` message — so
  no card can mix two scopes: every figure on it belongs to the selected window, and a change
  line is `None` — absent, not zero — when the window holds fewer than two readings. The single
  exception is the *Imports* card: `_imports_card(owner)` reads the newest `ImportRun` once for
  its imported date, its created/skipped/conflicts/overwritten counters and its
  `first_at`-to-`last_at` span, which is deliberately the import's own span and not the
  toolbar's. The three card heads link through the `urls` dict built from `report_nav`, so each
  keeps the selected range and the composition address keeps the chosen metric; the composition
  card has no head of its own, so its two metric names are the links to that address; each
  row's name sits on its own line above a `report-fact` line, the same value-left/change-right
  pair the weight card uses, so all three changes end on the same right edge. No space is
  reserved for a heading: `.report-metric-row:first-child` drops `.record-row`'s top padding, so
  the card starts on its first name, level with the `h2` titles beside it. The overview has no
  closing line of links and no `_extra_links`: every metric is reached from the pills on the page
  of the session it came from — `WEIGHT_METRICS` on the weight page, `COMPOSITION_METRICS` on the
  composition page, *Pulse* as the blood-pressure page's second panel — and `BOOKKEEPING_METRICS`
  (`average_weight_reported`, `average_fat_mass`) deliberately have no page, being OMRON export
  bookkeeping that only the API and `/readings/` show. The strip's own helpers went with it:
  `_kpi_cards`, `_section_cards`, `_extremes_card`, `_latest_window_pair`,
  `_latest_composition`, `_latest_pair`, `_latest_weight`, `_window` and the `RANGE_VERSUS`
  wording have no caller left (`_extreme`, `delta` and `_rolling_average` stay for
  the drill-down and the cards). `last_reading_days` is measured against the real `today`, not the
  range end, so a historical custom range reports the true age. The readings view reuses the
  same guarded `_day_start` for its `from`/`to` query bounds, so `?from=0001-01-01` cannot raise
  while converting local midnight to UTC. The composition card's
  `links`/`rows_url` point at `/readings/?metric=…&from=…&to=…` — the paginated readings view
  filtered to the metric and the resolved window — not the 500-row-capped drill-down.

`tests/test_reports.py` — the chart-geometry tests, not the page tests below — renders the
partial with `render_to_string` and asserts the key set,
the finite coordinates, the domain rules (a 131–132 kg series stays inside 126–136, a flat
series keeps its height, a single point still draws a dot, a high point gets a data-only
axis, gap splitting, per-point dot tones), the custom-range parsing and resolution (valid,
clamped, reversed and invalid `from`/`to`), and that no `nan`, `inf` or
`None` reaches the markup. `tests/test_report_pages.py` covers the pages: the sub-navigation
and its active item on every page, the range chips, their default and the Custom button with
its popover date form on all six pages, the overview of numbers (four cards and no chart,
legend or table of any kind, the card heads — and the composition card's two metric names —
linking to their pages with the range carried, the blood-pressure pair, its AHA category and its
first-to-latest change labelled *Systolic*, the weight value on one line with its change
right-aligned, the two composition changes and the foot line carrying both the window and the
shared count, the imports card naming the newest run with its counters and covered span, a card
that says so when the window holds none of its readings, and no change line at all when the window holds a single reading), the
blood-pressure page with its two panels,
category-coloured dots, the
category legend and the latest category, the weight page and the weight drill-down with the
7-day average
line and column, the composition page with its combined body-fat and skeletal-muscle chart
and its per-series 7-day average lines (or one other metric at a time, with its own average
line) and its domain, the hover `<title>`s on every dot, line and bar plus one tab stop per
chart with arrow-key point navigation, the scroll and chart-tip scripts loaded on all six
report pages, the table
caps, the full-width heatmap card with its thinned week headings and the side-by-side
weekly and weekday bar cards on the consistency page (also for a custom
window), the fixed 53-week heatmap strip with the days outside the selection dimmed and the
single note naming that period, a custom range ending mid-week keeping the readings of the days
after it, the heatmap's hidden summary, the rolling average starting at the first reading day, a
single-point line
rendering its lone dot, every SVG carrying a
role and a label, that no markup carries a literal colour, a `#hex` or a raw float, that the
drill-down is a 404 for an unknown metric, that every metric in `METRICS` is reachable as a pill
on its family's page (or as a blood-pressure panel) except `BOOKKEEPING_METRICS`, and that the
page stays under forty queries.
`tests/test_shell.py` checks the category-dot contrast (≥ 3:1 on the card surface) and the
chart-series contrast (≥ 3:1 on the card surface) in the light, both dark and the print
palettes, alongside the base template and navigation.

## The parity check

`tests/test_parity.py` runs against `tests/fixtures/omron-export.txt`, a wholly synthetic
export that carries all four sections, a byte-order mark, Swedish month names, quoted decimal
commas and two overlapping windows. It checks the four things a hand-built report cannot: that
every section is recognised, that no `(timestamp, metric)` appears twice after both body
sections collapse, that no data row is silently dropped, and that every metric the parser
produces is registered.

Set `OMRON_LOCAL_CSV` to a directory of real OMRON connect exports to run the same checks over
those instead:

```sh
OMRON_LOCAL_CSV=/path/to/exports uv run pytest tests/test_parity.py -q
```

The committed fixture is synthetic because an export is a person's whole history for the range
it covers and its dates identify them; keeping it under `tests/fixtures/` is what lets these
checks run on every pull request and in CI with no real file anywhere near the repository.
Never add a real export's output, a fixture copied from it or a redacted row to the tree, and
never commit a `.csv`: redacting an export is not enough, because the shape and the dates give
the person away.

## The private-data scan

`uv run python tools/check_no_private_data.py` walks the working tree and fails on three
kinds of finding:

- by name: a `.csv`, `.sqlite3`, `.db`, `.dump`, `.sql`, `.pdf`, archive or key file, `.env`
  other than `.env.example`, a `tokens.*` file, and anything under `planning/` or
  `reference/`
- by text, streamed line by line with no file-size cutoff: a bearer token, a private key
  block, an AWS access key, a classic or fine-grained GitHub token, a Slack token, an assigned
  secret such as `password = "..."`, an e-mail address whose domain is not exactly one of the
  reserved `example.com`, `example.org` or `example.net` (trailing sentence punctuation is
  trimmed first, so an address ending a sentence still counts), and an absolute host path such
  as a home directory, `/root`, `/srv` or `/mnt`. A single line above 2 MB is reported as
  unscannable rather than silently dropped
- inside an image of any size: a PNG `tEXt`, `iTXt`, `zTXt` or `eXIf` chunk, or JPEG Exif
  metadata, read by streaming the file rather than loading it, so size cannot hide metadata.
  A screenshot carries the host name of the machine it was taken on even when the pixels
  themselves are harmless, and an image that cannot be read is reported rather than passed
- a symbolic link: it is reported, never followed, so a link cannot pull an ignored or
  out-of-tree file into the scan

That is the default mode, the one CI runs: it walks the working tree and needs no git at all.

Two flags cover what a walk cannot see. `--staged` reads the index, which is what a commit
would contain, so content staged and then removed or edited away in the working copy is still
caught; it lists the index with `git ls-files --stage -z`, reports a symbolic link without
opening it, reads each blob by object id through one `git cat-file --batch` process, and also
scans the working copy of every path `git status --porcelain -z` reports as changed, so a
secret added but never staged is not invisible. `--untracked` scans the files git reports as
untracked (`git ls-files --others --exclude-standard -z`) with the same checks, so
`.gitignore` is respected and a file is checked before it can be staged. Both flags need a
git work tree and say so instead of raising a traceback when there is none; a short read from
git fails the check rather than reporting success.

A line that legitimately has to look like private data can opt out by carrying the marker
`hygiene: allow`. `planning/`, `reference/`, `.data/`, `data/`, `staticfiles/` and the cache
directories are skipped entirely when the tree is walked.
`tests/test_repo_hygiene.py` runs the same scan over the whole tree, so a commit that
carries a real export fails the suite rather than the scanner alone.

## Documentation screenshots

`docs/images/` holds the pictures `README.md` and `usage.md` show. Every one of them comes
from a synthetic history, never from an export: `tools/seed_demo.py` writes four reports with
the headers, Swedish month names, decimal commas and overlapping windows of a real
export, from a fixed seed, so the same files and the same pictures come back every time.

```sh
uv run python tools/seed_demo.py --out /tmp/omron-demo/reports
export OMRON_DEBUG=true
export OMRON_DB_PATH=/tmp/omron-demo/db.sqlite3
export OMRON_SECRET_KEY="$(uv run python -c 'import secrets; print(secrets.token_urlsafe(48))')"
uv run python manage.py migrate
```

Import three of the four reports and hold one back: the preview in the documentation opens a
file the ledger does not know yet, and that partly overlaps the stored history, so it shows
new readings and skipped ones at once. A file that was already imported reports zero new
readings and answers with a banner instead.

```sh
mkdir -p /tmp/omron-demo/imported
cp /tmp/omron-demo/reports/*.csv /tmp/omron-demo/imported/
rm "/tmp/omron-demo/imported/Rapport (20 juni 2025 – 14 januari 2026).csv"
uv run python manage.py import_omron /tmp/omron-demo/imported --owner demo --create-user
uv run python manage.py changepassword demo
for name in laptop grafana phone; do
  uv run python manage.py make_token --owner demo --name "$name"
done
uv run python manage.py collectstatic --noinput
uv run python -m tools.serve
```

Sign in as `demo`, stay in the light theme and in English, and capture at 1280 CSS pixels wide,
twice that for the pixels, then scale back down:

| File | Page |
| --- | --- |
| `readings.png` | `/readings/`, the first screen |
| `reports.png` | `/reports/?range=custom&from=2026-10-27&to=2026-11-25`, the whole page |
| `blood-pressure.png` | `/reports/blood_pressure/?range=custom&from=2026-10-27&to=2026-11-25`, the chart card |
| `import-preview.png` | `/imports/` with the held-back report chosen, then the preview |
| `tokens.png` | `/tokens/` |
| `api-docs.png` | `/api/v1/docs` |

Name both window ends rather than asking for *30 days*: the imported windows end on 25 November 2026,
so a relative range would show less data every month and nothing at all a month after capture. The
report captures use the thirty days ending on that last seeded reading — enough points to read a
trend, where a year of a daily history draws a bead texture instead of a line. The seed writes one
reading per metric per day for the same reason.

The two wordmarks are the header brand on the login page, rendered at a font size of 48 pixels
against a transparent background and cropped to the glyphs, one per theme, so the README's
`<picture>` element can swap them with `prefers-color-scheme`.

Reduce a chart-heavy page to a 256-colour palette and keep every file under 300 KB.
`tests/test_repo_hygiene.py` fails a heavier file, a picture that `README.md` or `usage.md` names
but the directory does not hold, and a picture that nothing names.

## The test suite

| Module | Covers |
| --- | --- |
| `conftest.py` | Two synthetic owners with tokens, authenticated clients, and a list of panel ids |
| `settings.py` | The settings module the suite runs with |
| `test_report.py` | The parser: section detection, aliases, locale, the two body sections collapsing |
| `test_import.py` | The importer: counts, panels and components, conflicts, overwrite, replay, invalid timestamps |
| `test_import_pages.py` | The upload card on `/imports/`, preview, confirm, cancel, the replay checkbox, and purging from the ledger |
| `test_ledger.py` | The import ledger and what the command line reports per file and in total |
| `test_readings_page.py` | The readings page: filters, event grouping, badges, paging, the empty states |
| `test_reports.py` | Chart geometry and the SVG partial |
| `test_report_pages.py` | The reports pages: sub-navigation, range chips, the overview of numbers, the section pages, the blood-pressure page, the weight drill-down, the heatmap, print |
| `test_tokens_page.py` | Creating, revoking, expiring and deleting a token, and what is stored |
| `test_admin.py` | The read-only admin for measurements, runs and tokens |
| `test_api_auth.py` | Bearer tokens, revoked and expired tokens, deactivated owners, shared prefixes |
| `test_api_contract.py` | The envelope, every parameter guardrail, level and include, paging, `Cache-Control` |
| `test_api_import.py` | The CSV import endpoint: counts, the ledger notice, owner scoping, refusals, size and media-type guards, the schema entry |
| `test_shell.py` | The base template, the navigation, the account menu, the theme bootstrap, static assets, formatting filters |
| `test_i18n.py` | The language cookie in both directions, the English-only admin and API, the number formatting per language, and the machine-readable values that stay unlocalised |
| `test_translations.py` | Every marked message against the Swedish catalogue in both directions, that the catalogue is complete and compiles, and that a missing or stale compiled catalogue is reported |
| `test_error_pages.py` | The 404 and 500 pages |
| `test_login.py` | That a fresh login lands on the report overview, and that a page asked for before signing in is where the login returns |
| `test_settings.py` | Every setting's parsing and its fail-loud default, the host and origin validator, the middleware order |
| `test_security_headers.py` | One CSP with a per-request nonce on every page including the API reference and the error pages, and `no-store` on every HTML page and every answer that carries data |
| `test_rate_limiting.py` | The lockout after repeated wrong passwords on the login and the admin login route, the refusal of the right password while it lasts, and the lockout page in the shell and in Swedish |
| `test_compose.py` | What Compose passes to the container and what the overlays add |
| `test_repo_hygiene.py` | Ignore rules, `.env.example` against the settings module, the Dockerfile, the Compose files, and the private-data scan |
| `test_parity.py` | The export checks above: the committed synthetic fixture by default, a real set of exports when `OMRON_LOCAL_CSV` names one |

Fixtures are synthetic: a text fixture shared by several tests lives under `tests/fixtures/`,
and the rest live in the tests that use them. Never commit an export, a
database file or a token.

## Definition of done

`uv run pytest -q`, `uv run ruff check .` and `uv run ruff format --check .` pass,
`uv run python tools/compile_translations.py --check` finds no incomplete entry, no private
data is present in the tree, and `README.md` and `docs/` describe the behaviour that is
actually there. [CONTRIBUTING.md](../CONTRIBUTING.md) has the paperwork, including the
contributor agreement, and [AGENTS.md](../AGENTS.md) has the rules for an automated change.
