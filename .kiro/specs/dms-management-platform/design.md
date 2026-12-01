# Design Document

## Overview

Dieses Design beschreibt die Architektur des DMS Manager (DMS Management Platform) auf Basis des freigegebenen `requirements.md` (Anforderungen 1–51). Ziel ist nicht eine fertige Implementierung, sondern ein prüfbares Zielbild: ein technischer Integrationsnachweis gegen das offizielle, unveränderte Docker-Mailserver-Image (DMS), eine Contract-First-Architektur mit versionierten Adaptern und eine ausführbare, navigierbare Designvorlage (Prototyp) auf dem verbindlichen justUp!-Stack.

Das Design folgt der vom Nutzer vorgegebenen Reihenfolge: Es beginnt mit der **technischen Machbarkeit der sicheren DMS-Anbindung und dem Integrations-Gate (Anforderung 47)**, weil jede weitere Architekturentscheidung davon abhängt, ob die zentralen DMS-Operationen aus einem separaten Management_Container ohne vollen Docker-Socket, ohne Zusatzdienst im DMS_Container und ohne generische Shell erreichbar sind. Erst danach werden Zustandsmodell, Contract-First-API, Apply-Engine, Sicherheits-, Deployment-, Backup-, GUI- und Test-Konzept entwickelt.

### Verbindlicher Technologiestack

| Ebene | Festlegung | Begründung / Quelle |
|---|---|---|
| Sprache | Python, Mindestversion 3.14 (`requires-python = ">=3.14"`), Ziel-/Runtime-Version 3.14 | Anforderung 5.1/5.2; lokaler justUp!-Stand `pyproject.toml` (`requires-python = ">=3.14"`, HEAD `9c97c80`) |
| Web-Framework | FastAPI + Uvicorn (ASGI), Pydantic v2 | Anforderung 5.3; `/opt/justup/pyproject.toml` (`fastapi`, `uvicorn`, `pydantic>=2`) |
| Persistenz | SQLite (WAL, `busy_timeout`, Foreign Keys) | Anforderung 5.3/41; `/opt/justup/app/db/sqlite/connection.py` |
| Templates | Jinja2 (Autoescaping) | Anforderung 6.1; justUp! `app/templates` |
| Interaktion | HTMX + Vanilla JS (nur wo HTMX nicht reicht) | Anforderung 6.2; justUp! `app/static/js/htmx.min.js` |
| Gestaltung und UX | Stalwart Web UI als Referenz für die gesamte Oberfläche; eigenständiges Designsystem mit Bootstrap 5, CSS und Material Icons | Anforderungen 6, 31–33, 50–51; Referenzbundle `.agents/webui/` |
| Typografie | Orientierung an Inter (Fließtext), Plus Jakarta Sans (Überschriften) und JetBrains Mono (technische Werte) im Referenzbundle; DMS-gerechte Anpassungen nach 31.10, separate Lizenzprüfung und lokale Auslieferung | `.agents/webui/assets/index-BL3keQqb.css`; keine ungeprüfte Asset-Übernahme |
| Dashboard_Kacheln und Karten | Bootstrap 5 (Grid, Card) und dasselbe Designsystem wie Navigation, Tabellen, Formulare und Dialoge | Anforderung 6.7, 31.9, 50.14 |
| Diagramme | Chart.js (v4.4.1 im justUp!-Stand), ausschließlich für Diagramm_Kacheln und Zeitreihen; Kennzahl_Kacheln ohne Chart.js | Anforderung 6.3/6.8; justUp! `app/static/js/chart.umd.min.js` |
| Kachel-Anordnung | GridStack.js (v14.0.0 im justUp!-Stand), optional und nur im Dashboard; ohne GridStack voll bedienbares Standard_Layout | Anforderung 6.4, 50.6; justUp! `app/static/js/gridstack-all.min.js` |
| Node.js | ausschließlich Dev-Tooling (ESLint, Stylelint, Playwright, `node --test`), nicht im Runtime-Image | Anforderung 7.1/7.2; justUp! `package.json` |
| Container | genau zwei: Management_Container + DMS_Container | Anforderung 4/30.4 |

Ausgeschlossen (Anforderung 7.1): React, Vue, Angular, Tailwind, Next.js, Nuxt, Node.js-Produktionsserver. Keine zusätzlichen Datenbank-/Cache-Dienste (Anforderung 5.6): kein Redis, kein PostgreSQL als eigener Container; das Rspamd-Valkey-Backend läuft ausschließlich innerhalb des DMS_Container (Anforderung 40.7).

### Lizenzlage (Anforderung 2)

Aus den Lizenzdateien belegt: justUp! steht unter **MIT** (`/opt/justup/LICENSE`), das Zielrepository `/opt/dms-gui` unter **Apache 2.0** (`/opt/dms-gui/LICENSE`). DMS steht unter MIT (Upstream, in der Design-Phase gegen die Lizenzdatei der unterstützten Version zu bestätigen). Für Referenzprojekt_dms_gui ist die Lizenz gegen dessen `LICENSE` zu prüfen; bis zu einer ausdrücklichen Freigabe des Projektverantwortlichen werden daraus **ausschließlich Konzepte** übernommen, kein Code (Anforderung 2.3/2.4). Das Integrationsmuster von dms-gui (generiertes Python-REST-Skript als Volume in den DMS_Container gemountet und dort als Zusatzdienst betrieben) wird ausdrücklich **nicht übernommen** (Anforderung 3.5, 7.6), weil es Anforderung 3.5 verletzt.

### Nachweis-Kennzeichnung

Quellenbeleg und Integrationsnachweis werden getrennt geführt:

| Ebene | Status und Bedeutung |
|---|---|
| Quellenbeleg | Aus Code belegt, aus Dokumentation übernommen oder nicht verifiziert; jeweils mit versionsgebundener Quelle |
| Integration | Nach Anforderung 47 nachgewiesen oder nicht verifiziert; nur ein ausgeführter Gate-Test zählt als Nachweis |
| Machbarkeitsbewertung | Ein nicht realisierbarer Weg trägt Ursache und Einschränkung; die Bewertung ersetzt keinen erfolgreichen Integrationsnachweis |

In diesem Design liegt noch kein ausgeführter Gate-Nachweis vor. Quellenbelege sind keine Funktionsfreigabe.

---

## Teil A — Integrations-Gate und Machbarkeit der DMS-Anbindung (Anforderung 47, 12)

Dieser Teil ist dem restlichen Design vorangestellt. Solange das Gate nicht bestanden ist, bleiben Container-Entscheidung (Anforderung 4.7) und reale DMS-Operationen **vorläufig** und hinter dem Gate gesperrt (Anforderung 36.4). Die gate-unabhängige Produktbasis darf gegen Simulation, temporäre Verzeichnisse und netzseitige Proben entstehen; daraus folgt keine Freigabe realer DMS-Funktionen.

### A.1 Rahmenbedingungen aus Anforderung 3 und 12

Jeder Integrationsweg wird gegen harte Randbedingungen bewertet:

- kein vollständiger Docker-Socket im Management_Container (Anforderung 3.6);
- kein Zusatzdienst, Skript oder Prozess der Management_App im DMS_Container (Anforderung 3.5);
- keine generische Remote-Shell und kein Endpunkt für frei wählbare Befehle (Anforderung 3.7);
- unverändertes offizielles Image, kein Fork, kein Overlay (Anforderung 3.1/3.2);
- jede Apply_Klasse ohne privilegierten Modus und ohne Zusatz-Capabilities außerhalb der nach Anforderung 34 begründeten (Anforderung 45.12).

### A.2 Bewertung der Integrationswege

Zentrale Erkenntnis aus der DMS-Dokumentation: DMS ist dateibasiert (Slogan „Keep it simple and versioned“, nur Konfigurationsdateien, keine SQL-Datenbank) und beobachtet seine Config-Volume-Dateien über `DMS_CONFIG_POLL` (Default 2 s) laufend auf Änderungen — **belegt** aus der Environment-Doku. Das ist die tragende Grundlage für eine socket-freie Anbindung.

| Weg | Mechanismus | Nachweisstatus | Rechte / Risiko |
|---|---|---|---|
| Geteilte Config-Dateien | DMS liest dokumentierte Konten-, Alias- und Quotadateien aus seinem Config-Volume; das Mount- und Rechte-Modell muss dem Manager ausschließlich freigegebene Mutationen erlauben | **nicht verifiziert** (sichere Rechtebegrenzung und atomare Ersetzung noch offen) | Ein vollständig schreibbares `config/` erlaubt auch das Anlegen von `user-patches.sh` und damit Codeausführung beim nächsten Container-Recreate. Anwendungscode-Allowlist und fehlender Docker-Socket begrenzen einen bereits kompromittierten Prozess hier nicht. Blockierendes Gate-Kriterium nach 12.10/12.11. |
| Passwort-Hashing | `SHA512-CRYPT` mit `passlib==1.9.5`, API `passlib.hash.sha512_crypt`, Dovecot-Präfix `{SHA512-CRYPT}` | **nicht verifiziert** gegen DMS; Format aus v17-Dokumentation übernommen | Python `crypt` ist seit 3.14 entfernt. Salt und Arbeitsfaktor werden explizit dokumentiert und auf Python 3.14 sowie gegen DMS-Login geprüft; kein eigenes Hashverfahren. Klartext bleibt an die Anfrage gebunden. |
| `setup`-CLI | nur innerhalb des DMS_Container; von außen nur über Socket/exec erreichbar | **nicht realisierbar** ohne Socket | `setup` erfordert `docker exec` → scheidet aus (Anforderung 3.6). Ersatz: direkte, validierte Pflege der Config-Dateien über den Config_Manager. |
| `doveadm` (Quota-Ist, Training) | läuft im DMS_Container | **nicht verifiziert**, kein freigegebener direkter Prozesszugriff | Quota-Soll ist dateibasiert. IMAP `GETQUOTAROOT` und Rspamd-Controller-Training sind eigenständige alternative Wege; Zugriff und nötige Anmeldedaten sind separat nachzuweisen. Quota-Ist läuft über den freigegebenen Master-Account (siehe A.10); Training bleibt ohne Nachweis nicht unterstützt. |
| `postqueue`/`postsuper` | Mail-Queue-Anzeige und -Aktion im DMS_Container | **nicht realisierbar** ohne Socket | Queue (Anforderung 20) ist nicht zentral; ohne freigegebenen Ausführungskanal als nicht unterstützt kennzeichnen. |
| Rspamd-Controller-HTTP-API | Port 11334 im Container-Netz; Passwort nötig | **plausibel/unverifiziert** | Erreichbar nur im internen Netz; Auth über gesetztes Controller-Passwort. Nicht zentral (Anforderung 47.5); blockiert Gate nicht. Erreichbarkeit + Auth im Gate zeigen. |
| Logzugriff | DMS dokumentiert Docker-Logs als Diagnoseweg; Dateien unter `/var/log/mail` im Container | **plausibel/unverifiziert** | Ohne Socket nur über geteiltes Log-Volume (falls mountbar) erreichbar. Nicht zentral; betroffene Kategorien ggf. als Einschränkung (Anforderung 21.6). |
| Versions-/Dienst-/Env-Beobachtung | Version aus Image-Tag/Config-Volume-Markern; Dienst-Ist nur über Verhalten/Port | **plausibel/unverifiziert** | Reiner Konfigurationswert gilt als `Unknown`, bis Verhalten den Zustand bestätigt (Anforderung 13.9, 40.11). Start-Env nur aus Startkonfiguration, nicht aus interaktiven Sessions (Anforderung 45.6). |
| Container_Recreate | Neuerstellung des DMS_Container | **nicht realisierbar** ohne Socket/Deployment-Mechanismus | Default-Weg: validierter **Deployment_Export** (Compose/Env), vom Betreiber angewendet (Anforderung 45.9; Erstexport `dms.env` siehe ADR-004). Status `AwaitingExternalApply`. |

### A.3 Folgen eines kompromittierten Management_Container (Anforderung 12.8)

| Folge | Begrenzende Maßnahme |
|---|---|
| Lesbar: Verwaltungsdaten und Passwort-Hashes; native DKIM-Schlüssel nur bei freigegebenem Dateizugriff | Schlüsselreferenzen statt Schlüsselmaterial in Sollzustand und Change_Sets, native Schlüsseldateien mit minimalen Rechten; Sicherungen mit Geheimnissen authentifiziert verschlüsseln (27.2, 46.12). Ein kompromittierter Prozess kann die ihm zugänglichen Daten lesen. |
| Veränderbar: DMS-Config-Dateien (Konten, Aliase, Rspamd-Overrides) | Volume so eng wie möglich; Drift-Erkennung meldet externe/unautorisierte Änderungen (Anforderung 44.5); keine automatische Reconciliation |
| Erreichbar: Rspamd-Controller | nur internes Netz, Controller-Passwort; Veröffentlichung nur HTTP(S)-Port der GUI (Anforderung 34.8) |
| Codeausführung in DMS durch ausführbare Config-Hooks oder Overrides | Bei vollständig schreibbarem Config-Verzeichnis möglich; verhindert werden muss bereits das Anlegen/Ersetzen solcher Dateien durch die Betriebssystemrechte. Tragfähigkeit des begrenzten Mount-Modells ist offen und blockiert das Gate. |

