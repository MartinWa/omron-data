# Usage

omron-data takes the CSV that the OMRON connect app exports and merges it into one
private history per person, then reads that history back through four browser pages
and a JSON API. The app is the only way to get the measurements out and it
exports a date range at a time, so an import is a window that adds to what is already
stored rather than replacing it.

This page follows the order a new user meets them: get the export out of the app, import
it (preview, then confirm), read the history on the pages, and reach the same rows from a
token. Every page and every endpoint shows one account's rows and never another's.

## Accounts

Every account is created by an administrator; see [accounts](deployment.md#accounts-and-tokens).
Log in at `/accounts/login/`. The [report pages](#the-reports-pages) are the default
destination, so a plain login opens `/reports/`; ask for a page before signing in and you land
on that page instead.
*Remember me* is ticked by default; clear it and the session ends when the browser closes.
There is no self-service registration and no password reset by e-mail.

Five wrong passwords for one username from one address pause sign-in from there for up to an
hour, and the right password is refused until the pause ends. The page that says so is part of
the app rather than the limiter's own text: it keeps the header, the footer and the language that
browser last chose, and its link goes back to the sign-in form that was interrupted, admin or
app, with the page you were sent from still attached.
[Login rate limiting](deployment.md#login-rate-limiting) covers the rest.

**One owner per person.** Readings, import runs and API tokens all belong to an
account, and no page or endpoint ever returns another account's rows. Import for the
account that belongs to the person the export came from, and never let two people
share one account: the history of a shared account is the union of both, and a purge
made for one person deletes rows that came from the other.

The UI is available in a light and a dark theme. It follows your operating-system
setting until you use the sun or moon button in the header, which pins one theme for
that browser. The choice is stored in the browser only, not on the account.

The interface is in English and Swedish as well, and the two are chosen in the account
menu. A first visit is English whatever the browser's `Accept-Language` asks for, and only
the selector changes it: picking a language takes effect at once, and the menu warns in a line
under the selector that the page reloads. The switch keeps the page you are on, query string
and all, so filters, the page number and a custom date range survive. A browser that cannot
submit the selector on its own — without JavaScript, or without `requestSubmit` — keeps the
*Change* button instead. The choice is stored in the
`django_language` cookie for that browser, not on the account, and a cookie that names a
language the site does not offer is read as English. The login page follows the
language that browser last chose. Display numbers follow the language — `1 234,5` and
`72,4` in Swedish, `1,234.5` and `72.4` in English — and so do the month and weekday names
in the report and chart copy, which read `3 jun 2024` and `mån` in Swedish. Table cells
and the API keep ISO dates (`2024-06-10`, and `2024-06-10 08:30` with the time). The Django
admin, the JSON API and the generated reference stay English in either language.

The user-icon button at the right of the header, named *Account*, opens the account menu:
the signed-in username, *Tokens*, *API reference*, *Admin* for staff accounts, the
language selector and *Log out*; the version, which links to the releases page and grows a dot
when a newer stable release exists, and the GitHub link sit at the right-hand end of the
footer. A click outside or Escape closes it, its links and controls stay in
the normal Tab order, and it still opens without JavaScript because the panel is a native
popover. A browser without the Popover API hides that icon and shows the same entries as a
plain row in the header instead, and that header scrolls away with the page rather than
staying pinned over it. The navigation next to the brand is *Readings*, *Reports* and
*Imports*.

## Get the export out of the app

1. Open the OMRON connect app and pair your blood pressure monitor or scale.
2. Open *Settings*, then *Data export*. Some versions label it *Export data* or
   *CSV export*.
3. Save the CSV file the app hands you and remember the range it covers; the file is
   usually named after that range.

The export is written in the app's Swedish locale: `25 nov. 2026` dates, decimal
commas and percent signs inside values (`34,3%`). One file holds several sections,
each with its own header row, and the same reading can appear in two of them; both
collapse onto one measurement per timestamp when imported. A cell the app leaves as
`-` is not stored.

An export is accepted when it is UTF-8 text (a byte-order mark is fine), no larger than
10 MB, and carries at least one importable row. A file whose headers are all unrecognised
is refused at upload with the parser's message rather than imported as empty, and one with
no rows is refused with *CSV export contains no importable rows*. Nothing is written to the
database until you confirm the preview; the one exception is a Shortcut posting to the API,
which has no preview step — see [Importing from a phone](#importing-from-a-phone).

### Body-composition fields

- OMRON's `Fettfri massa (kg)` column contains fat mass and is imported as `fat_mass`.
  To calculate fat-free mass, subtract `fat_mass` from `body_weight`.
- OMRON's `Genomsnittlig vikt (kg)` column can hold an average weight or a weight change.
  It is imported as `average_weight_reported`. Check which meaning applies before using
  it as an absolute weight.

## Import a window

Uploads through the browser never write a reading; they stage the file and show what
the import would do.

1. **`/imports/`** — choose the CSV in the *Import a CSV export* card, or drag it onto
   it. The file is staged in a private temporary directory outside the database and
   outside the repository, and the browser goes on to the preview.
2. **`/imports/preview/`** — the counts the import would produce, an *already
   imported* notice when the same file has been imported before, a warnings section,
   and the first ten readings in the file, with up to 500 of them behind *Show all*.
   Nothing has been written at this point, and reloading the page writes nothing
   either.
3. **Confirm import** applies the whole file, not only the sampled readings, and
   returns to the imports page with a one-line summary. **Cancel** discards the
   staged file, reports *Preview discarded. Nothing was imported.* and writes nothing.

![The preview page: the counts for the file, the first ten readings, and the confirm bar](images/import-preview.png)

A preview expires one hour after the upload. Uploading again replaces the pending
preview, so a second tab cannot confirm the older file; that case is reported as
*This preview is stale. Upload the CSV again.* and nothing is imported.

The **Replay** checkbox appears on the preview only when it can make a difference: the
file's checksum is already in the import ledger, or the import found at least one
skipped or conflicted row. Without it, confirming an export that is already in the
ledger changes nothing; what replay does is described under
[overlapping windows and the ledger](#overlapping-windows-and-the-ledger).

### Importing from a phone

OMRON connect's export ends in the iOS share sheet, so the phone can import without a
computer in between. Two ways, both on the phone:

**Through Safari.** Share the export, choose *Save to Files*, then open `/imports/` in
Safari, choose the saved file and confirm the preview as usual. No token is needed beyond
the login you already have.

**With a Shortcut, one tap from the share sheet.** A Shortcut can post the file to
`POST /api/v1/imports` and appears in the same share sheet next to *Save to Files*:

1. On `/tokens/`, create a token named `iPhone import` and copy the secret.
2. In the Shortcuts app, create a shortcut, open its settings with the (i) button, turn on
   *Show in Share Sheet* and let it accept **Files** — add **Text** as well if the export
   reaches the sheet as text.
3. Add *Get Contents of URL* with the URL `https://your-host/api/v1/imports`, method
   **POST**, request body **Form**, one field of type **File** named `csv_file` whose value
   is *Shortcut Input*.
4. Add a header `Authorization` with the value `Bearer <secret>`.
5. *Shortcuts does not treat an HTTP error as a failure*, so add the steps that do: after
   *Get Contents of URL*, add **Get Dictionary Value** for `error` in *Contents of URL*,
   then **If** it *has any value* → **Show Alert** whose text is **Get Dictionary Value**
   for `message` in *Dictionary* (the `error` dictionary the previous step produced), and
   in the **Otherwise** branch add **Show Result** on *Contents of URL* so the created and
   skipped counts appear. Without the *If*, a wrong or expired token, or a rejected file,
   finishes silently with a checkmark.
6. Export from OMRON connect, share the CSV, pick the shortcut. It shows the counts, or
   alerts with the server's message for a rejected file.

The shortcut skips the preview, which is why it needs its own token: revoking that token
on `/tokens/` stops the shortcut and leaves everything else working. The secret lives in
the shortcut on the phone, so treat the phone as you treat the token. See
[API](api.md#import) for the response and the error codes.

## What an import reports

Counts are per file: the preview page shows the counts for the file you uploaded, and a
command-line batch prints a line per file and a total at the end.

```
Rapport (20 juni, 2024 – 1 juli, 2024).csv: 9 readings, 9 created, 0 skipped, 0 conflicts, 0 overwritten, 3 new panels
```

| Count | Meaning |
| --- | --- |
| `readings` | Readings the file carried, after the two body sections collapsed onto one |
| `created` | Rows written for the first time |
| `skipped` | Rows already stored with the same value, and a reading the file itself carried twice; nothing was written |
| `conflicts` | Rows whose value differs from the stored one; the stored value was kept |
| `overwritten` | Rows the file replaced, by value or by note, counted only with overwrite enabled |
| `panels` | Blood-pressure events created by this import |
| `invalid` | Readings that cannot be stored: a timestamp the zone does not have, a value outside the range the app stores for its metric, or the pair of a blood pressure whose diastolic is not below its systolic; not imported |

**A conflict is reported rather than applied.** Every import is a snapshot of a window
and windows overlap, so a second look at the same moment can carry a different number:
a corrected reading in the app, a different device, or a file that is simply older than
what is already stored. Silently taking the newer file would let an old export rewrite
a value you already checked, so the stored value wins and the disagreement is printed
where you can see it:

```
  2024-06-25 07:30 systolic_bp: stored 128, file 129
```

The preview lists the same disagreements with the stored and the incoming value side by
side. `--overwrite` on the command line applies the file's values instead and counts
them as `overwritten`; the browser has no overwrite button, by design. Overwriting takes
the note from the file as well: a note the file carries replaces the stored one, and a row
whose only change is the note counts as `overwritten` rather than `skipped`. A file that
says nothing about a note leaves the stored one alone, so `--overwrite` never clears a note.

**`invalid`** counts readings that cannot be stored, for one of four reasons. The first is
an impossible moment: a wall-clock time that the configured zone skipped, such as the hour
a daylight-saving change removes. Those rows are listed with the zone name so you can check
that `OMRON_TIME_ZONE` matches the app. The second is an impossible value: a number the
column cannot hold — a million or more, say `12345678.9`, `999999.9996`, which would round
up to a million, or a `NaN` from a damaged export. The third is a value outside the range the
app stores for its metric, because the export carries a `Manuell inmatning` column and a
mistyped blood pressure would otherwise be charted as a hypertensive crisis: systolic 50–300
mmHg, diastolic 20–200 mmHg, pulse 20–250 /min, weight 10–500 kg, BMI 5–100, body fat 1–75 %,
skeletal muscle 1–90 %, body water 1–90 %, visceral fat 1–60, resting metabolism 200–6000 kcal,
impedance 50–2000 ohm, fat mass 0.5–300 kg and body temperature 25–45 °C, with the full table
in `PLAUSIBLE` in `records/importer.py`. The two bookkeeping columns the export reports —
average weight and average fat mass — carry a change as often as an average, so they are not
bounded. The fourth is a pair that is not a blood pressure: a diastolic above or equal to its
own systolic rejects both rows of that moment, because neither number can be read on its own.
A rejected row is reported with its metric and the value is left out, while the rest of the
row still imports; a stored value is never replaced by one. Each metric at each moment counts once, however many sections carry
it: two different impossible values for the same metric and moment are one rejected row,
reported with the first of them.

Notes are only ever filled in by a plain import: a moment with no note takes the one the
file carries, on the event and on its systolic row alike, and a moment that already has a
note keeps it even when the file disagrees. `--overwrite` is the way to replace a note.

### Overlapping windows and the ledger

Imports are additive and idempotent. One row is stored per owner, metric and timestamp,
so an export that overlaps an earlier one fills in what is new and leaves the rest
alone; importing the same file twice changes nothing. Deleting a reading in the app does
not delete it here, which is the point of keeping your own copy.

Every import is recorded in a ledger: the file name, its SHA-256 checksum, how many
readings it carried, the four counts and the span it covered. A file whose checksum is
already in the ledger is not parsed again, which makes a repeated import free and
answers "have I imported September yet?".

A file is retried automatically only when everything recorded for it was rejected in full. A run
qualifies when it stored nothing — no created rows and no panels — and touched nothing else
either: no skipped, conflicted or overwritten rows, and at least one reading, all of them thrown
away. Only then does the next attempt parse the file again and record a fresh run, which is what
makes the zone remedy work for an export whose rows all fell in a daylight-saving gap. Every run
recorded for the file counts, so a `--replay` of it in the same wrong zone closes the door too.
Anything else answers "already imported": a run that stored or touched even one row means those
rows now sit at the instants the old zone gave them, and parsing the file again would store the
rest a second time. A file that holds one permanently bad row is therefore imported once, bad
row and all, and answers "already imported" from then on.

Recovering a file that was half imported after a zone correction takes two steps. Purge the run
that created the rows — `purge_import`, or the **Purge** button on the imports page — and then
import the file again with replay: `--replay` on the command line, or the **Replay** checkbox on
the preview. The plain import after the purge still answers "already imported", because the
ledger remembers every attempt at that file, including a replay that skipped its rows and stored
nothing, and a single entry that did more than reject is enough to keep the file closed. Replay
is what steps around the ledger and stores the readings at the corrected instants. A zone that
was wrong without rejecting anything needs the same two steps: those readings are stored at the
wrong instant, and the file answers "already imported" like any other.

Two situations want a known file anyway: a purge may have removed readings that a later
window also contains, and a newer version of this tool may understand columns that older
imports dropped. `--replay` imports it again without overwriting anything, so it can
only fill gaps.

## The readings page

`/readings/` holds the stored history: one card per event, newest first, 25 events per page.
The site root redirects here, and a login lands here when this page is the one you asked
for; a plain login opens the report overview, the default destination. The line above the list
states how much is stored, for example *12 readings in 4 events stored for your account*,
and adds how many events match the filters when any are set.

![The readings page: the filter bar, then one card per event with a badge per group](images/readings.png)

An **event** is one moment. Everything measured at that timestamp is grouped into one
card: a blood-pressure reading, a body-composition reading, or both when the app
recorded them at the same minute. The card header carries the date and time, the
event's title, its note when it has one, and one badge per group. An event with a single
metric is titled with that metric; a scale reading that carries several is titled
*Weigh-in*, and its rows sit one per line rather than under a repeated heading.

**A blood-pressure event is a panel with components.** The panel is the event itself and
holds the note the app wrote; its components are the systolic, diastolic and pulse rows
taken at that moment, because they describe one measurement and are useless apart. The
card's badge shows the pair (`130/85 mmHg`), and expanding the card lists the components
in a table with metric, value, unit and note. The `blood_pressure` row carries no value
of its own; the numbers live on the three components. Body composition and body
temperature are plain readings, one row per metric.

| Filter | Effect |
| --- | --- |
| *Metric* | One metric from the registry, or *All metrics*. Choosing a component (`Systolic`, `Pulse`) keeps the whole panel that contains it, so the event is never shown as a bare number |
| *From* / *To* | Inclusive local dates. *From* starts at midnight, *To* runs to the end of that day |
| *Search* | Case-insensitive substring of the note; it does not search numbers or file names |

A date that is not a date (`2024-02-31`) is ignored, and the page names it above the
filter bar instead of pretending the filter applied. A date the parser accepts in its
basic form (`20240610`) is applied, and the box shows it as `2024-06-10`, the form the
input needs.

The filters combine, survive paging, and are repeated in the URL, so a view can be
bookmarked. *Clear* removes them. The form submits itself when a field changes and keeps
a *Filter* button for a browser without scripting. When nothing matches, the page says
so and offers *Clear filters*; an account with no readings at all is told to import a
CSV export instead.

Printing from the browser hides the header, the filters, the pager and the messages,
opens every card, and prints on a white sheet even in the dark theme.

## The reports pages

`/reports/` is the landing page: four cards of numbers from the stored history — last blood
pressure, the weight change across the window, the body-fat and skeletal-muscle changes, and
the imports card — each head linking on to the page that charts it. It carries no diagram of
its own, because the section pages already draw every one of them. Every number comes from
the stored rows and every card states the window it is scoped to, so a figure from one window
never sits next to a figure from another. The line under the heading states the window, how
many readings it holds, how long ago the newest of them was taken (*last reading today*, or
*last reading N days ago*) and when the last import ran.

![The reports overview: the range chips, then cards of numbers for last blood pressure, the weight change, the body-fat and skeletal-muscle changes, and the last import](images/reports.png)

Every chart element carries its numbers as a hover title — each line names its series,
each dot its reading with date, time and value, each bar its bucket and its count — and a
visible tooltip follows the mouse or the keyboard focus over every dot, line and bar. Each
chart is a single tab stop, and the arrow keys step across its dots, so the same text is
reachable without a mouse. The *Print* button in the toolbar prints the page.

### The sub-navigation

Every reports page carries a sub-navigation under the page head — *Overview*,
*Blood pressure*, *Weight*, *Body composition* and *Consistency* — drawn with the same segmented
control as the range chips. Its links keep the current `?range=`, and the *Body composition*
link carries the chosen `?metric=` besides. That choice is remembered in the
`omron_composition_metric` cookie for the browser, so leaving the page and coming back shows the
same chart rather than starting again from *Body fat & muscle*. Switching sections never loses the
selected window. The *Reports* item in the main
navigation stays active on all of these pages.

| Page | Shows |
| --- | --- |
| `/reports/` | Four cards of numbers in a two-by-two grid: last blood pressure, the weight change, the body-fat and skeletal-muscle changes, and the imports card. Every card head links to the page below that charts the same data and keeps the selected window. No chart, no table, and no list of every metric: each metric is reached from the page of the session it came from |
| `/reports/blood_pressure/` | The blood-pressure panel: systolic and diastolic with dots coloured by AHA category and outlier rings, the pulse chart on its own scale, legends, and the capped data table |
| `/reports/weight/` | One full-width card: the daily line with the dashed 7-day rolling average, the legend and the table, and a *Weight · BMI* switch in the card head so the BMI chart opens inside this page too |
| `/reports/composition/` | One full-width card: body fat and skeletal muscle together by default, behind one *Body fat & muscle* pill, with the switcher for *Visceral fat*, *Resting metabolism*, *Impedance*, *Body water*, *Fat mass* and *Body temperature* one at a time. A link written before the two pages were split, such as `/reports/weight/?metric=impedance`, lands here with its window and metric kept |
| `/reports/consistency/` | The full-width consistency heatmap card (week headings above the columns, weekday labels on the left, its own table), then the readings-per-week and readings-per-weekday cards side by side in a two-column grid, each with its table |
| `/reports/<metric>/` | The drill-down for any other metric, described under [the metric drill-down](#the-metric-drill-down) |

### The range control

Six chips select the window: *Last 7 days*, *30 days*, *90 days*, *1 year*, *All time* and
*Custom*, with 30 days as the default. The fixed windows are the time up to today, so
*Last 7 days* means today and the 6 days before it, and *30 days* means today and the
29 days before it. The choice lives in the URL (`?range=7d`) and survives the
sub-navigation, the body-composition switch and a drill-down, so a view can be bookmarked.
Because those switches are same-page links, the page remembers the scroll position and puts
you back where you were after the reload. An unknown value falls back to the default.

The *Custom* chip is a button that opens a popover with the two date fields (FROM/TO) and an
*Apply* button in a row that wraps on narrow screens; applying submits
`?range=custom&from=YYYY-MM-DD&to=YYYY-MM-DD` as a normal page load, while Esc or a click
outside closes the popover without changing anything. While a custom window is active the
chip names it, for example *Custom · 10 – 24 Nov 2026*. The end is clamped to
today, and a missing, invalid or reversed `from`/`to` falls back to the default window.
The popover's date fields carry the current window's start and end (last 30 days when no
window is selected yet), and the other chips drop `from`/`to` from their links. The weight
change always runs from the first reading inside the window to the last, so a custom window
compares nothing outside itself. A window that holds no readings shows a
notice with a *Show all time* link instead of empty charts, and an account with no readings
at all is sent to the import page.

### What each card shows

| Card | Page | Shows |
| --- | --- | --- |
| *Blood pressure*, *Weight*, *Body composition*, *Imports* | `/reports/` | The overview's four cards of numbers, each a short label, one emphasised value and a quiet line under it. *Blood pressure* gives the latest pair in the window with its AHA category (*129/78 mmHg · Elevated*), then the mean of the window's complete pairs with its own category (*Average 128/77 mmHg of 6 readings · Elevated*) because a guideline is read against an average and not a single reading, and the change from the first complete pair in the window to the latest as an absolute delta, labelled with the number that moved (*Systolic −4 mmHg*), then how many readings the window holds and which window it is. *Weight* puts the latest weigh-in and the same first-to-last change in kilograms (*−0.4 kg*) on one line, value at the left and change at the right edge, then its count and window. *Body composition* has no heading of its own: *Body fat* and *Skeletal muscle* take two short lines each: the name as a link to the composition page, then the latest value at the left with the first-to-last change in percent (`+0.1%`) pushed to the same right edge as the weight card's change — the change is a difference between two percentages, so it is percentage points: the screen shows `pp` (*−2.1 pp*) and a screen reader hears *up 0.1 percentage points*; the `pp` is an `<abbr>` whose tooltip — and long-press — spells out *percentage points*, so nobody has to guess, and a change of nothing shows a bare dash with no unit; the spoken sentence takes its unit from the same catalogue entry, so a Swedish reader hears *upp 0,1 procentenheter*, and no per-row count; the card ends on one muted foot line carrying the window and the number of readings the two metrics share (*31 Oct – 29 Nov 2026 · 29 readings*), the same shape as the weight card's. A metric with nothing in the window says so instead of showing a dash. The *Imports* card names the newest import run and the counters it wrote (*Created*, *Skipped*, *Conflicts*, *Overwritten*) plus the first-to-last reading span it covered. A card whose window holds no readings of its own says so; a change line only appears when there are two readings to compare, never as a zero. The three card heads, and the two composition metric names, link to their own page and keep the selected window; each composition name carries its own metric, so *Body fat* opens the body-fat chart rather than whatever metric was viewed last. A delta is coloured by what it means, not just by its arrow: red when the move is worse, green when it is better, grey when the metric carries no good or bad direction (weight, composition). There is no closing line of links any more: every metric is reached from its own family's pills — *Weight* and *BMI* on the weight page, the seven composition metrics on the body-composition page, and *Pulse* as the second panel of the blood-pressure page — while the main navigation already carries *Readings*. The two OMRON export bookkeeping figures, *Average weight as reported* and *Average fat mass*, have no page of their own: they are import bookkeeping, readable through the JSON API and `/readings/` |
| *Blood pressure* | `/reports/blood_pressure/` | Two panels sharing one x axis. The first draws systolic and diastolic as lines with a dot per reading — each dot coloured by its AHA category (below), so the axis follows the data alone — a dashed 7-day rolling average of each that waits until the trailing window holds three readings, and a legend naming the lines and the category colours; readings at or above 140 systolic or 90 diastolic also get a ringed outlier dot. The second draws the pulse alone on its own `/min` scale. Axes for whole-number units (mmHg, `/min`, kcal, ohm) tick in whole numbers only, and two dashed reference lines mark 130 systolic and 80 diastolic. The card head names the latest pair and its AHA category, for example *Latest 129/73 mmHg · AHA category: Elevated*, and then the mean of the window's complete pairs with its own category, the figure a guideline is read against, under *Average 131/80 mmHg of 6 readings · AHA category: Stage 1*, and it is left off a window that holds a single pair, which *Latest* already names. Under the chart a note gives the morning and evening means with the hours each covers, because home monitoring reads those two apart; a reading taken outside both windows, from 11:00 to 15:59 and from 00:00 to 03:59, is in neither mean. The table adds a *7-day average* column: the mean of the complete pairs in the seven days ending on that row's own day, drawn as `134/86`, and left as a dash until the window holds three readings so a single reading is never called an average; both the column and the dashed averages are built from complete pairs, so a systolic whose diastolic was rejected at import — or the other way round — never drags the pair mean |
| *Weight* | `/reports/weight/` | One line of daily weigh-ins with a dot per reading, plus the dashed 7-day rolling average, which starts at the first reading in the range (a trailing 7-day window of the available readings), with a legend naming both lines. The last reading gets an emphasised dot. Both lines break only across gaps longer than 7 days |
| *Body composition* | `/reports/composition/` | By default *Body fat* and *Skeletal muscle* are drawn together on one chart — both are percentages, so they share one percent axis, and a percentage never shares an axis with a kilogram. The two lines differ in colour (teal versus amber), dash pattern and dot shape (solid circles versus dashed squares), each is followed by its own dashed, thinner 7-day rolling average line, and the legend names all four (*Body fat 7-day average (%)* and *Skeletal muscle 7-day average (%)* among them), and the table below lists date, body fat, skeletal muscle and note per reading, with links to each metric's readings page filtered to the selected window. The switcher in the card head has one *Body fat & muscle* pill for the pair — marked current whether the URL carries `?metric=body_fat_pct` or `?metric=skeletal_muscle_pct`, both of which show the same combined chart — plus *Visceral fat*, *Resting metabolism*, *Impedance*, *Body water*, *Fat mass* and *Body temperature* one at a time; the choice is in the URL (`?metric=`) and in the `omron_composition_metric` cookie, so opening this page again without one shows the same chart. Each single metric gets its own dashed *<metric> 7-day average* line named in the legend, and its axis comes from one of two places: *Visceral fat*, *Resting metabolism* and *Impedance* plot against a fixed display domain, which widens instead of clipping the line when the data falls outside it, while *Body water*, *Fat mass* and *Body temperature* have no fixed domain and scale to the readings in the selected window |
| *Consistency* | `/reports/consistency/` | A full-width heatmap of a fixed strip: 53 whole Monday-to-Sunday weeks — a year and a week, from the Monday 370 days before the Sunday of the week that holds today, so it ends on that Sunday, up to six days after today. A custom window that ends in the past moves the strip rather than shortening it: the same 53 weeks ending on the Sunday of the week that holds that end date. The range chips do not reshape it. One cell per day in four levels from none to three or more readings, with week headings above the columns and weekday labels (Mon, Wed, Fri and Sun) on the left. The selected range is a highlight inside the strip, shown only by dimming: when it is narrower than the strip, the days outside it are dimmed and one note under the heatmap names the highlighted period; a selection that covers the whole strip dims nothing, and days after today stay blank. The card head names the fixed window with its counts. The grid draws even when the strip holds no readings at all — an empty strip is the evidence of the gap — and, because the strip is not the selected window, it also shows when the selection itself holds nothing: the notice appears above it and the days outside the empty selection are dimmed, so an empty selection lights nothing up. Hovering a cell gives its date and count, and the table below lists the days in the strip that have readings |
| *Readings per week* (per month on long ranges) | `/reports/consistency/` | One bar per week with the number of readings in it; only the current week while it is still running is shaded, and a week whose last day is today counts as complete — a week truncated by the range start renders solid, though its title and table note still say how many of its days fall inside the range. A long range aggregates the bars per month, and the card heading and table caption then read *Readings per month*. Sits side by side with the weekday card below |
| *Readings per weekday* | `/reports/consistency/` | One bar per weekday, Monday to Sunday, with the number of readings taken on that weekday in the selected window, and a table listing the same seven counts |

### Blood-pressure reference

Each dot on the blood-pressure chart is coloured by the AHA/ACC 2017 category of its reading,
from
[Understanding Blood Pressure Readings](https://www.heart.org/en/health-topics/high-blood-pressure/understanding-blood-pressure-readings):
green for normal (systolic below 120), yellow for elevated (120–129), blue for low (systolic
below 90 or diastolic below 60), orange for stage 1 (130–139), red for stage 2 (140 and above),
with the diastolic equivalents 80/90 mmHg — so the y axis follows the data alone and one high
reading never stretches the chart. A high value wins over a low one, so 145/55 is stage 2 and
105/55 is low; low keeps its own colour rather than sharing the elevated yellow, so no two
entries of the legend wear the same swatch. So that the categories never depend on colour alone, a legend under the chart
names every category with its colour (*Low: systolic <90 or diastolic <60*, *Normal <120 mmHg*,
*Elevated 120–129 mmHg*, *Stage 1 130–139 mmHg*, *Stage 2 ≥140 mmHg*),
both dots of a reading share that reading's category and each dot keeps its hover text with
the exact pair and category (e.g. *141/92 mmHg — Stage 2*). A reading's category is the higher of
its systolic and its diastolic category (a crisis is above 180 systolic or 120 diastolic, and
its ring is the thicker one), and the card head reports the latest reading's category on the
same scale. A value is rounded to the whole number it is printed as before it is classified,
so *129.5* reads as *130* and colours as stage 1 in both the cell and the dot, and *139.5*
rings as an outlier.

A seven-day average of 130/80 mmHg or more is stage 1 hypertension, which is the threshold the
2017 ACC/AHA guideline gives for an office reading
([Whelton et al., Hypertension](https://www.ahajournals.org/doi/10.1161/HYP.0000000000000065)),
and it is the threshold this app applies to a home reading. The guideline also carries a
correspondence table, which is a different thing: it pairs a home 135/85 with an office 140/90
and keeps 130/80 with 130/80. Applying the office numbers to home values therefore labels a
home 135–139 / 85–89 as stage 1 where the correspondence calls it the equivalent of stage 2 —
close enough to be useful, and never behind the guideline at the 130/80 threshold where
treatment is decided. The chart note states which thresholds it colours by, and the dashed
reference lines mark the 130 and 80 mmHg thresholds where the axis reaches them.

### Composition display domains

These are display domains that frame the chart so ordinary variation fills the panel; they are
not medical norms, and the domain widens when a reading falls outside it.

| Metric | Domain | Why that band |
| --- | --- | --- |
| Body fat | 20–45 % | The band that covers lean to high adult values on the scale |
| Skeletal muscle | 15–45 % | The band that covers low to high muscle percentages the scale reports |
| Visceral fat | 1–20 | The low end of the device's rating scale, where the differences that matter happen |
| Resting metabolism | 1500–2500 kcal | The typical adult basal-metabolism band |
| Impedance | 200–600 ohm | The typical whole-body bioimpedance range at the scale's frequency |

### Table caps

Below each chart, *Show the numbers* expands the same data as a table.
The blood-pressure, weight, composition and readings-per-week tables list at most the
200 most recent rows and say so (*Showing the 200 most recent of 640 readings.*) with a link
to the full list: the readings page filtered to that metric for blood pressure and weight,
the readings page for the weekly card, and the readings page filtered to that metric and the
selected window for composition.

### The metric drill-down

`/reports/<metric>/` follows one metric with the same range chips: a line chart of every
reading in the window — a dot per reading, one tab stop for the chart, arrow keys stepping across the points — with the same display domain as the composition card for those five
metrics, and lines that break across gaps longer than 7 days — its highest, lowest and latest
value with unit, and *Show the numbers* with the readings themselves, newest first, value and
note. The table lists the 500 most recent and names the total it is drawn from; the chart
is not capped. An unknown metric in the path is a 404, and a metric with no readings in the
selected window says so and offers *All time*.

Two slugs are pages of their own rather than generic drill-downs: `/reports/blood_pressure/`
renders the blood-pressure panel described above (the panel rows themselves carry no value, so
the page is built from the systolic, diastolic and pulse components), and
`/reports/body_weight/` draws two series — daily weight and the dashed 7-day rolling average
(starting at the first reading, breaking only across gaps longer than 7 days), with
a legend — and adds a *7-day average* column to its table, exactly like the
weight card on `/reports/weight/`.

## The imports page

`/imports/` holds both halves of importing: the **Import a CSV export** card at the top and
the ledger of past runs below it, newest run first and 25 runs per page. Choosing a file in
the card, or dropping one on it, stages it and sends you to the preview; nothing is written
here.

| Column | Meaning |
| --- | --- |
| *File* | Name of the CSV that was imported |
| *Imported* | When the run happened |
| *Readings* | Readings the file carried |
| *Created*, *Skipped*, *Conflicts*, *Overwritten*, *Panels* | The counts described above; a non-zero conflict count is badged |
| *Covered* | First and last timestamp in that file, or `—` when the file carried none |
| *Actions* | *Purge*, behind a second confirmation |

**Purge** deletes the measurements a run created and the ledger entry for that run. It
asks for confirmation and detaches any components created by other runs. Changes that
`--overwrite` made to existing rows stay in place after a purge.

Readings shared with a later window stay missing until that window is imported again
with replay. The command-line equivalent, `purge_import`, prints that as a reminder.

Below the ledger, the **Coverage** card summarises what is stored: readings, events, the
first and last reading, and one row per metric with its count, its first and last
timestamp and every gap longer than seven days, expandable per metric. Readings here
exclude the blood-pressure panel, which groups the systolic, diastolic and pulse values
taken at one moment.

## The tokens page

`/tokens/`, opened from *Tokens* in the account menu, creates and manages the secrets the
API accepts. Only a SHA-256 digest and the first eight characters are stored. One token
both reads your data over the API and imports a CSV export, which is what an iPhone
Shortcut uses; see [Importing from a phone](#importing-from-a-phone).

![The tokens page: named tokens with prefix, creation date, expiry and status, above the create form](images/tokens.png)

| Action | What happens |
| --- | --- |
| Create | Give the token a name you will recognise; the name is unique per account. The secret is shown once, with a *Copy* button, and cannot be recovered afterwards. *Expires in days* is optional and takes 1 to 3650: leave it empty for a token that does not expire on its own |
| Revoke | Clients using it stop working on their next request. The row stays, so you keep the record of what existed |
| Delete | Only offered once a token is revoked or expired, and removes the row for good so the name can be used again |

A working token cannot be deleted: revoke it first. An expired token needs no revoke; it
is refused by the API and can be deleted straight away. Replace a lost secret with a new
token rather than trying to recover the old one.

While a newly created secret is on the screen the language selector is hidden, so a switch
cannot discard a secret you have not copied yet; the next visit to the page brings it back.

## From a token

The JSON API is served under `/api/v1/` and reads the same rows the pages show: the
measurements, the metric registry, per-metric coverage and the import ledger. Every query
is scoped to the token's account, another owner's row is a `404`, and every response
carries an envelope with `contract_version` and `generated_at`. Reads answer `GET` and
`HEAD` only; `POST /api/v1/imports` is the one write, and it is what
[importing from a phone](#importing-from-a-phone) uses.

Send the secret from `/tokens/` as a bearer token:

```sh
curl -fsS -H "Authorization: Bearer <secret>" \
  "https://omron.example.com/api/v1/measurements?metric=systolic_bp&limit=100"
```

`/api/v1/healthz` and `/api/v1/readyz` answer without a token; `/api/v1/`, `/metrics`,
`/measurements`, `/measurements/{id}`, `/summary` and `/imports` need one. [API](api.md)
covers the parameters, the guardrails and every derived number.

The reference is generated from the code and served by the app: `/api/v1/docs` renders the
OpenAPI schema at `/api/v1/openapi.json`, path by path with its parameters and response
shapes, and both are anonymous so a browser can fetch them. The *API reference* link in the
account menu points there.

![The API reference at /api/v1/docs: the endpoints grouped by tag, and the schema list below them](images/api-docs.png)

## From the command line

The browser is not the only way in. Every command below is run from the repository root
of a working copy, or through `docker compose exec omron-data` in a deployed container; see
[deployment](deployment.md#configuration) for the container form. Their output is English
whatever the UI language is.

| Command | What it does |
| --- | --- |
| `uv run python manage.py import_omron PATH --owner alice` | Import every `*.csv` in a directory (or one file) for one owner. `--create-user` creates the account if it does not exist |
| `import_omron PATH --owner alice --dry-run` | Report the counts and write nothing |
| `import_omron PATH --owner alice --replay` | Import a file whose checksum is known, without overwriting stored values |
| `import_omron PATH --owner alice --overwrite` | Apply the file's values and notes where they differ from what is stored |
| `uv run python manage.py coverage --owner alice` | Per metric: count, first, last, and every gap longer than seven days |
| `uv run python manage.py purge_import --id 4 --owner alice` | Delete the rows one import run created, then the run. `--dry-run` reports the row count first |
| `uv run python manage.py make_token --owner alice --name laptop` | Issue an API token and print the secret once. `--expires-days 90` sets an expiry |

`--replay` and `--overwrite` cannot be combined: replay only fills gaps, overwrite
replaces stored readings. A batch stops at the first file it cannot parse and reports
what was imported before the error, so a failed file never leaves a half-written window
behind.
