# Bestandsaufnahme der Referenzprojekte

Stand: 2026-11-27. Anforderung 1.

Nachweisstatus je Aussage: **C** = aus Code belegt, **D** = aus Dokumentation übernommen, **N** = nicht verifiziert. Keiner dieser Status ist ein Integrationsnachweis nach Anforderung 47.

## Analysierte Stände

| Projekt | Repository | Branch / Tag | Commit | Commit-Datum |
|---|---|---|---|---|
| Zielrepository | `/opt/dms-manager` | `feature/v0.1.0` | `6157bef` (Ausgangsstand) | – |
| justUp! lokal | `/opt/justup` | `feature/v1.0.4` | `9c97c801ce3dcffde885e5a8590fc60ea4bf6dc4` | 2026-11-22 |
| justUp! GitHub | `github.com/Gill-Bates/justup` | `main` | `09ebcd18ffc115b132bffef5185e6a95352af837` | 2026-11-15 |
| DMS | `github.com/docker-mailserver/docker-mailserver` | Tag `v17.0.0` | `168b084f1d602355c92fa0b9273e901988be1387` | 2026-11-06 |
| dms-gui | `github.com/audioscavenger/dms-gui` | `main` | `2722ee556e28f736f4c8f9a04c3133fdf7b08d5f` | 2026-10-12 |

Der lokale justUp!-Stand liegt 17 Commits vor `main` und keinen dahinter (110 geänderte Dateien). `main` verlangt `requires-python = ">=3.14"` (Version 1.0.3), der lokale Stand `">=3.14"`. (C)

`requirements.md` und `design.md` nennen `/opt/dms-gui` als Zielrepository; das Verzeichnis existiert nicht, gearbeitet wird in `/opt/dms-manager`.

## justUp!

Pfade relativ zu `/opt/justup`.

| Thema | Befund | Quelle | Status |
|---|---|---|---|
| Stack | FastAPI, Uvicorn, Pydantic v2, Jinja2, SQLite; pytest, Ruff mit Bandit-Regeln | `pyproject.toml` | C |
| Routen | je Fachbereich ein Modul; SSE über `StreamingResponse` | `app/api/`, `app/api/events.py` | C |
| Schemas und Modelle | kein eigenes `schemas`-Paket; Modelle in `models` | `app/models/` | C |
| Services | Fachdienste getrennt von Routen | `app/services/` | C |
| Persistenz | WAL, `busy_timeout`, Foreign Keys; Migrationen; Login-Versuche | `app/db/sqlite/connection.py`, `migrations.py`, `login_attempts.py` | C |
| Passwörter | PBKDF2-HMAC-SHA256, konstante Vergleichszeit | `app/models/users.py` | C |
| CSRF | Double-Submit-Cookie mit Header `X-CSRF-Token` | `app/middleware/csrf.py` | C |
| HTTP-Härtung | CSP (erzwungen und Report-Only), `X-Frame-Options`, Body-Limit | `app/middleware/security_headers.py`, `body_limit.py` | C |
| Frontend | Jinja2-Templates mit Fragmenten; statische Bibliotheken lokal (Chart.js 4.4.1); Node nur für Lint und Tests (ESLint, Stylelint, Playwright, `node --test`) | `app/templates/`, `app/static/`, `package.json` | C |
| Dockerfile | Multi-Stage, parametrisierte Python-Basis, eigene Runtime-Stufe | `docker/Dockerfile` | C |
| Compose | `init`, Healthcheck, `stop_grace_period: 60s`, `cap_drop` mit gezieltem `cap_add`, `no-new-privileges` | `docker/docker-compose.yml` | C |
| CI | `ci.yml`, `docker-build.yml`, `security.yml`, `docs-build.yml` | `.github/workflows/` | C |
| Agentenregeln | Wrapper-Pflicht für schwere Läufe, Testauswahl, keine fremden Prozesse beenden | `AGENTS.md`, `.github/AGENTS.md`, `.github/workflows/AGENTS.md` | C |

### Übernommene Werkzeuge (Anforderung 7.5)