### A.4 Gate-Prototyp (Anforderung 47.1/47.2/47.9)

> **Entscheidung ADR-001 (Projektverantwortlicher, 2026-11-28, Gate-Paket M2b):** Gate-Modell ist M2b: `managed/` per Host-Mount `nosymfollow`, DMS lesend (Config-Wurzel und `managed/`), Manager einziger Schreiber mit Sperrdatei, Ledger-Hash und Compare-and-swap; Version per Betreiberdeklaration plus Verhaltensproben; Adressgrenze gegen Substring-Kollisionen im Manager. Umsetzung: `tools/integration-gate/`.

Der Integrations-Prototyp ist eine eigenständige, reproduzierbar startbare Testanwendung (`tools/integration-gate/`) gegen das offizielle, unveränderte Image. Aufbau: Docker-Compose mit DMS_Container und einem minimalen Python-Runner im Management_Container. Vor dem ersten Lauf werden Test-Wrapper und gepinnte Runner-Abhängigkeiten bereitgestellt; die vollständige Produktbasis ist keine Voraussetzung.

Vorbedingung für einen erfolgreichen Gate-Lauf ist ein nachgewiesenes Rechte-Modell: Der Runner darf freigegebene Konfiguration ändern, aber keine Hooks wie `user-patches.sh` anlegen oder ersetzen. Zugleich müssen atomare Ersetzung, Dateirechte, Sichtbarkeit in DMS und konkurrierende Schreibzugriffe funktionieren. Ein vollständig schreibbares Config-Verzeichnis erfüllt diese Vorbedingung nicht; Einzeldatei-Bind-Mounts werden wegen Ersetzbarkeit und Inode-Bindung nicht ungeprüft als Lösung festgelegt. Gibt es keinen tragfähigen Weg, bleibt das Gate nicht bestanden und die Architekturentscheidung offen.

Testfälle (Anforderung 47.2) mit Soll-Nachweis:

| # | Operation | zu prüfender Weg | Zentral? | Nachweisziel |
|---|---|---|---|---|
| 1 | DMS-Version sicher erkennen | Image-/Config-Marker + Verhaltensprobe | ja | nachgewiesen |
| 2 | Aktive Dienste/Capabilities ermitteln | Verhaltens-/Portprobe | ja | nachgewiesen |
| 3 | Postfach anlegen | `postfix-accounts.cf` + SHA512-CRYPT | ja | nachgewiesen |
| 4 | Passwort ändern | Hash in `postfix-accounts.cf` | ja | nachgewiesen |
| 5 | Alias verwalten | `postfix-virtual.cf`/`postfix-regexp.cf` | ja | nachgewiesen |
| 6 | Quota verwalten (Soll) | `dovecot-quotas.cf` | ja | nachgewiesen |
| 7 | Rspamd-Status/Statistik lesen | Controller-API 11334 | **nein** | separater Nachweis; blockiert Gate nicht |
| 8 | Dokumentierte Konfigänderung anwenden | Config-Datei + Poll-Übernahme | ja | nachgewiesen |
| 9 | Tatsächlichen Zustand zurücklesen | Config-Datei re-parse + Verhaltensprobe | ja | nachgewiesen |
| 10 | Externe Konfigänderung erkennen | Datei-Hash/Re-parse-Vergleich | ja | nachgewiesen |

Logzugriff wird geklärt (Docker-Logs vs. Datei), ist aber nicht zentral.

**Bestehenskriterium (Anforderung 47.5):** Gate gilt nur dann als bestanden, wenn die zentralen Operationen 1–6 und 8–10 unter Einhaltung der Anforderungen 3, 4, 11, 12 und 45 realisierbar sind. Operation 7 und der Logzugriff blockieren das initiale Gate nicht. Scheitert eine zentrale Operation, wird das Gate als **nicht bestanden** ausgewiesen und Alternativen mit Restrisiko vorgelegt (Anforderung 47.6).

Zusatzfälle erhalten eigene Capability-Ergebnisse: Einzelziel-, Mehrfachempfänger-, verschachtelte, Catch-all- und Regex-Aliase mit und ohne Quotas; Zustellung an reguläre Postfächer bei Catch-all; Domain ohne Einträge und Domain mit erstem Eintrag; Versions- und Recreate-Erkennung sowie Beobachtung einer konkreten exportierten Deployment-Einstellung. Ein positiver Zentraltest gibt keine nicht getestete Variante frei. Protokollbanner allein identifizieren keine DMS-Release-Version; der tatsächlich lesbare, versionsgebundene Nachweisweg ist im Report anzugeben.

**Stand:** Gate DMS 17.0.0 bestanden mit Einschränkung (M2b, Sperre plus Ledger plus Compare-and-swap, Alternative E); Ergebnis in `.agents/contracts/integration/gate-result-17.0.0.json`. Nicht nachgewiesen bleiben Rspamd-Controller, Logzugriff über Docker, Queue und Container_Recreate.

