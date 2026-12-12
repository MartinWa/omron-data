<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/wordmark-on-dark.png">
    <img src="docs/images/wordmark-on-light.png" alt="omron-data" width="260">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/MartinWa/omron-data/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/MartinWa/omron-data/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/MartinWa/omron-data/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/MartinWa/omron-data?label=release"></a>
  <a href="https://github.com/MartinWa/omron-data/pkgs/container/omron-data"><img alt="Container image on GHCR" src="https://img.shields.io/badge/ghcr.io-omron--data%3Alatest-2496ED?logo=docker&amp;logoColor=white"></a>
  <a href="LICENSE"><img alt="License: PolyForm Noncommercial 1.0.0" src="https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-blue"></a>
</p>

Self-hosted home for the history your blood-pressure monitor and scale already hold: one
private SQLite database you run yourself, a server-rendered web UI and a token-authenticated
JSON API.

Your readings live in the OMRON connect app, and the app is the only way to get them out: it
has no API, and it exports a date range at a time as a CSV report. This service imports those
reports, merges them into one history per person, and reads that history back — readings,
report pages, imports and tokens over the pages it serves, and the same data over a
token-authenticated API. The database stays yours: one file on one host, no account anywhere
else, and each person's history is their own.

- One container, one database file: no external services beyond the optional
  release check (`OMRON_UPDATE_CHECK=false` turns it off), no sidecar, no telemetry,
  nothing loaded from a CDN
- Merge, never replace: each export is a window, so imports add to the history and skip
  what is already stored
- Reports over the stored history, each section on its own page behind a sub-navigation:
  an overview of numbers, blood pressure (with AHA-category coloured dots), weight,
  body composition and consistency, plus a drill-down per metric — drawn as inline SVG in either
  theme, with a title on every line, dot and bar that a pointer shows on hover and the arrow
  keys reach from the chart itself, printable, and each chart carries its numbers in a table
- English and Swedish interface, chosen in the account menu and kept in a cookie: display
  numbers and the month names in the report pages' copy and in chart copy follow the language,
  table dates
  stay ISO, and the admin and the API stay English
- Versioned, owner-scoped API with a contract envelope on every response and one write,
  `POST /api/v1/imports`, for an export shared from a phone, where
  a blood-pressure reading is a panel with systolic, diastolic and pulse components,
  matching how it is actually taken
- The import ledger records checksums so repeat imports can skip parsing. A purge removes
  the rows a run created. [Overlapping windows and the ledger](docs/usage.md#overlapping-windows-and-the-ledger)
- [From the command line](docs/usage.md#from-the-command-line): the same import, coverage,
  purge and token commands run from a working copy or through `docker compose exec omron-data`

## What it looks like

The history is one card per event, newest first, narrowed by metric, date range and note. A
blood-pressure event is a panel that expands into the systolic, diastolic and pulse rows it
was taken as — [the readings page](docs/usage.md#the-readings-page).

![The readings page: the filter bar, then one card per event with a badge per group](docs/images/readings.png)

The reports turn the same rows into numbers you can compare: last blood pressure, the weight
and body-composition changes across the window and the last import on the landing overview,
then a page per section with the chart and the readings behind it —
[the reports pages](docs/usage.md#the-reports-pages).

![The reports overview: the range chips, then cards of numbers for last blood pressure, the weight change, the body-fat and skeletal-muscle changes, and the last import](docs/images/reports.png)

Each section opens its own report: a chart over the range you pick, the dashed weekly
average drawn through it, a reference domain where the metric has one, and the readings in a
table under the chart — [blood pressure](docs/usage.md#the-reports-pages), weight,
[body composition](docs/usage.md#composition-display-domains) and consistency.

![The blood-pressure report: the systolic and diastolic chart, its two legend rows, the dashed averages and the AHA category of each dot](docs/images/blood-pressure.png)

Importing is always two steps: preview the file, then confirm to write — [import a
window](docs/usage.md#import-a-window).

![The import preview: the counts for the file, a table of the first ten readings, and the confirm bar](docs/images/import-preview.png)

Tokens are named and revocable, and the secret is shown once — [the tokens
page](docs/usage.md#the-tokens-page).

![The tokens page: named tokens with prefix, creation date, expiry and status](docs/images/tokens.png)

The API reference is served by the app itself, from the same schema the endpoints answer
with — [the API](docs/api.md).

![The API reference at /api/v1/docs: the endpoints grouped by tag, and the schema list below them](docs/images/api-docs.png)

## Quick start

Docker Engine 24 or newer with a current Compose release, on `amd64` or `arm64`, behind a
TLS-terminating reverse proxy.

```sh
mkdir -p data && sudo chown -R 1000:1000 data
cp .env.example .env       # set OMRON_SECRET_KEY, OMRON_ALLOWED_HOSTS and OMRON_TRUSTED_PROXY
docker compose up -d
```

`OMRON_TRUSTED_PROXY` must name your proxy, or every browser login fails the CSRF origin
check — see [proxy headers](docs/deployment.md#proxy-headers). Then attach the proxy to the
`omron-data` network and [create the first account](docs/deployment.md#accounts-and-tokens),
import your first export and read the history. To run from a working copy instead, follow the
[development setup](docs/development.md#setup).

## API

The JSON API at `/api/v1/` is versioned and owner-scoped: every query is filtered
by the token's account and another owner's row is a `404`, every response — errors included —
carries a contract envelope with `contract_version` and `generated_at`, and any method other
than `GET` or `HEAD` is a `405`, with `POST /api/v1/imports` the one write, for importing an
export from a phone. [docs/api.md](docs/api.md) has the endpoints, the parameters,
the guardrails and the error codes.

## Documentation

**Using the app**

- [Usage](docs/usage.md) — the export, the import, and each page
- [API](docs/api.md) — authentication, the envelope and the guardrails; the generated
  reference is at `/api/v1/docs`

**Deploying and running the server**

- [Deployment](docs/deployment.md) — every variable, the reverse proxy, ownership, upgrades
- [Backup and recovery](docs/backup-and-recovery.md)

**Developing**

- [Development](docs/development.md) — setup, the checks, and regenerating the screenshots
  above
- [Contributing](CONTRIBUTING.md) and the [security policy](SECURITY.md)

## Personal data

This repository is public and holds no health data, and it must never hold any: never
commit an export, a database or backup file, a token, a `.env` file or a real hostname. The
screenshots under `docs/images/` come from a synthetic history, generated by
`tools/seed_demo.py` and imported through the normal import path. [SECURITY.md](SECURITY.md#personal-data)
lists what counts as personal data.

## License

PolyForm Noncommercial 1.0.0: source-available, not OSI open source. Run, modify and share it
for any noncommercial purpose, including a home lab, a nonprofit or research use. Commercial
use needs a separate license. Direct licensing inquiries to this repository's Discussions. See
[LICENSE](LICENSE) and [NOTICE](NOTICE).

You keep your copyright and grant the project the rights to license your contributions
under other terms when you sign the [CLA](CLA.md).