| Werkzeug | Eignungsprüfung | Anpassung |
|---|---|---|
| `tools/test-budget.mjs` | geeignet; rein rechnend, nur Node-Standardbibliothek | Umgebungspräfix `DMS_MANAGER_TEST_` |
| `tools/run-limited.sh` | geeignet mit Einschränkung: CPU-Quota und Prozessgruppen-Aufräumen erfassen keine Container des Docker-Daemons | Präfix und Lock-Verzeichnis umgestellt; Worker-Begrenzung für pytest, Node und Playwright, `npm test`-Umschreibung und Layout-Worker nicht übernommen (Task 2.2); 60 s bis `SIGKILL`; exportiert `DMS_MANAGER_TEST_RUN_CORES` |

Ein Gate-Startskript muss seine Container selbst begrenzen und bei `TERM` und `INT` entfernen.

## DMS v17.0.0

Pfade relativ zum Upstream-Repository am Tag [`v17.0.0`](https://github.com/docker-mailserver/docker-mailserver/tree/v17.0.0).

| Thema | Befund | Quelle | Status |
|---|---|---|---|
| Konten | `postfix-accounts.cf`: `adresse\|{SHA512-CRYPT}hash`, optionale dritte Spalte; Adressen werden kleingeschrieben | `docs/content/config/account-management/provisioner/file.md` | D |
| Aliase | `postfix-virtual.cf` (Leerraum als Trenner, mehrere Ziele mit `,`), `postfix-regexp.cf` | ebenda; `target/scripts/helpers/database/db.sh` | D, C |
| Quotas | `dovecot-quotas.cf`: `konto:grenze`; `ENABLE_QUOTAS` Default `1` beim FILE-Provisioner | `file.md`; `target/scripts/startup/variables-stack.sh` | D, C |
| Änderungserkennung | Prüfsummenvergleich, Intervall `DMS_CONFIG_POLL` (Default `2` s) | `target/scripts/check-for-changes.sh` | C |
| Schreibkoordination | DMS sperrt mit `/tmp/docker-mailserver/<skript>.lock`; Sperren älter als 1 Minute werden entfernt | `target/scripts/helpers/lock.sh` | C |
| Hook | `user-patches.sh` aus dem Config-Volume wird beim Start ausgeführt | `target/scripts/startup/setup-stack.sh` | C |
| Version | `DMS_RELEASE` ist eine Umgebungsvariable im Image; ein von außen lesbarer Laufzeitnachweis ist nicht belegt | `Dockerfile`, `target/scripts/start-mailserver.sh` | C, N |
| Volumes | `/tmp/docker-mailserver/` (Config), `/var/mail/`, `/var/mail-state/`, `/var/log/mail/` | `compose.yaml`, `docs/content/config/advanced/optional-config.md` | D |
| CLI | `setup` und Einzelbefehle (`addmailuser`, `addalias`, `setquota`, …) im Container | `target/bin/`, `docs/content/config/setup.sh.md` | C |
| Rspamd | Web-Oberfläche und API auf Port 11334; Erreichbarkeit und Authentifizierung im internen Netz offen | `docs/content/config/security/rspamd.md` | D, N |
| Logs | `docker logs` als Diagnoseweg; Dateien unter `/var/log/mail/` | `docs/content/config/debugging.md` | D |
| Release | Git-Tag `*.*.*` löst Build und Veröffentlichung aus | `.github/workflows/default_on_push.yml` | C |

Das Image `17.0.0` hat auf Docker Hub (`mailserver/docker-mailserver`) und GHCR den Index-Digest `sha256:95c253916e477c3dcd5caadf182978489f40cfdb29d694ca2bc6a0b51915bbe2` (Registry-Abfrage 2026-11-27).

Defaults in `variables-stack.sh` (C); sie gelten nur für diese Version:

| Default | Variablen |
|---|---|
| `1` | `ENABLE_AMAVIS`, `ENABLE_OPENDKIM`, `ENABLE_OPENDMARC`, `ENABLE_POLICYD_SPF`, `ENABLE_UPDATE_CHECK` |
| `0` | `ENABLE_RSPAMD`, `RSPAMD_GREYLISTING`, `RSPAMD_LEARN`, `ENABLE_SPAMASSASSIN`, `ENABLE_CLAMAV`, `ENABLE_MANAGESIEVE`, `ENABLE_POP3` |
| wie `ENABLE_RSPAMD` | `ENABLE_RSPAMD_VALKEY` |

## dms-gui

Pfade relativ zum Upstream-Repository. Stack und Integrationsmuster werden nicht übernommen (Anforderung 7.6).

| Thema | Befund | Quelle | Status |
|---|---|---|---|
| Stack | Express 5, React 19, better-sqlite3, jsonwebtoken | `backend/package.json`, `frontend/package.json` | C |
| Funktionen | Konten, Aliase, Domains/DNS, Einstellungen, Logins, Serverstatus, Container beenden | `backend/index.js` | C |
| REST-Endpunkte | unter `/api/`: `status`, `infos`, `envs`, `accounts`, `doveadm`, `aliases`, `settings`, `configs`, `roles`, `getLogins`, `logins`, `loginUser`, `refresh`, `logout`, `domains`, `getCount`, `initAPI`, `killContainer` | `backend/index.js` | C |
| Authentifizierung | JWT-Access- und Refresh-Token in `httpOnly`-Cookies, `sameSite: lax`; Admin- und Aktiv-Prüfung; Login-Limit 10 je 15 min im Speicher | `backend/index.js` | C |
| App-Passwörter | `scrypt`, Vergleich mit `timingSafeEqual` | `backend/db.mjs` | C |
| Postfächer und Aliase | Anlegen und Löschen über Befehle im DMS-Container | `backend/accounts.mjs`, `backend/aliases.mjs` | C |
| DMS-Kommunikation | generiertes `rest-api.py` samt Supervisor-Konfiguration im Config-Volume, als Zusatzdienst im DMS-Container | `backend/env.mjs`, `README.md` | C |
| Datenhaltung | SQLite, u. a. `logins`, `accounts`, `aliases`, `domains`, `dns` | `backend/db.mjs` | C |
| Versionen | DMS v15.1.0 unterstützt; v16 als nicht unterstützt markiert (Dovecot 2.4) | `README.md`, Compatibility Chart | D |

| Sicherheitsrisiko | Quelle | Status |
|---|---|---|
| Der Zusatzdienst führt den übergebenen Befehl mit `shell=True` aus; ein API-Key genügt für beliebige Befehle im Mailcontainer | `backend/env.mjs` (`rest-api.py`) | C |
| Debug-Ausgaben enthalten erwarteten und empfangenen API-Key | ebenda | C |
| `AES_SECRET` hat den Default `changeme`; AES-256-CBC ohne Integritätsschutz | `backend/env.mjs`, `backend/db.mjs` | C |
| Ein CSRF-Token wurde in `backend/` nicht gefunden (Textsuche) | `backend/` | N |

### Übernommene Konzepte (Anforderung 1.5)

| Konzept | Umsetzung auf dem justUp!-Stack |
|---|---|
| Verwaltung von Konten, Aliasen und Quotas in einer Oberfläche | Jinja2/HTMX über Service-Layer und versionierten DMS-Adapter, Änderungen als Change_Set |
| Domain- und DNS-Übersicht | Service für DNS-Diagnose, serverseitig gerendert |
| Getrennte App-Logins mit Rollen | Auth-Modul mit SQLite und serverseitigen Sessions |
| Serverstatus-Dashboard | Dashboard-Kacheln; fehlende Beobachtbarkeit wird als Unknown angezeigt |

## Stalwart-Web-UI-Bundle (visuelle Referenz)

Ablage `.agents/webui/`, nicht versioniert. Es wird weder Code noch Asset übernommen (Anforderung 2.6).

| Merkmal | Befund (C) |
|---|---|
| Version | `2.1.1`, `minServerVersion` `1.0.0` (`stalwart-app.json`) |
| Umfang | 77 Dateien, 2,5 MB: 54 JS, 17 WOFF2, 2 JSON, je 1 CSS, HTML, SVG, ICO |
| Einstieg | `index.html` (SHA-256 `fc673a11…bc36b`), `assets/index-BL3keQqb.css` (SHA-256 `f8b4686b…e797e1`) |
| Aufbau | gebaute Single-Page-Anwendung; Seiten-Chunks u. a. Dashboard, Live Tracing, Delivery Trace, Mail Rules, Admin Panel |
| Schriften | Inter, Plus Jakarta Sans, JetBrains Mono |

Lizenz: siehe [licenses.md](licenses.md).