Quellen für die Papierbewertung: [v17 FILE-Provisioner](https://github.com/docker-mailserver/docker-mailserver/blob/v17.0.0/docs/content/config/account-management/provisioner/file.md), [v17 Changedetector](https://github.com/docker-mailserver/docker-mailserver/blob/v17.0.0/target/scripts/check-for-changes.sh), [v17 Hook-Ausführung](https://github.com/docker-mailserver/docker-mailserver/blob/v17.0.0/target/scripts/startup/setup-stack.sh), [Python: entferntes crypt-Modul](https://docs.python.org/3.14/library/crypt.html), [Passlib 1.9.5: Paket, API und Lizenz](https://pypi.org/project/passlib/1.9.5/). Passlib liefert SHA512-CRYPT, das die Ziel-Standardbibliothek nicht anbietet; Lizenz BSD-3-Clause, ohne optionale Extras. Python-, DMS- und Laufzeitverträglichkeit bleiben durch Task 1.4 nachzuweisen.

---

## Architecture

### A.5 Container-Architektur (Anforderung 4)

Eine **Ein-Container-Lösung** würde Management_App und DMS im selben Container bündeln und damit entweder das Image modifizieren (Verstoß gegen Anforderung 3.1/3.2) oder einen Zusatzprozess im DMS_Container betreiben (Verstoß gegen 3.5). Daher ist mindestens eine Anforderung verletzt → **Zwei-Container-Zielarchitektur** (Anforderung 4.3), festgehalten als ADR:

> **ADR-001 — Zwei-Container-Architektur.** Kontext: unveränderliches DMS-Image, socket-freie Anbindung, Least Privilege. Optionen: (a) Ein Container, (b) zwei Container, (c) drei+ Container. Entscheidung: zwei Container (DMS_Container + Management_Container), verbunden über ein geteiltes Config-Volume und ein internes Netz. Konsequenzen: unabhängige Updates (Anforderung 29); kein weiterer Container ohne nachgewiesene Notwendigkeit (4.4); Container_Recreate nur über Deployment_Export, solange kein freigegebener Mechanismus existiert. Status: **bestätigt (M2b, Gate 17.0.0, bestanden mit Einschränkung)**, siehe `docs/development/adr-001.md`.

Integrationspfade (Anforderung 4.5):

| Pfad | Richtung | Protokoll | Auth | Rechte | Ausfallverhalten |
|---|---|---|---|---|---|
| Config-Volume | Management → DMS | Dateisystem (Poll) | keine (Dateirechte) | Schreiben auf `config/` | DMS poll-verzögert; Drift-Erkennung |
| Rspamd-Controller | Management → DMS | HTTP (11334) | Passwort | lesend (+Training opt.) | Antispam-Bereich „nicht verfügbar“ |
| Versions-/Dienstprobe | Management → DMS | internes Netz/Datei | keine | lesend | Zustand `Unknown` |
| Deployment_Export | Management → Betreiber | Dateiausgabe | App-RBAC | keine Container-Rechte | `AwaitingExternalApply` |

```mermaid
flowchart TB
  subgraph MC[Management_Container]
    WG[Web_GUI Jinja2+HTMX] --> SL
    API[Management_API /api/v1] --> SL
    SL[Service_Layer] --> SR[Settings_Registry]
    SL --> AE[Apply_Engine]
    SL --> ADP[DMS_Adapter versioniert/simuliert]
    AE --> ADP
    AE --> CM[Config_Manager]
    SL --> PL[(SQLite Persistence_Layer)]
    AE --> PL
    AUTH[Auth_Module] --> PL
    AUD[Audit_Log] --> PL
  end
  subgraph DC[DMS_Container offizielles Image]
    PFX[Postfix] --- DOV[Dovecot] --- RSP[Rspamd+Valkey]
  end
  CM -->|Config-Volume config/| DC
  ADP -->|Rspamd-API 11334| RSP
  AE -->|Deployment_Export| OP[Betreiber]
  OP -->|wendet an| DC
```

### A.6 Schichtenarchitektur der Management_App (Anforderung 8)

Getrennte Module (Anforderung 8.1): `routes` (REST + HTMX-Views), `schemas` (Pydantic), `services` (Service_Layer), `settings_registry`, `apply_engine`, `dms_adapter`, `config_manager`, `persistence`, `audit`, `auth`. Geschäftslogik liegt ausschließlich im Service_Layer und in der Apply_Engine; Views, HTMX-Endpunkte und API rufen dieselbe Service_Layer-Funktion auf (Anforderung 8.2/8.3). Der Service_Layer liest DMS nur über den DMS_Adapter und ändert den DMS_Configuration_State nur über die Apply_Engine (Anforderung 8.4); die Apply_Engine verändert DMS nur über DMS_Adapter und Config_Manager (Anforderung 8.5). Der DMS_Adapter ist über eine Schnittstelle austauschbar (versioniert + simuliert) (Anforderung 8.6).

Modulstruktur (an justUp! angelehnt, Anforderung 1.1):

```
app/
  api/            # Routes: REST (/api/v1) + HTMX-Fragmente, rufen nur Service_Layer
  schemas/        # Pydantic-Request/Response, nur Canonical-Model-Schlüssel
  services/       # Service_Layer (Geschäftslogik)
  apply/          # Apply_Engine (Phasen Load..Finalize)
  settings/       # Settings_Registry + Settings_Schema-Export
  adapters/       # dms_adapter: base, v<ver>, simulated; Capability_Detector
  config/         # Config_Manager: generisches Datei-I/O und Snapshots
  db/sqlite/      # Persistence_Layer (connection, migrations, schema, repos)
  auth/           # Auth_Module (Sessions, API-Keys, RBAC, Re-Auth)
  audit/          # Audit_Log (append-only)
  middleware/     # csrf, security_headers, body_limit, rate_limit (justUp!-Vorbild)
  templates/      # Jinja2
  static/         # lokale Bibliotheken, Designsystem und lizenzgeprüfte Schriften
```

### A.7 Contract-First-Konzept und Vertragsablage (Anforderung 10, 39)

Zwei getrennte, versionierte, maschinenlesbare Verträge unter `.agents/` (Anforderung 10.1); bestehende Inhalte im Verzeichnis (z. B. `.agents/webui/`) bleiben unverändert (Anforderung 10.2):

```
.agents/
  contracts/
    public-api/openapi-v1.json        # Public_API_Contract (Anforderung 10.3)
    dms-adapter/<operation>.json      # je Freigegebene_Operation (Anforderung 10.4)
    settings/settings-schema.json     # Settings_Schema (Anforderung 10.5)
    domain-model/canonical-model.json # Datenmodell-Vertrag
    integration/gate-result-<version>.json  # Gate-Ergebnis; capability-matrix.json daneben
```

- **Public_API_Contract**: Endpunkte, Schemas, Fehlercodes, Auth, Berechtigungen, Versionierungsregeln, OpenAPI; verwendet **ausschließlich** logische Schlüssel/Typen des Canonical_Domain_Model, keine DMS-Parameternamen/-Pfade/-Kommandos (Anforderung 39.3).
- **DMS_Adapter_Contract**: je Freigegebene_Operation Name, Parameterschema, Capability-Anforderungen, Semantik, Ergebnistyp, Fehlerverhalten mit Fehlercodes, Rolle, Sicherheitsanforderungen, Zeitbegrenzung, Apply_Klasse, Mindest-DMS-Version — ohne Festlegung auf DMS-Parameternamen/-Dateiformate (Anforderung 39.4/39.5).
- Versionsspezifische Übersetzung (logischer Schlüssel ↔ DMS-Darstellung) liegt **nur** in der versionsspezifischen Adapter-Implementierung (Anforderung 39.5/39.7/39.8).

CI-Konsistenz (Anforderung 10.6–10.9): Die CI prüft OpenAPI, Settings und Adapter gegen die abgelegten Verträge und benennt Abweichungen. Aktuell schließt `.gitignore` das gesamte Verzeichnis `.agents/` aus. Task 3.1 muss ausschließlich `.agents/contracts/` samt benötigten Elternpfaden freigeben; das Referenzbundle bleibt ignoriert. Die Prüfung enumeriert erwartete Artefakte, weist fehlende oder leere Eingaben ab und prüft sowohl `git check-ignore` als auch die Git-Erfassung, damit ein Lauf über null Dateien nicht erfolgreich erscheint.

### A.8 DMS-Adapter und Capability-Modell (Anforderung 11, 13, 39)

Der DMS_Adapter führt ausschließlich Freigegebene_Operationen aus, übergibt Prozesse (wo überhaupt) mit fester Argumentliste ohne Shell-Interpretation (Anforderung 11.2) und validiert jeden Parameter gegen das Contract-Schema vor Ausführung (11.3). Jede Operation liefert ein Ergebnis mit Status (erfolgreich/fehlgeschlagen/nicht unterstützt/Zeitüberschreitung), Dauer und bereinigter Fehlermeldung (11.5), hält die Contract-Zeitbegrenzung ein (11.6) und trennt fachliche von technischen Fehlern (11.10). Konfigurationsoperationen laufen nur im Auftrag der Apply_Engine innerhalb eines bestätigten Apply (11.9).

Der Capability_Detector ermittelt beim Start DMS-Version und Capabilities (Anforderung 13.1), gleicht gegen die Capability_Matrix ab (13.2) und leitet Verfügbarkeit aus Statusabfrage/beobachtetem Verhalten ab; ein allein aus Konfigurationswerten abgeleiteter Zustand ist `Unknown` (13.9). Unbekannte Versionen gelten unabhängig von Versionsnummer-Ähnlichkeit als „nicht unterstützt“ und deaktivieren nicht nachgewiesene Schreiboperationen (13.4); nicht ermittelbare Version → Status „DMS-Version unbekannt“, Schreiboperationen deaktiviert (13.5).

### A.9 DMS-Funktions- und Kompatibilitätsmatrix (Anforderung 13.3, 40)

Verifizierte Variablennamen/Defaults werden je Version in der Capability_Matrix festgehalten. Aus der Upstream-Dokumentation **belegt**: `ENABLE_RSPAMD`, `ENABLE_RSPAMD_VALKEY` (Valkey ist das aktuelle interne Backend; `ENABLE_RSPAMD_REDIS` wurde historisch zu `ENABLE_RSPAMD_VALKEY`), `RSPAMD_GREYLISTING`, `RSPAMD_LEARN` (globale Lerndatenbank), `ENABLE_OPENDKIM`, `ENABLE_OPENDMARC`, `ENABLE_POLICYD_SPF` (bei Rspamd auf 0), `ENABLE_AMAVIS`, `ENABLE_CLAMAV`, `ENABLE_POP3`, `ENABLE_IMAP`, `ENABLE_FAIL2BAN` (benötigt `NET_ADMIN`), `SMTP_ONLY`. Der Nutzer-Ausgangsvorschlag für DMS 17 (`ENABLE_RSPAMD=1`, `ENABLE_RSPAMD_VALKEY=1`, Legacy-Antispam aus, `RSPAMD_GREYLISTING=1`, `RSPAMD_LEARN=0`) wird je Version gegen Doku und Code verifiziert; Defaults werden nicht versionsübergreifend vorausgesetzt (Anforderung 40.9). Spalten der Matrix (Anforderung 13.3): Funktion, Backend_Schnittstelle, Apply_Klasse, verifizierte Variablennamen/Defaults, getestete DMS-Versionen, Einschränkungen.

Funktionsprofil (Anforderung 40): Dienste werden nur über dokumentierte Konfigurationsmechanismen aktiviert/deaktiviert (40.1), ausdrücklich gesetzt statt auf Defaults vertraut (40.3), über logische Schlüssel der Settings_Registry geführt (40.2). `spam.learning.auto.enabled` (DMS 17: `RSPAMD_LEARN=0`) ist initial deaktiviert, weil DMS global lernt (40.7, Anforderung 19.7); Aktivierung erst nach dokumentiertem Test mit ~50 Postfächern (19.9).

### A.10 Zuordnung API-Bereiche ↔ Backend-Schnittstellen (Anforderung 15)

| API-Bereich | Backend | Lese/Schreib | Apply_Klasse | Gate-Abhängig |
|---|---|---|---|---|
| Domains | Ableitung aus Konten/Aliasen; eigenständige leere Domain ohne nachgewiesenen nativen Speicherweg nicht unterstützt | r/w nach Capability | Runtime (Datei) | ja; separater Domain-Lebenszyklus-Test |
| Postfächer | `postfix-accounts.cf` | r/w | Runtime (Datei) | ja |
| Aliase/Weiterleitungen | `postfix-virtual.cf`, `postfix-regexp.cf` | r/w | Runtime (Datei) | ja |
| Quotas (Soll) | `dovecot-quotas.cf` | r/w | Runtime (Datei) | ja |
| Quota-Verbrauch (Ist) | IMAP `GETQUOTAROOT` über Dovecot-Master-Account (`dovecot-masters.cf`, Anmeldung `<Postfach>*<Master>`, Port 993) | r | Operational_Action | ja, Freigabe 2026-11-28 (Anforderung 12.12, 52.27); Nachweis: Integrationstest `test_quota_usage_imap.py`; Bestandsinstallation ohne Master → „master account not provisioned“ |
| DKIM | Schlüsseldatei + DNS-Ausgabe | r/w | Runtime/Operational | ja |
| DNS-/TLS-Diagnose | DNS-Abfrage, TLS-Probe | r | Operational_Action | teils (netzseitig) |
| Rspamd-Status/Listen/Scores | Controller-API + `rspamd/`-Overrides | r/w | Runtime/Service_Reload | ja (nicht zentral) |
| Spam/Ham-Training | `doveadm`/Controller | w | Operational_Action | Einschränkung |
| Mail Queue | `postqueue`/`postsuper` | r/w | Operational_Action | **nicht realisierbar ohne Kanal → nicht unterstützt**; read path since 2026-11-29: `showq` socket, capability `mail_queue_read` (decision 22.3a), `mail_queue_write` stays unsupported |
| Logs | Docker-Logs/Datei | r | — | teils Einschränkung |
| Monitoring-Zeitreihen (Mailverkehr, Spamquote) | Rspamd-Controller-Zähler (Operation 7) bzw. Log-Auswertung | r | — | ja (nicht zentral); bis Nachweis „nicht verfügbar“ (Anforderung 51.8) |
| Dashboard_Layout | intern (SQLite) | r/w | — | nein |
| Dienste/Funktionsprofil | Env + Deployment | r/w | Container_Recreate | ja |
| Change_Sets/Apply, Drift/Reconciliation | intern (SQLite + Adapter) | r/w | — | nein |
| Benutzer/Rollen/API-Keys, Backup, Systemstatus, Kompatibilität | intern | r/w | — | nein |

Funktionen ohne zulässige Backend_Schnittstelle (Queue, Quota-Ist, Training ohne Kanal) werden als „nicht umsetzbar im Zielbild“ bzw. Einschränkung gekennzeichnet (Anforderung 15.3) und in GUI/API als simuliert oder nicht unterstützt markiert (Anforderung 47.7/47.8), bis ein Integrationsweg nachgewiesen ist (Nutzervorgabe 3).

---

## Components and Interfaces

### C.1 Service_Layer

Zentrale Geschäftslogik; einzige Quelle für Verwaltungsaktionen, die von API und GUI gleichermaßen aufgerufen wird (Anforderung 8.2/8.3). Schreibende DMS-Änderungen erzeugt er ausschließlich als vorgemerkte Änderung in einem Change_Set (Anforderung 42.1); Operational_Actions führt er nach gesonderter Berechtigungsprüfung und Bestätigung direkt ohne Change_Set aus (42.10). Änderungen am Management_Application_State (Benutzer, Rollen, API-Keys, Präferenzen, Sicherheitseinstellungen) laufen direkt als SQLite-Transaktion mit Audit (42.12).

### C.2 Settings_Registry (Anforderung 39.12, 45.1)

Typisiertes Verzeichnis aller verwalteten Einstellungen. Jeder Eintrag: logischer Schlüssel, Datentyp, Beschreibung, Validierungsregeln, zulässige Werte, Abhängigkeiten, benötigte Berechtigungen, Sensitivität, zugehörige Capabilities, Apply_Klasse, Rücklesbarkeit. Nicht geführte Einstellungen werden beim Vormerken abgewiesen (39.13). Export als `settings-schema.json` (10.5). Beispiel-Eintrag:

```json
{
  "key": "spam.greylisting.enabled",
  "type": "boolean",
  "apply_class": "container_recreate",
  "capabilities": ["rspamd"],
  "readable_actual": true,
  "min_dms_version": "17",
  "required_permission": "config.stage"
}
```

### C.3 DMS_Adapter-Schnittstelle

```python
class DmsAdapter(Protocol):
    def detect_version(self) -> VersionResult: ...
    def detect_capabilities(self) -> list[Capability]: ...
    def read_state(self, keys: list[str]) -> dict[str, StateValue]: ...   # DMS→logisch, nicht rücklesbar => Unknown
    def to_dms(self, key: str, value: object) -> DmsRepr: ...            # logisch→DMS, versionsspezifisch
    def run_operation(self, op: OperationCall) -> OperationResult: ...    # feste Argumentliste, Timeout, Status
```

Implementierungen: `SimulatedDmsAdapter` (Prototyp/Tests, Anforderung 8.6/33), `DmsAdapterV<version>` je unterstützter Version/Familie (39.14). Jede Version deklariert Capabilities, übersetzt hin und zurück, meldet Unsupported ausdrücklich, bestimmt die Apply_Klasse und trennt fachliche von technischen Fehlern (39.14).

### C.4 Config_Manager / Config_Parser / Config_Printer (Anforderung 14)

Versionsspezifische Parser und Printer gehören zum DMS_Adapter; der Config_Manager übernimmt Datei-I/O, Rechteprüfung, Konfliktprüfung, Snapshot und atomare Ersetzung nach Anforderung 14. Er erhält validierte Dateimutationen vom Adapter und enthält keine eigene DMS-Formatsammlung. Unterstützte gemeinsame Codec-Implementierungen dürfen von mehreren Adapter-Versionen verwendet werden, deren Tests das Format bestätigen.

Der Round-Trip und die Erhaltung fremder Einträge folgen Anforderung 14.4 und 14.10–14.12. Ein Hashvergleich und anschließendes Ersetzen sind gegenüber externen Schreibern nicht atomar. Das Gate muss deshalb ein mit DMS verträgliches Koordinationsverfahren oder ein exklusives Schreibfenster festlegen; ohne diesen Nachweis werden Änderungen nicht freigegeben. Snapshot-Inhalte mit Schlüsselmaterial werden nach Anforderung 27.2 verschlüsselt.

### C.5 Management_API (Anforderung 9)

Alle Endpunkte unter `/api/v1` (9.1); OpenAPI als Teil des Public_API_Contract (9.2); Pydantic-Validierung, Schemaverletzung → HTTP 422 mit maschinenlesbarem Fehler (9.3/9.4); einheitliches Fehlerformat mit Fehlercode, Meldung, Korrelations-ID (9.5); Auth per Session (GUI) und API-Key (Automatisierung) (9.6); inkompatible Änderungen unter neuer Version, Vorgänger bis Abkündigung (9.7). Endpunkte je API-Bereich mit mindestens einer umsetzbaren Funktion (15.4), inkl. Kompatibilitäts-Endpunkt (Version/Status/Capabilities, 13.7) und Health-Endpunkt ohne Auth (22.2). Die interaktive API-Dokumentation verwendet lokal ausgelieferte Assets und einen mit der durchsetzenden CSP verträglichen Initialisierungspfad; die Standard-CDN- und Inline-Skript-Vorlagen werden nicht unverändert verwendet.

### C.6 Auth_Module (Anforderung 23, 24)

RBAC mit Administrator/Operator/Lesezugriff (23.1); getrennte Berechtigungen „Konfiguration vormerken“, „Change_Set anwenden“, „Reconciliation entscheiden“, „Operational_Action ausführen“ (23.7); Operator-Standard: vormerken + Operational_Action; nur Administrator zusätzlich anwenden + Reconciliation (23.8). API-Key einmalig im Klartext, nur Hash gespeichert (23.3). Sicherheitskritische Änderungen erfordern Re-Authentifizierung (23.10/23.11). Passwörter mit PBKDF2-HMAC-SHA256 (justUp!-Vorbild, `app/models/users.py`, 300 000 Iterationen) oder scrypt (24.1); Session-Cookies `HttpOnly`/`Secure`/`SameSite` (24.2); neue Session-ID bei Login, serverseitige Invalidierung bei Logout (24.3/24.4); Login-Sperre nach 5 Fehlversuchen/15 min (24.5, justUp! `login_attempts`); zeitkonstanter Vergleich (24.6).

### C.7 Middleware (Anforderung 25, justUp!-Übernahme)

Übernommen/angepasst aus justUp! (`app/middleware/`): `csrf.py` (Double-Submit-Cookie + Origin-Prüfung → 25.1/25.2), `security_headers.py` (CSP, X-Content-Type-Options, Referrer-Policy, Frame-Ancestors → 25.3/25.7), `body_limit.py` (413 → 25.6). Neu: Rate-Limiting je Client/Endpunktgruppe (429 → 25.5). **Anpassung gegenüber justUp!:** CSP wird auf eine durchsetzende Policy **ohne** `unsafe-inline`/`unsafe-eval` für Skripte verschärft (Anforderung 25.3); justUp! erzwingt derzeit nur `frame-ancestors` und erlaubt Inline-Skripte im Report-Only-Modus. Das erfordert, dass die Web_GUI ohne Inline-Skripte auskommt (externe JS-Dateien, HTMX-Attribute).

**Entscheidungsvorschlag `style-src` (Anforderung 25.8).** `script-src 'self'` bleibt in jeder Option ohne `unsafe-inline`/`unsafe-eval` (25.3). Befund aus dem justUp!-Stand: Chart.js v4.4.1 und GridStack.js v14.0.0 setzen Styles ausschließlich über CSSOM (`element.style.x = …`, `style.setProperty`); in beiden Bundles kommt weder `setAttribute("style", …)` noch ein dynamisch erzeugtes `<style>`-Element vor (per Dateisuche **belegt**). CSSOM-Zuweisungen fallen nach CSP Level 3 nicht unter die Inline-Style-Sperre — **plausibel/unverifiziert** für die Zielbrowser, im Prototyp über `Content-Security-Policy-Report-Only` zu bestätigen. justUp! selbst erlaubt `style-src 'unsafe-inline'` derzeit nur im Report-Only-Modus und ist dafür kein Vorbild.

| Option | Policy | Restrisiko |
|---|---|---|
| A (empfohlen) | `style-src 'self'` ohne `unsafe-inline`; keine `style="…"`-Attribute und keine `<style>`-Blöcke in Templates; dynamische Werte (z. B. Quota-Balken) über Utility-Klassen oder CSSOM aus externen JS-Modulen | gering; Voraussetzung ist der Report-Only-Nachweis im Prototyp, dass Chart.js/GridStack keine Verletzungen auslösen |
| B | `style-src 'self' 'nonce-…'` für einzelne serverseitig erzeugte `<style>`-Blöcke | gering; zusätzlicher Nonce-Pfad in jedem Template, nur falls Option A an einer Stelle nicht reicht |
| C (Rückfall) | `style-src 'self' 'unsafe-inline'` | CSS-Injection (z. B. Daten-Exfiltration über Attribut-Selektoren, UI-Redressing) bleibt möglich; begrenzt durch Autoescaping (25.4) und strikte `script-src`; nur mit dokumentierter Begründung |

Vorschlag: Option A durchsetzend, zunächst eine Prototyp-Phase mit paralleler Report-Only-Policy; Option C nur, wenn der Nachweis scheitert und B nicht trägt, mit Eintrag im Sicherheitskonzept.

### C.8 Audit_Log (Anforderung 26)

Append-only in SQLite; protokolliert schreibende Aktionen, Vormerken, Verwerfen, Apply, Reconciliation, Operational_Action mit Zeit (UTC), Akteur, Quell-IP, Aktion, Zielobjekt, Change_Set-ID, Ergebnis (26.1); Apply-Bestätiger getrennt vom Ersteller (26.2); keine Geheimnisse (26.3); keine Änder-/Lösch-Endpunkte (26.5); scheitert der Audit-Schreibvorgang, bricht die Aktion ab (26.6).

### C.9 Web_GUI (Anforderung 6, 31, 32, 49)

Die gesamte Oberfläche verwendet die Stalwart Web UI als visuelle und UX-Referenz. Das DMS-Featureset, seine Navigation und Workflows bestimmen die DMS-Anforderungen; Seitenstruktur, Anordnung und Interaktionen dürfen dafür angepasst und durch neue konsistente Komponenten ergänzt werden. Eine Pixelkopie oder Übernahme von Stalwart-Funktionen ist kein Abnahmeziel. justUp! liefert technische und architektonische Muster; die Implementierung bleibt FastAPI, Jinja2, HTMX, Bootstrap 5 und Vanilla JS. Code und Assets des Referenzbundles bleiben bis zur gesonderten Lizenzprüfung ausgeschlossen. Referenzzuständigkeiten und Umsetzung:

| Bereich | Referenz / Umsetzung |
|---|---|
| Sidebar, Topbar, Navigation, Seitenlayout und mobile Navigation | Visuelle Orientierung an Stalwart; DMS-gerechte Informationsarchitektur und gemeinsame Jinja2-Komponenten |
| Farben, Typografie, Abstände, Light-/Dark-Mode | Stalwart Web UI; gemeinsame Tokens unter `static/css/tokens.css`, persistierte Theme-Auswahl |
| Tabellen, Formulare, Dialoge, Karten und Statusanzeigen | Stalwart Web UI; Jinja2-Komponenten mit Bootstrap 5 und eigenem CSS |
| Pending Changes, Configuration Diff, Review, Apply Status, Drift und Reconciliation | DMS-Manager-Workflows aus Anforderungen 42–44/49, in dasselbe Designsystem integriert |
| Diagramme | Chart.js mit Designsystem-Tokens für Farben, Schriften, Beschriftungen und Tooltips |
| Anordnung des Dashboards | Optional GridStack.js, zugängliches Standard_Layout ohne GridStack |
| Kontrast, Tastatur, Fokus und Breakpoints | Anforderungen 31.4–31.7; Prüfung für alle Ansichten in Light-/Dark-Mode |

Ansichten und Inhalte folgen Anforderung 32; Live-Daten folgen 22.3–22.5. Teilaktualisierungen erfolgen per HTMX, globaler Browserzustand bleibt auf Theme und UI-Präferenzen begrenzt. Der Produktname ist „DMS Manager“. Die Referenzprüfung bewertet visuelle Konsistenz und DMS-Aufgabenerfüllung, keine Übernahme der Stalwart-Navigation oder zusätzlichen Produktfunktionen.

### C.10 Dashboard-Komponenten (Anforderung 32.1/32.14, 50)

Jede Dashboard_Kachel ist eine Jinja2-Komponente (`templates/components/tile.html`) mit fester Kachel-ID, Kacheltyp, Titel, Inhalt und Statusbadge. Standard_Layout (12-Spalten-Raster, Bootstrap `row`/`col`):

| Kachel-ID | Titel | Typ | Datenquelle (Service_Layer) | Aktualisierung | Gate-Abhängigkeit |
|---|---|---|---|---|---|
| `mailboxes` | Postfächer | Kennzahl | Anzahl Postfächer/Domains aus Actual_State (`postfix-accounts.cf`) | HTMX-Fragment | ja (zentrale Op. 3/9) |
| `queue` | Mail Queue | Kennzahl | Queue-Umfang (`postqueue`) | HTMX-Fragment | ja; ohne Kanal „nicht verfügbar“ (A.2) |
| `spam-rate` | Spamquote | Kennzahl | Zeitreihe Spam/gesamt der letzten 24 h (C.12) | HTMX-Fragment | ja; Op. 7 bzw. Logzugriff (51.8) |
| `dms-status` | DMS Status | Kennzahl | Operational_State je Dienst, Gesamtzustand Healthy/degraded/Unknown | HTMX-Fragment | ja (Op. 2); ohne Nachweis Unknown |
| `traffic-24h` | Mailverkehr – letzte 24 Stunden | Diagramm | Zeitreihe ein-/ausgehend (C.12) | JSON + `chart.update()` | ja; Op. 7 bzw. Logzugriff (51.8) |
| `pending-changes` | Pending Changes | Kennzahl | Anzahl vorgemerkter Änderungen; Text „warten auf Prüfung und Apply“; Link Configuration Review | HTMX-Fragment | nein |
| `drift` | Configuration Drift | Kennzahl | letztes Abgleich-Ergebnis (keine/erkannt); Link Configuration Drift | HTMX-Fragment | Abgleich ja, Anzeige nein |

**Kennzahl_Kacheln (50.2/50.3):** Endpunkt `GET /ui/dashboard/tiles/{tile_id}` liefert nur das Kachel-Fragment; ausgelöst per `hx-trigger="every 15s"` bzw. `sse:tile-{tile_id}` über die bestehende SSE-Quelle. Pausieren bei unsichtbarem Tab und Reconnect-Backoff bis 60 s liegen zentral in einem externen Modul (`static/js/live.js`) für Fragmente und Diagramme gemeinsam (22.3–22.5, 50.5); Intervall nie unter 5 s.

**Diagramm_Kacheln (50.4):** Das Canvas wird einmal serverseitig gerendert und nie per HTMX ersetzt (`hx-preserve` bzw. außerhalb jedes `hx-target`). Ein externes Modul `static/js/dashboard-charts.js` erzeugt die Chart.js-Instanz einmalig aus `data-*`-Attributen (Endpunkt-URL, Kachel-ID), lädt `GET /api/v1/metrics/timeseries?metric=…&range=24h` (C.12), setzt `chart.data` neu und ruft `chart.update()` auf. Lücken werden als `null` übergeben (`spanGaps: false`), nie als 0 (51.6). Keine Inline-Skripte, keine Inline-Styles (C.7).

**Zustände je Kachel (50.11/50.12, 49.6):** „verfügbar“, „nicht verfügbar“ (Text + Badge mit Begründung, kein Wert), „simuliert“ (Simulationsmarkierung im Prototyp und bei simuliertem Adapter), „Unknown“. Die Entscheidung trifft der Service_Layer anhand des Nachweisstatus der Capability, nicht die Vorlage; ohne nachgewiesene Backend_Schnittstelle liefert er keinen Wert aus.

**Anordnung (50.6–50.10):** Ohne GridStack.js ist das Standard_Layout das statische Bootstrap-Raster. Mit GridStack initialisiert `static/js/dashboard-layout.js` das Raster aus dem aufgelösten Dashboard_Layout (C.11), speichert nach `change` per `PUT /api/v1/me/dashboard-layout` und bietet „Layout zurücksetzen“. Zugängliche Alternative: ein Formular „Dashboard anpassen“ (Jinja2-Modal, ohne GridStack nutzbar) mit Sichtbarkeits-Checkbox, Größenauswahl und Schaltflächen „nach oben/unten“ je Kachel; voll tastaturbedienbar mit sichtbarem Fokus (31.6/31.7). Alle Dateien liefert die Management_App selbst aus (50.13).

### C.11 Dashboard_Layout-Persistenz (Anforderung 50.7–50.9, 41.13, 42.12)

```sql
CREATE TABLE dashboard_layouts (
  user_id     INTEGER PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
  version     INTEGER NOT NULL,          -- Layout-Schemaversion
  layout_json TEXT    NOT NULL,          -- [{"id":"queue","x":0,"y":0,"w":3,"h":1,"hidden":false}, ...]
  updated_at  TEXT    NOT NULL
);
```

- **Validierung (`resolve_layout`)**: reine Funktion. Gültig nur bei bekannter `version`, ausschließlich bekannten Kachel-IDs aus der Tile-Registry, jede ID höchstens einmal, ganzzahligen `x,y ≥ 0`, `1 ≤ w ≤ 12`, `x + w ≤ 12`, `1 ≤ h ≤ h_max`, keinen Überlappungen. Beim Speichern wird ein ungültiges Layout mit 422 abgewiesen.
- **Rückfall (50.9)**: Beim Laden ergibt ein ungültiges, nicht parsebares oder versionsfremdes Layout ohne Fehlermeldung an den App_Benutzer das Standard_Layout; der Fehler wird nur serverseitig geloggt. Neue, im Layout fehlende Kacheln werden nicht stillschweigend eingefügt, sondern das Standard_Layout gilt.
- **Zurücksetzen (50.8)**: `DELETE /api/v1/me/dashboard-layout` entfernt den Eintrag; danach gilt das Standard_Layout.
- **Transaktion und Audit**: Speichern und Zurücksetzen sind Management_Application_State, laufen direkt als SQLite-Transaktion ohne Change_Set und werden auditiert (42.12, 26.1); keine Re-Authentifizierung, da nicht sicherheitskritisch (23.10).

### C.12 Zeitreihen-Sampler (Anforderung 51)

Der `MetricsSampler` läuft als Hintergrundtask in der Management_App (keine weiteren Container/Dienste). Er ist je Kennzahl nur aktiv, wenn die zugehörige Capability nach Anforderung 47 nachgewiesen ist (51.1); sonst schreibt er nichts und die Kacheln zeigen „nicht verfügbar“ (51.8). Im Prototyp speist der `SimulatedDmsAdapter` Demowerte mit Simulationsmarkierung ein.

| Kennzahl | Backend_Schnittstelle | Zählerart | Intervall (Default, konfigurierbar) | Aufbewahrung (Default) | Nachweisstatus |
|---|---|---|---|---|---|
| `mail.inbound` / `mail.outbound` | Log-Auswertung (Postfix) oder Rspamd-Zähler | kumulativ | 5 min | 7 Tage | plausibel/unverifiziert (Logzugriff, Op. 7) |
| `spam.scanned` / `spam.rejected_or_junk` | Rspamd-Controller `/stat` | kumulativ seit Dienststart | 5 min | 7 Tage | plausibel/unverifiziert (Op. 7) |
| `queue.size` | `postqueue` | momentan | 5 min | 7 Tage | nicht realisierbar ohne Kanal (A.2) |

```sql
CREATE TABLE metric_samples (
  metric        TEXT    NOT NULL,
  bucket_ts     TEXT    NOT NULL,        -- UTC, auf Intervall-Beginn gerundet
  raw_counter   INTEGER,                 -- letzter Rohzählerstand (nur kumulativ), NULL bei Lücke
  value         INTEGER,                 -- Delta bzw. Momentanwert, NULL bei Lücke, nie < 0
  gap           INTEGER NOT NULL DEFAULT 0, -- 1 = Messlücke
  gap_reason    TEXT,                    -- 'counter_reset' | 'query_failed' | 'missed'
  source        TEXT    NOT NULL,        -- 'rspamd' | 'log' | 'simulated'
  PRIMARY KEY (metric, bucket_ts)
);
```

**Delta-Berechnung (51.3/51.4, reine Funktion `compute_deltas`)**: Für jedes Paar aufeinanderfolgender Proben gilt: beide gültig und `c[i] ≥ c[i-1]` → `value = c[i] - c[i-1]`; `c[i] < c[i-1]` → Zählerrücksetzung: `value = NULL`, `gap = 1`, `gap_reason = counter_reset`, `c[i]` wird neue Basis; fehlgeschlagene oder ausgebliebene Probe → `gap = 1` (`query_failed`/`missed`), die nächste gültige Probe hat keine Basis und ergibt ebenfalls eine Lücke. Ein negatives Delta entsteht nie. Ein erkannter Neustart bzw. Recreate des DMS_Container (13.8) markiert das Intervall vorsorglich als Lücke.

**Aggregation 24 h**: `GET /api/v1/metrics/timeseries?metric=…&range=24h` liefert Stunden-Buckets mit `ts`, `value`, `gap`, `partial` und Datenabdeckung. Nur vollständig gültige Buckets erhalten eine Summe als Diagrammwert. Sobald ein erwartetes Intervall fehlt, gilt `value = null`, `gap = true`; eine vorhandene Teilsumme darf ausschließlich als separat bezeichnete Zusatzinformation erscheinen. Die Spamquote verwendet Zähler und Nenner aus identischen gültigen Intervallen und weist deren Abdeckung aus; ohne gültige Intervalle oder bei Nenner 0 ist sie nicht verfügbar. Chart.js übernimmt Lücken unverändert und nutzt die gemeinsamen Stalwart-orientierten Theme-Tokens.

**Aufbewahrung (51.2)**: ein periodischer Bereinigungslauf löscht Proben älter als die konfigurierte Aufbewahrungsdauer in einer Transaktion.

**Datenminimierung (51.7)**: Das Schema kennt nur Kennzahlname, Zeitstempel, Zählwerte und Quelle; die Log-Auswertung zählt im Speicher und verwirft Adressen, Betreffzeilen und Inhalte vor dem Schreiben.

---

## Data Models

### D.1 Zwei Datenebenen (Anforderung 41)

- **Management_Application_State (A, SQLite, führend):** App_Benutzer, Rollen, Sessions, API-Key-Hashes, Präferenzen, Audit_Log, Change_Sets, Apply-Jobs, Execution_Journals, Konfigurations_Snapshots, bekannte DMS-Versionen/Capabilities, Abgleich-Ergebnisse, Desired_State_Snapshots (41.1), Dashboard_Layouts und Zeitreihen (41.13). Zeitreihen sind reine Beobachtungsdaten: Sie fließen weder in Desired_State noch in Actual_State, Drift-Erkennung oder Apply ein (41.13).
- **DMS_Configuration_State (B, native DMS-Mechanismen):** Env/Deployment, dokumentierte Config-Dateien, Volumes, CLI/Schnittstellen (41.4). Der DMS_Container ist ohne Zugriff auf die SQLite-DB voll betriebsfähig (41.5).

SQLite im WAL-Modus mit `busy_timeout`, Schreibserialisierung, versionierten Migrationen, Backup vor ausstehender Migration (41.2/41.3; justUp! `connection.py`, `migrations.py`).

### D.2 Zustandsmodell (Anforderung 41.7–41.12, 45)

```mermaid
stateDiagram-v2
  [*] --> Nicht_initialisiert
  Nicht_initialisiert --> Desired: validierter Actual_State, Admin bestätigt Initialübernahme
  Desired --> Candidate: Change_Set vormerken
  Candidate --> Apply: bestätigter Apply
  Apply --> Desired: erfolgreich verifiziert => neuer unveränderlicher Snapshot
  Desired --> Drift: Actual != jüngster Snapshot
  Drift --> Reconciliation: Admin entscheidet
  Reconciliation --> Candidate: Restore_Desired_State
  Reconciliation --> Desired: Adopt_Actual_State (nach Bestätigung)
  Reconciliation --> Drift: Keep_Drift (bekannte Abweichung)
```

- **Desired_State**: unveränderliche Snapshots nach 41.10 mit Herkunft `bootstrap`, `apply` oder `adopt`; genau einer je erfolgreichem Apply, zusätzliche ausdrücklich bestätigte Revisionen für Initialübernahme und Adopt. Schlüsselmaterial wird durch Referenzen oder Fingerprints repräsentiert.
- **Actual_State**: aus Deployment_Konfiguration und nativer DMS-Konfiguration ermittelt, mit Ermittlungszeitpunkt ausgewiesen; keine SQLite-Kopie als produktive Wahrheit (41.8/41.11).
- **Candidate_State**: Ausgangsrevision + vorgemerkte Änderungen eines Change_Set.
- **Running_Configuration / Operational_State**: tatsächlich wirksame Konfiguration bzw. gemessene Dienstgesundheit; eine Umgebungsvariable gilt erst nach bestätigtem Recreate als aktiv (45.4).
- Abweichung jüngster Snapshot ↔ Actual_State = **Configuration_Drift** (41.12, 44).

Ohne Snapshot gilt „nicht initialisiert“ und DMS-Schreiben bleibt gesperrt. Ein Administrator bestätigt nach Anzeige des validierten Actual_State eine Initialübernahme; dabei entsteht ein `bootstrap`-Snapshot ohne DMS-Schreibzugriff. Adopt verwendet dieselbe erneute Zustandsprüfung und Freigabe, erzeugt einen `adopt`-Snapshot und schreibt ebenfalls nicht nach DMS. Unbekannte Werte bleiben markiert; betroffene Änderungen bleiben gesperrt. Beide Vorgänge werden auditiert.

### D.3 Change_Set-Lebenszyklus (Anforderung 42, 43)

```mermaid
stateDiagram-v2
  [*] --> vorgemerkt
  vorgemerkt --> in_Pruefung: Preflight_Validation
  in_Pruefung --> vorgemerkt: Fehler/zurueck
  in_Pruefung --> in_Anwendung: bestaetigter Apply
  in_Anwendung --> erfolgreich: alle verifiziert => Desired_State_Snapshot
  in_Anwendung --> teilweise: Teilfehler
  in_Anwendung --> fehlgeschlagen
  in_Anwendung --> konfliktbehaftet: Ausgangsrevision geaendert
  in_Anwendung --> AwaitingExternalApply: nur Container_Recreate, kein Deployment-Mechanismus
  AwaitingExternalApply --> erfolgreich: externe Anwendung + Verifikation
  AwaitingExternalApply --> teilweise: Verifikation mit Abweichung
  AwaitingExternalApply --> fehlgeschlagen
  AwaitingExternalApply --> konfliktbehaftet: Ausgangsrevision geaendert
  AwaitingExternalApply --> verworfen: Benutzer mit Anwenden-Recht
  vorgemerkt --> verworfen
```

Change_Set-Felder (42.3): ID, Ersteller, Erstellungszeit, Ausgangsrevision, vorgemerkte Änderungen, fachliche Abhängigkeiten, Validierungsstatus, Freigabe-/Ausführungsstatus, Ergebnis, Verweis auf Execution_Journal. Zustände (42.8): aktuell aktiv, zuletzt freigegeben, vorgemerkt, in Prüfung, in Anwendung, AwaitingExternalApply, erfolgreich, teilweise, fehlgeschlagen, konfliktbehaftet, verworfen. Neustart-fest (42.4). Verwerfen ändert nur die Staging_Area (42.7). Operational_Actions dürfen keinem Change_Set hinzugefügt werden (42.11).

**Gemischte Apply_Klassen (Anforderung 43.16):** Enthält ein Change_Set Container_Recreate zusammen mit einer anderen Apply_Klasse, weist die Preflight_Validation es vor Ausführung ab, benennt die beteiligten Klassen und bietet die Aufteilung an (ein Change_Set nur Container_Recreate, eines mit dem Rest). Reine Container_Recreate-Change_Sets ohne freigegebenen Deployment-Mechanismus gehen nach Deployment_Export in `AwaitingExternalApply` (42.13) und legen **keine** neue Desired_State-Revision an (42.16).

### D.4 Apply-Phasen (Anforderung 43.1)

`Load → Refresh → Conflict Detection → Preflight_Validation → Plan → Review → Execute → Verify → Journal → Finalize`. Konflikt bei geänderter Ausgangsrevision hält an (43.2); Preflight prüft Eingaben/Berechtigungen/Capabilities/Abhängigkeiten/Apply_Klassen (43.3), weist Unsupported ab (43.4); Plan ist deterministisch (43.7); höchstens ein Apply je DMS-Instanz (43.8); Snapshot vor Execute (43.10); Verify gegen Actual_State und – soweit beobachtbar – Running_Configuration/Operational_State (43.11); append-only Execution_Journal ohne Geheimnisse (43.12). Erfolg → neuer Desired_State_Snapshot (43.14); Teilfehler → letzten Snapshot unverändert lassen, manuellen Abgleich anbieten (43.14); keine automatische Wiederholung (43.15). Kein Transactional_Apply, kein garantiertes Rollback; Rollback nur als Restore aus Snapshot über regulären Apply (43.17, Glossar).

Der bestätigte Plan trägt Change_Set-Version, Ausgangsrevision, Adapter-/Capability-Stand und einen Planbezeichner. Änderungen daran machen die Bestätigung ungültig; unmittelbar vor Execute erfolgen die erneuten Prüfungen unter der Apply-Sperre (43.21). Eine externe Wartephase hält keine SQLite-Schreibtransaktion offen. Vor jeder Nebenwirkung werden Audit und geplante Operation dauerhaft geschrieben; danach folgen Ergebnis und Verifikation. Die Phase Journal schließt diese laufend erzeugten Einträge ab. Bei Absturz zwischen Ausführung und Ergebnis bleibt die Operation unbestätigt; Recovery ermittelt ihren Istzustand und wiederholt sie nicht automatisch (43.22).

### D.5 Kerntabellen (SQLite, logisch)

| Tabelle | Zweck | Kernspalten |
|---|---|---|
| `app_users` | App_Benutzer | id, name, pwd_hash (PBKDF2), role, active |
| `api_keys` | API-Keys | id, hash, role, expires_at, last_used_at |
| `sessions` | Sessions | id, user_id, created_at, expires_at |
| `settings_values` | aktuelle Management-Einstellungen | key, value |
| `change_sets` | Staging | id, creator, created_at, base_revision, status, validation_status, result, journal_id |
| `change_items` | vorgemerkte Änderungen | id, change_set_id, logical_key, old_value, new_value, apply_class |
| `desired_state_snapshots` | Desired_State (unveränderlich) | revision (PK, fortlaufend), origin (bootstrap/apply/adopt), actor, base_revision, change_set_id (nur apply), created_at, payload |
| `config_snapshots` | Pre-Apply-Sicherung | id, change_set_id, file, content_before |
| `execution_journals` | Apply-Protokoll (append-only) | id, change_set_id, step, ts, operation, result, sanitized_error |
| `audit_log` | Audit (append-only) | id, ts_utc, actor, source_ip, action, target, change_set_id, result |
| `login_attempts` | Brute-Force-Schutz | key (account/ip), ts, success |
| `dms_capabilities` | erkannte Version/Capabilities | detected_at, version, compat_status, capabilities |
| `dashboard_layouts` | Dashboard_Layout je App_Benutzer (C.11) | user_id (PK), version, layout_json, updated_at |
| `metric_samples` | Zeitreihen (C.12) | metric, bucket_ts (PK), raw_counter, value, gap, gap_reason, source |

Desired_State_Snapshots sind unveränderlich: kein UPDATE/DELETE, nur INSERT mit fortlaufender `revision` (41.10). Herkunft und erforderliche Verweise werden durch Constraints geprüft. Change_Sets enthalten bei Passwortänderung nur den Ziel-Hash, im Diff erscheint nur die Tatsache der Änderung. Private Schlüssel erscheinen nur als Referenz/Fingerprint; geheime Inhalte von Konfigurations_Snapshots werden verschlüsselt gespeichert (27.2, 27.3, 43.20).

### D.6 Canonical_Domain_Model (Anforderung 39.3/39.6)

Versionsunabhängiges Modell mit stabilen logischen Schlüsseln (z. B. `spam.greylisting.enabled`, `mailbox.<addr>.quota`, `alias.<addr>.targets`). Web_GUI, API, Service_Layer, Persistence_Layer und Change_Sets sprechen Einstellungen ausschließlich über diese Schlüssel an; der DMS_Adapter übersetzt versionsspezifisch (z. B. DMS 17: `spam.greylisting.enabled=true` → `RSPAMD_GREYLISTING=1`) und zurück; nicht rückübersetzbare Werte → `Unknown` (39.7/39.8).

---

## Correctness Properties

### Property 1: Config-Datei Round-Trip

*Für alle* gültigen typisierten Datenmodelle einer DMS_Konfigurationsdatei ergibt Drucken durch den Config_Printer, anschließendes Einlesen durch den Config_Parser und erneutes Drucken ein äquivalentes Datenmodell und eine byte-identische Datei.

**Validates: Requirements 14.4**

### Property 2: Canonical-Model Übersetzungs-Round-Trip je DMS-Version

*Für alle* als rücklesbar gekennzeichneten Einstellungen der Settings_Registry und alle zulässigen Werte ergibt die Übersetzung des logischen Schlüssels in die DMS-Darstellung durch den versionsspezifischen DMS_Adapter und die anschließende Rückübersetzung den ursprünglichen Wert.

**Validates: Requirements 39.9**

### Property 3: Staging verändert DMS nie

*Für alle* gültigen Change_Sets und beliebige Folgen von Vormerken, Einzel-Bearbeiten und Verwerfen bleibt der DMS_Configuration_State des simulierten DMS_Adapter unverändert.

**Validates: Requirements 42.1, 42.7, 48.7**

### Property 4: Gemischte Apply_Klassen werden abgewiesen

*Für alle* Change_Sets, die Änderungen der Apply_Klasse Container_Recreate mit Änderungen mindestens einer anderen Apply_Klasse mischen, weist die Preflight_Validation das Change_Set ab und lässt den DMS_Configuration_State des simulierten DMS_Adapter unverändert; *für alle* Change_Sets mit nur einer Apply_Klasse bleibt diese Abweisung aus.

**Validates: Requirements 43.16, 48.10**

### Property 5: Desired_State_Snapshots sind unveränderlich

*Für alle* Folgen von Initialübernahme, Apply und Adopt bleibt jeder bestehende Snapshot unverändert. Genau ein Snapshot entsteht je bestätigter Initialübernahme, bestätigtem Adopt oder erfolgreich verifiziertem Apply, jeweils mit korrekter Herkunft und fortlaufender Revision. Ein teilweise angewendeter, fehlgeschlagener oder wartender Apply erzeugt keinen Snapshot.

**Validates: Requirements 41.10, 43.14, 43.14, 48.11**

### Property 6: Unknown bleibt Unknown

*Für alle* Zustandsabfragen ohne erfolgreichen Verhaltens- oder Statusnachweis liefert die Management_App den Zustand als Unknown oder Not_Observable und niemals einen aus einem bloßen Konfigurationswert oder Default abgeleiteten Wert.

**Validates: Requirements 13.9, 40.11, 44.12**

### Property 7: Determinismus des Ausführungsplans

*Für alle* Change_Sets erzeugt die Apply_Engine aus gleichem Change_Set und gleichem Actual_State denselben Ausführungsplan mit identischer Reihenfolge der Operationen.

**Validates: Requirements 43.7**

### Property 8: Export/Import-Round-Trip der Verwaltungsdaten

*Für alle* gültigen Exportdokumente enthält der nach dem Import wieder exportierte Importplan dieselben exportierbaren fachlichen Daten. DMS-Objekte verbleiben im Change_Set; produktiver Actual_State bleibt unverändert. Nicht exportierte Passwörter werden nicht rekonstruiert und sperren Neuanlagen bis zur sicheren Ergänzung. Die Äquivalenz schließt Laufzeit-IDs, Zeitstempel und Geheimnisse aus.

**Validates: Requirements 28.6**

### Property 9: Abweisung ungültiger vorgemerkter Strukturen

*Für alle* Neuanlagen mit kollidierender Adresse und alle Änderungen, die im Candidate_State eine verbotene Weiterleitungsschleife erzeugen, weist der Service_Layer das Vormerken ohne DMS-Änderung mit Begründung ab. Die Identität eines bestehenden Objekts ist bei Änderung oder Löschung kein Duplikat. Vom versionsspezifischen Adapter nachgewiesene Selbsteinträge zur Catch-all-Zustellung werden getrennt von verbotenen Schleifen behandelt. Weitere Validierungs- und Berechtigungsfehler dürfen ebenfalls zur Abweisung führen.

**Validates: Requirements 17.3, 18.5**

### Property 10: Parameter-Validierung des DMS_Adapter

*Für alle* schemawidrigen Parameter weist der DMS_Adapter die Operation ohne Ausführung mit Nennung des betroffenen Parameters ab. Sind Schema, Berechtigung, Capability und nötige Apply-Freigabe gültig, darf die Schema-Prüfung die Operation nicht abweisen; Schema-Konformität allein erteilt keine Ausführungsfreigabe.

**Validates: Requirements 11.3, 11.4**

### Property 11: Delta-Berechnung ohne negative Werte, Rücksetzung als Messlücke

*Für alle* Zählerfolgen liefert `compute_deltas` nur nicht negative Deltas. Rücksetzung, fehlende Probe und eine gültige Probe ohne gültigen Vorgänger ergeben eine Messlücke; zwei aufeinanderfolgende gültige, nicht fallende Proben ergeben ihre Differenz. Die Aggregation liefert jeden unvollständigen Bucket als `null`; Spamzähler und Nenner verwenden identische gültige Intervalle.

**Validates: Requirements 48.13, 51.3, 51.4, 51.5, 51.6**

### Property 12: Ungültige Dashboard_Layouts fallen auf das Standard_Layout zurück

*Für alle* gespeicherten Dashboard_Layouts liefert `resolve_layout` ohne Ausnahme ein darstellbares Layout: enthält das Layout unbekannte Kachel-IDs, doppelte IDs, ungültige Positionen oder Größen, Überlappungen, eine unbekannte Version oder ist es nicht parsebar, ist das Ergebnis genau das Standard_Layout; *für alle* gültigen Layouts ist das Ergebnis das gespeicherte Layout unverändert.

**Validates: Requirements 48.14, 50.9**

---

## Error Handling

### E.1 Einheitliches API-Fehlerformat (Anforderung 9.4/9.5)

Alle Fehler der Management_API nutzen ein gemeinsames Schema mit `code` (maschinenlesbar), `message` (bereinigt), `correlation_id` und optional `details` (z. B. betroffener Parameter/Pfad). Statuscodes: 422 (Schemaverletzung), 403 (fehlende Berechtigung bzw. fehlendes/ungültiges CSRF-Token, 23.5/25.2), 409 (Konflikt: doppelte Adresse, veraltete Ausgangsrevision), 413 (Body zu groß, 25.6), 429 (Rate-Limit, 25.5).

### E.2 Fachliche vs. technische Fehler (Anforderung 11.10)

Der DMS_Adapter trennt fachliche Fehler („Postfach existiert bereits“) von technischen („Schnittstelle nicht erreichbar“) über getrennte Fehlercodes. Jede Operation liefert Status (erfolgreich/fehlgeschlagen/nicht unterstützt/Zeitüberschreitung), Dauer und bereinigte Meldung (11.5); Zeitüberschreitung gemäß Contract-Zeitbegrenzung (11.6); nicht unterstützte Operation ohne Ausführung mit Status „nicht unterstützt“ (11.7).

### E.3 Apply-Fehler und Teilausführung (Anforderung 43.14/43.15)

Bei Teilfehler ermittelt die Apply_Engine den Actual_State neu, erkennt Teilausführung, kennzeichnet den Apply als teilweise/fehlgeschlagen, lässt den letzten Desired_State_Snapshot unverändert und bietet manuellen Abgleich an. Keine automatische Wiederholung; erneute Ausführung nur nach erneutem Phasendurchlauf ab Refresh und ausdrücklicher Bestätigung. Compensating_Action nur, wenn der Contract sie als sicher kennzeichnet und ein berechtigter Benutzer bestätigt (43.18). Kein Transactional_Apply, kein garantiertes Rollback (43.17).

### E.4 Config- und Konflikt-Fehler (Anforderung 14)

Ungültige Zeilen → Fehler mit Datei/Zeile/Grund (14.2); Validierungsfehler beim Schreiben → Datei unverändert (14.7); Abweichung von der Ausgangsrevision unmittelbar vor dem Schreiben → Konfliktfehler an die Apply_Engine (14.9).

### E.5 Degradierte Zustände und Ausfälle

Nicht ermittelbare Version → „DMS-Version unbekannt“, Schreiboperationen deaktiviert (13.5); Rspamd deaktiviert → Antispam-Bereich „nicht verfügbar“ (19.5); DNS/TLS-Zeitüberschreitung (10 s) → Prüfpunkt „Zeitüberschreitung“ (16.6); Verbindungsabbruch der Live-Datenquelle → Statusanzeige + Reconnect-Backoff bis 60 s (22.5); nicht ermittelbarer Zustand → Unknown/Not_Observable (44.12). Scheitert ein Audit-Schreibvorgang, bricht die zugehörige Aktion ab (26.6). SIGTERM: laufende Anfragen innerhalb der Grace Period abschließen, laufenden Apply als unterbrochen protokollieren, SQLite konsistent schließen (34.7); beim Neustart Apply als unterbrochen kennzeichnen, Apply-Sperre lösen, Actual_State neu ermitteln (43.9).

### E.6 Start-Verweigerung

Die Management_App verweigert den Start, wenn kein Session-Signaturschlüssel gesetzt ist (27.5), und bricht bei fehlgeschlagener Schema-Migration mit Benennung der Migration ab, nachdem zuvor ein Management_Backup erstellt wurde (41.3).

---

## Testing Strategy

Die Teststrategie folgt dem justUp!-Vorbild (Anforderung 35) mit den Ebenen Unit, Property-basiert, Contract, Integration und Browser. Property-basierte Tests decken die universellen Eigenschaften aus dem Abschnitt Correctness Properties ab; Unit- und Beispieltests decken konkrete Fälle, Grenzwerte und Fehlerzustände; Integrationstests decken die reale DMS-Anbindung.

### T.1 Property-Based Testing

- Bibliothek: **Hypothesis** (Python), nicht selbst implementiert.
- Jeder Property-Test läuft mit mindestens 100 Iterationen.
- Tests werden nach dem fachlichen Vertrag organisiert; eine Property-Nummer darf zusätzliche Traceability liefern. Die Zahl der Testfälle richtet sich nach den Invarianten und Fehlerpfaden.
- Der simulierte DMS_Adapter (`SimulatedDmsAdapter`) dient als kostengünstiges, deterministisches Backend für Staging-, Apply- und Übersetzungs-Properties.

Zuordnung Property → Test:

| Property | Testfokus | Generatoren |
|---|---|---|
| 1 Config-Round-Trip | Parser/Printer `postfix-accounts.cf`, `postfix-virtual.cf`, `postfix-regexp.cf`, `dovecot-quotas.cf` | gültige Konten/Aliase/Quotas/Regex inkl. Nicht-ASCII, Kommentare |
| 2 Übersetzungs-Round-Trip | `to_dms`/Rückübersetzung je Adapter-Version | rücklesbare Settings × zulässige Werte |
| 3 Staging unverändert | Vormerken/Verwerfen gegen simulierten State | Folgen von Change-Operationen |
| 4 Gemischte Klassen | Preflight-Abweisung, zwei Richtungen | Apply_Klassen-Mengen |
| 5 Snapshot-Unveränderlichkeit | Apply-Sequenzen Erfolg/Teilfehler | Erfolg/Teilfehler/AwaitingExternalApply |
| 6 Unknown bleibt Unknown | Zustandsabfrage ohne Verhaltensnachweis | fehlende/erfolglose Proben |
| 7 Plan-Determinismus | zweifache Planerzeugung | Change_Set × Actual_State |
| 8 Importplan-Round-Trip | export→staging→Vorschau-Export, ohne DMS-Änderung | DMS-Objekte ohne Geheimnisse, Verwaltungsdaten |
| 9 Struktur-Abweisung | Duplikat/Schleife beim Vormerken | Adress-/Aliasgraphen |
| 10 Parameter-Validierung | Ausführung nur bei Schema-Konformität | gültige/ungültige Parameter |
| 11 Delta/Messlücke | `compute_deltas` + 24-h-Aggregation | monotone Zählerfolgen mit eingestreuten Rücksetzungen und `None`-Proben |
| 12 Layout-Rückfall | `resolve_layout` | beliebiges JSON, mutierte gültige Layouts (fremde IDs, Duplikate, negative/überlaufende Positionen, Überlappung, falsche Typen) |

### T.2 Unit- und Beispieltests

Grenzwerte und Sicherheitsverhalten als Beispiel-/Edge-Case-Tests: Login-Sperre an der Schwelle (4/5/6 Versuche, Fenstergrenze; 24.5), sicherheitskritische Änderung ohne/mit erfolgreicher Re-Auth inkl. Audit (23.10/23.11, 48.12), Schutz des letzten Administrators (23.6), API-Key-Einmalanzeige (23.3), Geheimnis-Maskierung in Logs/Diff (21.5, 27.3). Dashboard: Speichern/Zurücksetzen des Dashboard_Layout als Direkttransaktion mit Audit-Eintrag (50.7/50.8); Kachelzustand „nicht verfügbar“ ohne Wert, solange die Capability nicht nachgewiesen ist (50.12, 51.8); Sampler schreibt nichts ohne nachgewiesene Capability (51.1); Aufbewahrungs-Bereinigung an der Altersgrenze (51.2); Zeitreihen-JSON-Format mit Lückenkennzeichnung (51.9); Schemaprüfung, dass `metric_samples` keine Adress-/Inhaltsfelder enthält (51.7).

### T.3 Contract-Tests (Anforderung 48.1, 39.15, 10.6–10.8)

Public_API_Contract ohne DMS-Parameternamen; Adapter-Zuordnungen und Rückübersetzungen korrekt; Unsupported-Operationen abgewiesen; richtige Version↔Adapter-Zuordnung; OpenAPI-Diff gegen `.agents/contracts/public-api/openapi-v1.json`; Settings_Registry/Adapter gegen abgelegte Schemas. Abweichung → CI-Abbruch mit Benennung der Pfade/Schlüssel/Operationen.

### T.4 State-, Staging-, Apply-, Deployment-, Recovery- und Lifecycle-Tests (Anforderung 48)

- **State (48.2/48.11):** Trennung Desired/Actual/Candidate; externe Änderung erzeugt Drift; Unknown bleibt Unknown; Adopt nur nach Bestätigung; Restore löst regulären Apply aus; Snapshot-Unveränderlichkeit und Teilfehler-Verhalten.
- **Staging (48.3):** Vormerken verändert DMS nicht; Neustart-Festigkeit; Verwerfen verändert DMS nicht; korrekter Diff; veraltete Ausgangsrevision → Konflikt.
- **Apply (48.4):** Preflight, Unsupported-Abweisung, Plan-Determinismus, Parallel-Schutz, Teilausführungs-Erkennung, Verifikation, Execution_Journal.
- **Deployment (48.5):** Runtime_Change nur über unterstützte Mechanismen; Env nicht sofort als aktiv; Container_Recreate korrekt im Plan; ohne Mechanismus Deployment_Export statt Workaround.
- **Recovery (48.6):** Management_Backup, DMS_Backup, Restore aus Konfigurations_Snapshots, Konsistenz/Prüfsummen, Wiederherstellung nach fehlgeschlagenem Apply.
- **AwaitingExternalApply-Lifecycle (48.9):** Deployment_Export legt keinen Snapshot an; nur definierte Übergänge möglich; Drift/Zeitüberschreitung angezeigt ohne Statuswechsel; Snapshot erst nach Verifikation.

### T.5 Integration (Anforderung 35.4, 29.5, 47)

Der Gate-Prototyp prüft zuerst die Machbarkeit gegen das offizielle Image. Erst nach bestandenem Gate prüfen Integrationstests den realen Produktadapter je unterstützter DMS-Version; sie sind von den initialen Gate-Tests getrennt und umfassen alle jeweils freigegebenen Varianten.

### T.6 Browser (Anforderung 35.1)

Playwright-Tests ausgewählter Ansichten und Breakpoints (360–1920 px), Light/Dark-Mode, Tastaturfokus, Pending-Changes-Indikator, Review-/Drift-/Apply-Status-Workflow. Dashboard: Standard_Layout ohne GridStack bedienbar (50.6); Kennzahl-Fragment-Update per HTMX; Diagramm-Update behält dasselbe Canvas-Element (Element-Identität vor/nach Update, 50.4); Lücken als Unterbrechung, nicht als Nullwert (51.6); Tastatur-Alternative „Dashboard anpassen“ (50.10); keine CSP-Verletzungen im Report-Only-Lauf mit Chart.js und GridStack (25.8); Simulationsmarkierung im Prototyp (50.11). Lokal über `tools/run-limited.sh` ausgeführt (Zielrepo erhält eine aus `/opt/justup/AGENTS.md` angepasste `AGENTS.md`, Anforderung 35.8).

### T.7 CI-Strategie (Anforderung 35, 10, 34, 46)

Workflows nach justUp!-Vorbild (`ci.yml`, `docker-build.yml`, `security.yml`, `docs-build.yml`): Ruff (Lint+Format), pytest unter Python 3.14, ESLint/Stylelint, `node --test`, Playwright; Security-/Dependency-Scans für Python, Node-Dev und Image; Contract-/State-/Staging-/Apply-/Deployment-/Recovery-Tests; Multi-Arch-Build (amd64/arm64) mit digest-gepinnter Basis; getrennte Restore-Tests für Management_Backup und DMS_Backup; `git check-ignore`-Prüfung der Vertragsartefakte. Fehlschlag einer Prüfung → Lauf fehlgeschlagen.

### T.8 Testmatrix (Anforderungen 39–49)

| Anforderung | Ebene(n) |
|---|---|
| 39 Contract-First/Adapter | Property (2), Contract |
| 40 Funktionsprofil | Unit, Integration |
| 41 Zustandsmodell/Snapshots | Property (5, 6), State |
| 42 Staging | Property (3), Staging |
| 43 Apply-Engine | Property (4, 7), Apply |
| 44 Drift/Reconciliation | Property (6), State |
| 45 Runtime/Deployment | Deployment |
| 46 Backup/Recovery | Property (8), Recovery |
| 47 Integrations-Gate | Integration (Gate-abhängig) |
| 48 Contract/State/Apply/Recovery | alle genannten Ebenen |
| 49 GUI-Workflows | Browser, Unit |
| 50 Dashboard-Kacheln/Layout | Property (12), Unit, Browser |
| 51 Zeitreihen | Property (11), Unit, Integration (Gate-abhängig, Op. 7/Logzugriff) |

---

## Backup und Recovery (zwei Ebenen, Anforderung 46, 28)

Management_Backup und DMS_Backup sind getrennte Ebenen mit getrennter Auslösung, Prüfsumme und Wiederherstellung (46.1). Management_Backup umfasst die SQLite-DB (Benutzer, Rollen, API-Key-Hashes, Einstellungen, Change_Sets, Desired_State_Snapshots, Konfigurations_Snapshots, Apply-Historie, Execution_Journals, Audit_Log) (46.2). Der vollständige DMS-Wiederherstellungsumfang enthält Maildaten, DMS-Konfiguration, Konten-/Aliasdaten, DKIM-Schlüssel, Sieve-Filter, Rspamd-Lerndaten im Valkey-Backend und `mail-state` (46.3); der Umfang wird aus der DMS-Dokumentation und dem Compose_Stack abgeleitet. Für Datenarten ohne zulässigen Zugriff des Management_Container wird ein vom Betreiber auszuführendes Verfahren beschrieben und die Datenart als nicht gesichert ausgewiesen (46.5). Versionsübergänge (z. B. Rspamd-Lerndaten Redis→Valkey; Valkey kann RDB-Format 12 aus DMS v16 nicht laden, Bayes muss neu gelernt werden — **belegt** aus Upstream-Doku) werden bei Wiederherstellung geprüft (46.6, 29.3). Vor einem Container_Recreate-Apply erstellt die Apply_Engine ein Management_Backup und weist den Zeitpunkt des letzten verifizierten DMS_Backup aus (46.8); fehlt ein verifiziertes DMS_Backup oder ist die vollständige Wiederherstellungsabdeckung nicht nachgewiesen, verlangt die Review-Ansicht eine gesonderte Risikobestätigung mit den fehlenden Bestandteilen (46.9/46.13).

Sicherungen mit Geheimnissen werden authentifiziert verschlüsselt; Schlüssel liegen getrennt von Sicherung und gesicherter Datenbank. Verfahren, Bibliothek, Schlüsselbereitstellung, Rotation und Wiederherstellung bei Schlüsselverlust sind vor Implementierung in Task 13.1/24.2 festzulegen und zu prüfen. Ohne passenden Schlüssel gibt es keinen Klartext-Fallback. Native DMS-Schlüsseldateien behalten ihre für den Dienst erforderliche Darstellung; allgemeine JSON-Exporte enthalten keine privaten Schlüssel (27.2, 46.12).

| Statusdimension | Nachweis und Anzeige |
|---|---|
| Von der App gesicherter Umfang | Sicherung mit Manifest der enthaltenen und ausgelassenen Datenarten, Zeitpunkt, Prüfsumme, Versionen und Restore-Ergebnis; nicht zugängliche Daten bleiben als „nicht gesichert“ sichtbar |
| Vollständige Wiederherstellungsabdeckung | Vollständig nur bei Abdeckung sämtlicher Datenarten aus 46.3 durch App-Sicherung oder dokumentierte und erfolgreich getestete Betreiberverfahren; andernfalls teilweise oder nicht verifiziert |

Ein verifiziertes DMS_Backup im Review muss seinen Umfang und die getrennte Wiederherstellungsabdeckung ausweisen. Der Test einer Config-Teilsicherung belegt keine Wiederherstellbarkeit von Maildaten, Sieve oder Lerndaten.

JSON-Export und -Import nach Anforderung 28.5/28.6 sind ein eigener Konfigurationsaustausch, kein Disaster-Recovery-Verfahren. Der Export kennzeichnet Quelle und Objektart; beim Import werden DMS-Objekte über den Staging-Service in ein Change_Set übernommen. Die Vorschau ist vor Apply wieder exportierbar und erhält fehlende Anmeldedaten als offene Voraussetzungen. Vorhandene DMS-Objekte werden erneut aus DMS gelesen und konfliktgeprüft. Rollen und App-Einstellungen werden getrennt mit ihren normalen Berechtigungs- und Re-Auth-Regeln importiert.

---

## Prototyp-Konzept (Anforderung 33)

Der Prototyp nutzt den verbindlichen Stack mit Demodaten und ist lokal sowie per Compose startbar. Er bietet alle DMS-Ansichten nach Anforderung 32 und die Abläufe aus 33.9; Simulation und Konzeptvorschauen bleiben nach 33.4/33.5/33.10 sichtbar. Die visuelle Abnahme umfasst Navigation, Tabellen, Formulare, Dialoge, Karten, Light-/Dark-Mode und mobile Ansichten im gemeinsamen Stalwart-orientierten Designsystem. DMS-gerechte Anpassungen sind zulässig; zusätzliche Stalwart-Funktionen sind kein Abnahmekriterium. Sicherheitsanforderungen 24/25 gelten auch im Demo-Modus. Die leere Prototyp-Datenbank erhält mindestens 3 Domains, 50 Postfächer und 20 Aliase; der simulierte DMS-Ausgangszustand wird getrennt davon ausdrücklich als Demo-Baseline gekennzeichnet. Tasks 2–17 dürfen diese Basis vor oder nach einem nicht bestandenen Gate mit Simulation umsetzen; reale DMS-Anbindung bleibt Tasks 19–22 nach bestandenem Gate und Capability-Nachweis vorbehalten.

---

## Gate-Abhängigkeit und Roadmap-Bezug (Anforderung 36, 37, 47.11)

Reale DMS-Operationen (Domains, Postfächer, Aliase, Quotas, DKIM, Dienste/Funktionsprofil, Rspamd, Logs, Queue und Dashboard-Daten aus DMS) hängen vom Gate-Ergebnis und einem positiven Nachweis je Capability ab; nicht nachgewiesene Funktionen bleiben simuliert oder nicht unterstützt (Anforderung 36.4). Die gate-unabhängige Basis — Contract-First-Gerüst, Canonical_Domain_Model, Settings_Registry, Change_Set-/Apply-Modell gegen den simulierten Adapter, Auth/RBAC, Audit, Web-Sicherheit, Persistence_Layer, Web_GUI-Gerüst mit Simulationsmarkierungen, Dashboard-Kachelgerüst mit Dashboard_Layout-Persistenz, Aggregation simulierter Zähler und Prototyp — kann in Tasks 2–17 mit Simulation, temporären Verzeichnissen und netzseitigen Proben umgesetzt werden. Tasks 19–22, die reale DMS-Anbindung und Gate-abhängige Funktionen enthalten, beginnen erst nach bestandenem Gate und positivem Capability-Nachweis. Die Roadmap (Anforderung 37) führt das Gate als Freigabepunkt für reale DMS-Anbindung und hält offene Risiken (Quota-Ist/`doveadm`, Queue/`postqueue`, Rspamd-API-Auth, Logzugriff, Container_Recreate-Mechanismus, Variablen-/Default-Verifikation, Lerndaten-Migration, Passwort-Verfahren je Version) als nicht erledigt, bis ihre Anbindung nachgewiesen ist (47.11, 37.7).

---

## Automatisierte DMS-Erstbereitstellung (Anforderung 52)

**Entscheidung ADR-002 (Auftrag des Projektverantwortlichen, 2026-11-28):** Ein einmaliger Compose-Job `dms-bootstrap` provisioniert einen leeren DMS vor dessen erstem Start. Das reguläre Mount- und Rechtemodell des Management_Container bleibt unverändert.

| Aspekt | Festlegung |
|---|---|
| Abgrenzung | Provisioning = native Erstkonfiguration vor dem DMS-Start (`python -m app.provisioning provision`). Management = Staging, Apply, Drift ab der bestätigten Initialübernahme (Anforderung 41.14). Beide teilen nur das Dateiformat-Modul `app/adapters/formats` und den Hasher `app/security/dms_password_hash.py`. |
| Verantwortung | Zertifikat und Schlüssel: Job (`self-signed`), Betreiber (`existing`, `external`). Postmaster und Initialpostfach: Job, einmalig. Credential: Geheimnisvolume `dms-bootstrap-secrets` (`0600`), nur im Job eingebunden. Marker `.dms-manager-provisioning.json`: Konfigurationsvolume, ohne Geheimnisse. |
| Begründung nach 4.4 | Der DMS erzeugt Zertifikat und Konten für `SSL_TYPE=manual` nicht selbst. Ein Zusatzprozess im DMS_Container scheidet nach 3.5 aus; ein Schreibrecht des Management_Container scheidet nach 12 und 41.14 aus. Ein einmaliger Job mit demselben lokal gebauten Image fügt keine Laufzeitkomponente hinzu. |
| Sicherheitsgrenzen | `network_mode: none`, keine Ports, kein Socket, `cap_drop: ALL` mit der einzigen Ausnahme `cap_add: [CHOWN]`, `no-new-privileges`, `read_only`, `pids_limit`, sechs Volumes (die drei Bootstrap-Volumes plus `manager-data`, `manager-backups`, `dms-managed`, nur deren Wurzelverzeichnisse). `root` nur wegen der Besitzer frischer Volumes und Bind-Verzeichnisse. |
| Volumes | `dms-config` (Job schreibt, DMS schreibt, Manager liest), `dms-tls` (Job schreibt, DMS liest, nie im Manager; Mountpfad `/tmp/dms/custom-certs`, weil der DMS bei `SSL_TYPE=manual` nach `/etc/dms/tls` kopiert), `dms-bootstrap-secrets` (nur Job). |
| Manager-Verzeichnisse (Anforderung 52.26) | `prepare` (vor `provision`) legt `DMS_MANAGER_OWNED_DIRS` an, übergibt sie an uid/gid `10001` und setzt den Modus (`0700`; `0750` für `dms-managed`). Es öffnet das Verzeichnis mit `O_PATH|O_NOFOLLOW` und ändert Besitzer und Modus über `/proc/self/fd`, weil `root` mit nur `CAP_CHOWN` kein Verzeichnis betreten darf, das bereits dem Manager gehört; ein bereits korrektes Verzeichnis wird deshalb weder geöffnet noch gelesen. Falsch besessene reguläre Dateien direkt darin werden mit `fchownat(AT_SYMLINK_NOFOLLOW)` übernommen; Symlinks, Unterverzeichnisse, mehrfach verlinkte Dateien und Daten in `dms-config`, `dms-tls`, `dms-bootstrap-secrets` bleiben unberührt. Verworfene Alternative: `gosu` oder ein Entrypoint im Manager erforderte `CAP_SETUID`, `CAP_SETGID` und `CAP_CHOWN` in einem dauerhaft laufenden, netzwerkexponierten Dienst (Verstoß gegen 34.6). Der Manager prüft beim Start die Schreibrechte und endet bei Fehlen mit einer Logzeile (Pfad, uid, Hinweis `dms-bootstrap`). |
| Startreihenfolge | `dms-bootstrap` (completed successfully) → `mailserver` (healthy) → `manager`; der Manager hängt zusätzlich mit `required: false` am Job. Der Job hat kein Profil und läuft bei jedem `up`; er ist idempotent. Fehlschlag: Exit-Code ungleich 0, kein DMS-Start, keine Neustartschleife. **Abgelöst durch ADR-004 D3** (Ablauf siehe Abschnitt „Erststart Variante B“ unten); vorheriger Wortlaut bleibt zur Nachvollziehbarkeit stehen. |

### Erststart Variante B: Manager zuerst (ADR-004)
**Entscheidung ADR-004 (Projektverantwortlicher, 2026-11-29):** Variante B ist freigegeben, Variante A (Minimal-DMS mit Setup-Identität) entfällt. Der Entrypoint-Override und `dms-start.conf` entfallen; D2 gilt in abgewandelter Form (Manager erzeugt `dms.env` selbst, der Anwender kopiert nichts); D3 mit einem angezeigten Aktivierungsbefehl.

| Aspekt | Festlegung |
|---|---|
| Startreihenfolge | `dms-prepare` (kein Profil, einmalig: Verzeichnisse, Besitzer, Schlüssel; keine DMS-Eingaben) → `manager`. Nach dem Wizard: `tools/activate-dms.sh` → `dms-bootstrap` (Profil `dms`) → `mailserver` (Profil `dms`, `env_file` `./mailserver/managed/dms.env`, Pflichtdatei). Der Manager hängt nicht am DMS. Ersetzt 52.2/52.21 (Wortlaut). |
| Startparameter | Quelle der Wahrheit bleibt SQLite (vorgemerkte Erstkonfiguration, später Snapshots) plus versionierter Adapter. `dms.env` ist ein vom Manager erzeugtes Datenartefakt (Allowlist, atomar, kein Symlink, 0644 ohne Geheimnisse). Compose liest es als `env_file` auf dem Host; im DMS_Container läuft kein Skript. Der Unterschied zwischen Datenparsing und Skriptausführung ist per Test belegt (`bash source` führt `$(touch …)` aus, der Parser lehnt denselben Inhalt ab). |
| Aktivierung | Wizard → Bestätigung mit erneuter Authentifizierung → `dms.env` erzeugen (vorheriger Stand gesichert, `awaiting_external_apply`, Operation `container_recreate`) → Operator führt `tools/activate-dms.sh` aus (prüft Artefakt vor dem Start) → Verifikation gegen den laufenden DMS (zwölf Prüfungen: Version, Digest, SMTP, IMAP, Postmaster, Login positiv und negativ, TLS-Gültigkeit und Hostname, Startparameter, Zielzustand). Erfolg erst bei vollständig beobachteter Übereinstimmung; unbeobachtbare Werte sind „Unbekannt“. Die Erzeugung der Datei ist kein Apply. |
| Konfigurationsverwaltung | SQLite: Change_Sets, Snapshots, Audit. Adapter: einzige Übersetzung logischer Einstellungen in DMS-Variablen. DMS-native Konfiguration: Actual_State. Compose: Infrastruktur. Wizard und GUI: Bedienweg. `app/services/config_lifecycle.py` leitet die sieben Zustände (vorgemerkt, freigegeben, im Deployment gespeichert, Neustart erforderlich, im Container wirksam, durch Verifikation bestätigt, abweichend oder unbekannt) aus Fakten der Eigentümer ab und besitzt keine Einstellung. |
| Schlüssel | `dms-prepare` erzeugt Session- und Backup-Schlüssel nur bei nachweislich neuer Installation (`app/provisioning/keys.py`); Rückfall des Managers über `DMS_MANAGER_SECRETS_DIR`; Umgebungsschlüssel von Bestandsinstallationen gewinnen. Der Wizard verlangt den bestätigten Export des Recovery-Pakets. |
| Wizard | Schritte Identität, TLS, Profil, Recovery, Zusammenfassung, Bestätigung (`app/services/onboarding*.py`, `app/web/views/onboarding.py`); eine aktive Sitzung mit Lease; Angebot nur bei nachweislich leerer oder ausstehender Installation und ohne Snapshot. Kein Snapshot, kein Change_Set, kein Apply durch den Wizard (D6). |
| Sicherheitsmodell | M2b, `nosymfollow`, `ro`-Mounts, `cap_drop: ALL`, kein Docker-Socket und der unveränderte Entrypoint des offiziellen Images bleiben. Restrisiko: Ein kompromittierter Manager kann `dms.env` auf Allowlist-Werte ändern; der Aktivierungsbefehl prüft vor dem Start. Der Befund einer schreibbar eingebundenen Config-Wurzel im lokalen Dev-Stack ist offen (siehe ADR-004). |
| Contracts | Additive Erweiterung von `export-deployment` und `read-deployment-state` um `dms.env` (D7) ist freigegeben, aber im Vertrag noch nicht umgesetzt; Wizard- und Aktivierungsrouten sind keine Public-API-Pfade. Historische Gate-Ergebnisse bleiben unverändert; der neue Nachweis liegt im First-Start-Gate und ist noch nicht gegen das echte DMS ausgeführt. |

### Zustandsautomat

```
Marker lesen
 ├─ complete  → Prüfung lesend (Zertifikat, Warnung bei Abweichungen) → Exit 0, keine Änderung
 ├─ pending   → Credential vorhanden? → Zieldateien gegen Digest prüfen (alle, bevor etwas bewegt wird) → installieren → complete
 ├─ beschädigt → Exit 3, keine Änderung
 └─ kein Marker
     ├─ Konfigurationsvolume nicht leer → „bestehende Installation“, Exit 0, keine Änderung
     ├─ self-signed und TLS-Volume nicht leer → Exit 3, keine Änderung
     └─ frisch → Staging → validieren → Credential speichern → Marker pending → installieren → prüfen → Marker complete → Staging löschen
```

Schreibreihenfolge der Installation: Schlüssel, Zertifikat, `postfix-accounts.cf`, zuletzt der Marker `complete`. Jede Datei entsteht atomar (temporäre Datei im Staging, `fsync`, `rename`).

### Verhältnis zu Gate und Zustandsmodell

Das Provisioning ändert weder das Gate-Ergebnis (`.agents/reports/gate-result-17.0.0.md`) noch die Capability-Matrix. Es nutzt keinen Adapter und schreibt keinen Desired_State_Snapshot. Der Manager ermittelt den Actual_State aus dem laufenden DMS; der Administrator bestätigt die Initialübernahme; der Snapshot mit Herkunft `bootstrap` entsteht erst danach (Anforderung 41.14). Die GUI-Zustände (Anforderung 52.23) ergeben sich aus Marker, DMS-Gesundheit und Snapshot.

### TLS

| Modus | Zweck | Vertrauen |
|---|---|---|
| `self-signed` | lokaler Erststart, Tests | nicht öffentlich vertrauenswürdig, nicht produktionsfertig; Zertifikat trägt „NOT publicly trusted“ |
| `existing` | Betreiber legt `fullchain.pem` und `privkey.pem` in `dms-tls` | so vertrauenswürdig wie die Kette; wird geprüft, nie überschrieben |
| `external` | `DMS_SSL_TYPE=letsencrypt` oder eigene Verwaltung | extern; Voraussetzungen (DNS, Port 80/DNS-01-Zugang, Zertifikatsverzeichnis des DMS) trägt der Betreiber |

### Tests

`tests/provisioning/` (Unit, temporäre Verzeichnisse), `tests/deploy/test_compose_policy.py` (Reihenfolge, Mounts, Rechte), `tools/provisioning-integration/run.sh` (offizielles DMS-Image, IMAP- und SMTP-AUTH). Eine Ausführung des Jobs aus dem gebauten Management-Image benötigt den Release-Token des Image-Builds (Task 16).
