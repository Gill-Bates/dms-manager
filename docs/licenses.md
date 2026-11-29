# Lizenzen und Abhängigkeiten

Stand: 2026-11-27. Anforderungen 2, 5.5 und 17.5. Die analysierten Commits stehen in [inventory.md](inventory.md).

## Referenzprojekte

| Projekt | Lizenz | Beleg | Folge |
|---|---|---|---|
| Zielrepository | Apache-2.0 | `LICENSE` | – |
| DMS | MIT | `LICENSE` am Tag `v17.0.0` | Nutzung des unveränderten Images; kein Code übernommen |
| justUp! | MIT | `/opt/justup/LICENSE` | Übernahme zulässig mit Copyright- und Lizenzhinweis |
| dms-gui | AGPL-3.0 | `LICENSE` | nur Konzepte, kein Code |
| Stalwart Web UI | AGPL-3.0 oder Stalwart Enterprise License v1 | `README.md` und `LICENSES/` in `stalwartlabs/webui` (`main`) | nur visuelle Referenz |

Das Bundle unter `.agents/webui/` enthält keine eigene Lizenzdatei; die Zuordnung zum Upstream-Repository ist nicht verifiziert. Die Lizenzen der enthaltenen Schriften sind nicht geprüft.

## Folgen der AGPL bei dms-gui

- Codeübernahme: Ein Werk mit übernommenem AGPL-Code ist als Ganzes unter der AGPL weiterzugeben.
- Netzwerkbereitstellung: Nach § 13 ist Nutzern einer geänderten Fassung über das Netzwerk der Quellcode anzubieten.
- Zielrepository: Apache-2.0 bliebe für das Gesamtwerk nicht ausreichend.

Eine Übernahme setzt eine dokumentierte, ausdrückliche Freigabe voraus (Anforderung 2.3). Es liegt keine vor. Diese Einordnung ist keine Rechtsberatung.

## Laufzeitabhängigkeiten

| Paket | Zweck und Abgrenzung zur Standardbibliothek | Lizenz | Lizenzstatus |
|---|---|---|---|
| IBM Plex Sans 5.3.0 (`@fontsource/ibm-plex-sans`) | Einheitliche GUI-Schrift; lokal ausgelieferte Latin-WOFF2-Dateien in 400, 500, 600 und 700 | OFL-1.1 | Original-Lizenz und SHA-256 je Datei in `app/static/vendor/ibm-plex-sans/` und `MANIFEST.json`; npm-Tarballintegrität geprüft |
| FastAPI | ASGI-Routing, Validierung, OpenAPI; nicht in der Standardbibliothek | MIT | nicht verifiziert |
| Uvicorn | ASGI-Server; `http.server` ist kein ASGI-Server | BSD-3-Clause | nicht verifiziert |
| Pydantic v2 | Laufzeitvalidierung und Schemaexport; `dataclasses` validiert nicht | MIT | nicht verifiziert |
| Jinja2 | Templates mit Autoescaping; `string.Template` bietet keines | BSD-3-Clause | nicht verifiziert |
| `gillbates-logging` 0.10.0 | einzeilige, bereinigte Logzeilen mit stdout/stderr-Trennung; `logging` allein bietet das nicht | MIT | aus Paketmetadaten belegt |
| `gillbates-shutdown-handler` 0.10.0 | SIGINT/SIGTERM-Weitergabe an den Uvicorn-Handler; Quelle per Git-Tag, Commit in `uv.lock` | MIT | aus Paketmetadaten belegt |
| `passlib==1.9.5` | SHA512-CRYPT; `crypt` ist seit Python 3.14 entfernt | BSD-3-Clause | aus Paketmetadaten und Lizenzdatei belegt |
| `cryptography==50.0.2` | AES-256-GCM für verschlüsselte Sicherungen und Konfigurations-Snapshots; die Standardbibliothek enthält keine authentifizierte Verschlüsselung | Apache-2.0 oder BSD-3-Clause | aus Paketmetadaten und Lizenzdateien belegt; PyPI und OSV melden für 50.0.2 keine Schwachstellen (2026-11-27) |
| `dnspython==2.9.2` | MX- und TXT-Abfragen der DNS-Diagnose mit Zeitgrenze; die Standardbibliothek löst nur Adressen auf (`socket.getaddrinfo`) und kennt keine MX-/TXT-Abfrage | ISC | aus PyPI-Metadaten belegt; PyPI meldet für 2.9.2 keine Schwachstellen (2026-11-27) |
| Bootstrap 5, HTMX, Chart.js, Material Icons | vorgegebener Frontend-Stack | MIT, 0BSD, MIT, Apache-2.0 | nicht verifiziert |
| GridStack.js 14.0.0 | direkt-manipulierbare Dashboard-Anordnung nach Anforderung 6.4 und 50 | MIT | Paketlizenz und NPM-Integrität belegt; Dateien werden lokal unter `app/static/vendor/gridstack/` ausgeliefert |
| Swagger UI 5.36.0 (`swagger-ui-dist`) | interaktive API-Dokumentation aus lokalen Dateien; FastAPI liefert sie nur über ein CDN aus | Apache-2.0 | aus npm-Metadaten, `LICENSE`, `NOTICE` und der Drittlizenzdatei des Bundles belegt; Prüfsummen in `app/static/vendor/MANIFEST.json` |

Die mit „nicht verifiziert“ markierten Lizenzen und alle transitiven Abhängigkeiten sind vor der Festlegung der Versionen (Tasks 2.1 und 2.3) zu prüfen.

## passlib 1.9.5

Die Abhängigkeit steht in `pyproject.toml` in der Gruppe `integration-gate`; `uv.lock` hält Version und SHA-256-Hashes fest. Der Image-Build des Gate-Runners installiert ohne Extras, nur aus dem Wheel und mit Hash-Prüfung:

```text
uv sync --locked --only-group integration-gate --no-build
```

Eine Versionsänderung erfolgt in `pyproject.toml`, anschließend `uv lock`; beide Dateien werden gemeinsam versioniert.

| Prüfung (2026-11-27) | Ergebnis |
|---|---|
| OSV und PyPI-Schwachstellenliste für 1.9.5 | keine Einträge |
| Herkunft | PyPI-Attestierung: Trusted Publishing aus `github.com/notypecheck/passlib`, `publish.yml` |
| Wheel-Inhalt | keine `.pth`- und keine Binärdateien |
| `requires-python` | `>=3.11` |

**Lieferkettenrisiko:** 1.9.5 ist kein Release des ursprünglichen Projekts, sondern einer Weiterführung unter neuer Pflege, veröffentlicht unter demselben PyPI-Namen. Die vorige Version 1.7.4 stammt von 2020, 1.9.5 vom 2026-11-23. Ein Code-Audit liegt nicht vor; „keine Einträge“ ist bei einem so jungen Release kein Sicherheitsnachweis. Vor produktivem Einsatz ist die Prüfung zu wiederholen und die Wahl zu bestätigen.

Kompatibilität mit Python 3.14/3.14 und DMS ist nicht verifiziert (Task 1.4).

## Aus justUp! übernommener Code

`tools/run-limited.sh` und `tools/test-budget.mjs` sind angepasste Fassungen. Lizenzhinweis:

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

## Eingebetteter Metrikspeicher

`app/metrics/tsdb.py` folgt dem Aufbau der dateibasierten TSDB aus den eigenen Projekten WireBuddy und
justUp (Autor Gill-Bates, MIT-Lizenz) in einer schlanken, neu geschriebenen Form; Code wurde nicht
kopiert. Keine neue Laufzeitabhängigkeit.
