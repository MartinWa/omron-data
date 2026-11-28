<h1 align="center">omron-data</h1>

<p align="center">
  <a href="https://github.com/MartinWa/omron-data/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/MartinWa/omron-data/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/MartinWa/omron-data/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/MartinWa/omron-data?label=release"></a>
  <a href="https://github.com/MartinWa/omron-data/pkgs/container/omron-data"><img alt="Container image on GHCR" src="https://img.shields.io/badge/ghcr.io-omron--data%3Alatest-2496ED?logo=docker&amp;logoColor=white"></a>
  <a href="LICENSE"><img alt="License: PolyForm Noncommercial 1.0.0" src="https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-blue"></a>
</p>

Self-hosted import of the OMRON connect report into a private SQLite database, with a
server-rendered web UI and a read-only JSON API.

OMRON has no usable API for private use: the app is the only way to get your history out,
and it exports a date range at a time. This service imports those exports, merges them into
one history per person, and reads it back over the pages it serves — readings, dashboards,
imports and tokens — and over a token-authenticated API. The database stays yours: one file
on one host, no account anywhere else, and each person's history is their own.

- One container, one database file: no external services, no sidecar, no telemetry,
  nothing loaded from a CDN
- Merge, never replace: each export is a window, so imports add to the history and skip
  what is already stored
- Dashboards over the stored history, each section on its own page behind a sub-navigation:
  overview with KPIs and extremes, blood pressure (with AHA-category coloured dots), weight &
  composition, and consistency, plus a drill-down per metric — drawn as inline SVG in either
  theme with a hover title on every line, dot and bar (the dots are keyboard-focusable),
  printable, and each chart carries its numbers in a table
- Read-only, versioned, owner-scoped API with a contract envelope on every response, where
  a blood-pressure reading is a panel with systolic, diastolic and pulse components,
  matching how it is actually taken
- [Overlapping windows and the ledger](docs/usage.md#overlapping-windows-and-the-ledger):
  every import is recorded with its checksum, so importing the same file twice is free and
  a wrong file can be undone exactly
- [From the command line](docs/usage.md#from-the-command-line): the same import, coverage,
  purge and token commands run from a working copy or through `docker compose exec omron-data`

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
`omron-data` network and [create the first account](docs/deployment.md#accounts-and-tokens).
Running from a working copy instead of a container is [development setup](docs/development.md#setup),
with one extra step: [collecting the static files](docs/deployment.md#static-files-and-the-read-only-root).
[Deployment](docs/deployment.md) covers every variable, both proxy patterns, upgrades and
ownership.

## API

The read-only JSON API at `/api/v1/` is versioned and owner-scoped: every query is filtered
by the token's account and another owner's row is a `404`, every response — errors included —
carries a contract envelope with `contract_version` and `generated_at`, and any method other
than `GET` or `HEAD` is a `405`. [docs/api.md](docs/api.md) has the endpoints, the parameters,
the guardrails and the error codes.

## Documentation

**Using the app**

- [Usage](docs/usage.md) — the export, the import, and each page
- [API](docs/api.md) — authentication, the envelope and the guardrails; the generated
  reference is at `/api/v1/docs`

**Running the server**

- [Deployment](docs/deployment.md) — every variable, the reverse proxy, ownership, upgrades
- [Backup and recovery](docs/backup-and-recovery.md)

**Contributing**

- [Development](docs/development.md), [contributing](CONTRIBUTING.md) and the
  [security policy](SECURITY.md)

## Personal data

This repository is public and holds no health data, and it must never hold any: never
commit an export, a database or backup file, a token, a `.env` file or a real hostname.
[SECURITY.md](SECURITY.md#personal-data) lists what counts as personal data.

## License

PolyForm Noncommercial 1.0.0: source-available, not OSI open source. Run, modify and share it
for any noncommercial purpose, including a home lab, a nonprofit or research use. Commercial
use needs a separate license, arranged through this repository's Discussions. See
[LICENSE](LICENSE) and [NOTICE](NOTICE).

Contributions are accepted under the [CLA](CLA.md), which keeps your copyright and grants
the project the rights that dual licensing needs.
