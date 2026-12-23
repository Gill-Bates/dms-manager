# Licenses

DMS Manager is released under the MPL-2.0 license. The `gillbates-*` libraries are proprietary (Gill-Bates Proprietary
Non-Commercial Software License) and ship only as compiled modules. This page lists the licenses of what it uses and
ships, and the attribution for code adapted from another project.

## Docker Mailserver

The DMS Manager image is built on the official [Docker Mailserver](https://github.com/docker-mailserver/docker-mailserver)
image (MIT). The project replaces one DMS helper in it, `helpers/error.sh`, with a modified copy of the v17.0.0 file
(changed: `_shutdown`), kept in `docker/image/patches/error.sh`. That file is under the MIT License, Copyright (c) the
docker-mailserver contributors.

## Runtime dependencies

These are the licenses of the Python packages in the runtime image, taken from the installed package metadata with
`tools/list_licenses.py`. Versions are pinned in `pyproject.toml` and `uv.lock`.

| Package | Version | License | Purpose |
| --- | --- | --- | --- |
| FastAPI | 0.165.2 | MIT | HTTP routing, validation, OpenAPI |
| Starlette | 1.10.0 | BSD-3-Clause | ASGI toolkit used by FastAPI |
| Uvicorn | 0.56.0 | BSD-3-Clause | ASGI server |
| Pydantic, pydantic-core | 2.14.4, 2.50.5 | MIT | Data validation and schemas |
| Jinja2, MarkupSafe | 3.1.6, 3.0.4 | BSD-3-Clause | Templates with autoescaping |
| cryptography | 51.0.1 | Apache-2.0 or BSD-3-Clause | AES-256-GCM for backups, TLS certificates |
| passlib | 1.9.6 | BSD-3-Clause | SHA512-CRYPT password hashes |
| dnspython | 2.9.2 | ISC | MX and TXT lookups of the DNS diagnostics |
| gillbates-logging | 0.17.5 | Proprietary (non-commercial) | Single-line, sanitized log output |
| gillbates-shutdown-handler | 0.14.1 | Proprietary (non-commercial) | Clean shutdown on `SIGINT` and `SIGTERM` |
| gillbates-geoip | 0.15.1 | Proprietary (non-commercial) | Local GeoLite2 country and ASN lookups and database updates |
| gillbates-github-release-checker | 0.3.5 | Proprietary (non-commercial) | Hardened GitHub latest-release fetch and version ordering for the update check |
| gillbates-country-flags | 0.5.1 | Proprietary (non-commercial) | Bundled country flag SVGs |
| geoip2 | 5.4.0 | Apache-2.0 | GeoLite2 database lookup API |
| maxminddb | 3.3.0 | Apache-2.0 | Local MaxMind database reader |

Other transitive dependencies are `aiohappyeyeballs`, `aiohttp`, `aiosignal`, `annotated-doc`, `annotated-types`,
`anyio`, `attrs`, `certifi`, `cffi`, `charset-normalizer`, `click`, `frozenlist`, `h11`, `idna`, `multidict`,
`opentelemetry-api`, `propcache`, `pycparser`, `requests`, `typing_extensions`, `typing-inspection`, `urllib3` and
`yarl`. Run `uv run --no-sync python tools/list_licenses.py` for their licenses.

## Frontend libraries and fonts

The web interface serves these files from `app/static/vendor/`; nothing loads from a CDN. The file
`MANIFEST.json` there records the npm source, integrity value and checksums of every file.

| Library | Version | License |
| --- | --- | --- |
| Bootstrap | 5.3.9 | MIT |
| htmx | 2.0.11 | 0BSD |
| Chart.js | 4.4.1 | MIT |
| GridStack | 14.0.0 | MIT |
| Swagger UI | 5.36.0 | Apache-2.0 |
| Material Icons | 1.13.14 | Apache-2.0 |
| IBM Plex Sans, JetBrains Mono (Latin subsets, `@fontsource`) | 5.3.0 | OFL-1.1 |

Country flags come from flag-icons 7.3.2 (MIT), bundled by `gillbates-country-flags`. Its installed package includes
the upstream license notice. The GeoLite2 databases contain GeoLite2 data created by MaxMind, available from
[MaxMind](https://www.maxmind.com/); the manager downloads them through the P3TERX mirror. See
[IP geolocation](features/ip-geolocation.md) for lookup and download behavior.

## Documentation site

The documentation site uses [IBM Plex Sans](https://github.com/IBM/plex) (Copyright 2019 IBM Corp.), licensed under the
SIL Open Font License 1.1. The license text is in [`assets/fonts/LICENSE-OFL.txt`](assets/fonts/LICENSE-OFL.txt).

## Code adapted from justUp!

`tools/run-limited.sh` and `tools/test-budget.mjs` are adapted from [justUp!](https://github.com/Gill-Bates/justup),
which is MIT licensed:

```text
MIT License

Copyright (c) 2026 Gill-Bates

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

The embedded metric store (`app/metrics/tsdb.py`) follows the design of the time-series stores of the author's own
projects WireBuddy and justUp! in a new implementation; no code was copied.
