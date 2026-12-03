# Implementation Plan: DMS Manager (dms-management-platform)

## Overview

Die Umsetzung erfolgt in Python (FastAPI, Pydantic v2, Jinja2, HTMX, Bootstrap 5, Vanilla JS, SQLite) nach dem justUp!-Stack aus `design.md`. Nach der Bestandsaufnahme beginnt die technische Erprobung mit dem ausführbaren Integrations-Gate-Prototyp (Anforderung 47) gegen das offizielle, unveränderte DMS-Image. Die Gate-unabhängige Basis (Tasks 2–17) darf parallel dazu oder nach einem nicht bestandenen Gate mit Simulation, temporären Verzeichnissen und netzseitigen Proben weiterentwickelt werden. Reale DMS-Anbindung und Gate-abhängige Funktionen (Tasks 19–22) bleiben bis zu einem bestandenen Gate und einem positiven Capability-Nachweis je Funktion gesperrt.

Der Gate-Checkpoint (Task 18) wird nach Task 1 ausgeführt und bewertet die Freigabe realer DMS-Operationen. Ein nicht bestandenes Gate hält Tasks 19–22 an, sperrt aber nicht die Gate-unabhängige Basis Tasks 2–17. Task-IDs bleiben stabile Referenzen; die Ausführungsreihenfolge steht im Abhängigkeitsgraphen. Funktionen, deren Integrationsweg nicht positiv nachgewiesen ist (Rspamd, Logs, Queue, Quota-Ist, Container_Recreate, DKIM-Erzeugung), bleiben je Capability als simuliert oder nicht unterstützt gekennzeichnet und gesperrt. Container_Recreate läuft in v1 über den Deployment_Export.

Testregeln: Property-Tests nutzen Hypothesis mit mindestens 100 Beispielen. Alle hier aufgeführten Tests sind verbindlich, soweit sie MUSS-Abnahmekriterien absichern; Property-IDs dienen nur zusätzlicher Traceability. Tests gehören in das Testmodul, das den betroffenen Vertrag besitzt, und werden nicht nach Task-IDs benannt. Schwere lokale Läufe (vollständiges `pytest`, Playwright, `npm test`, Gate-Läufe) starten nur über `tools/run-limited.sh`.

## Tasks

- [x] 0. Bestandsaufnahme und minimale Gate-Voraussetzungen
  - [x] 0.1 Referenzstände und Integrationsquellen erfassen
    - Bestandsaufnahme mit Branch, Commit, Datum, Quelldateien und Nachweisstatus nach Anforderung 1 erstellen; Stalwart-Bundle als visuelle Referenz inventarisieren, ohne Code oder Assets zu übernehmen
    - Für die Gate-Berichte das Vertragsverzeichnis und die begrenzte Git-Freigabe aus Task 3.1 vorbereiten; diese technische Vorbereitung nimmt das API-Konzept nicht vorweg
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 2.6_
  - [x] 0.2 Lizenzen und Gate-Abhängigkeiten prüfen
    - Lizenzdateien der Referenzprojekte und Lizenzfolgen nach Anforderung 2 dokumentieren; `passlib==1.9.5` (BSD-3-Clause, ohne Extras) für SHA512-CRYPT festhalten, Paket-Hashes und aktuelle Security-Prüfung vor Einsatz dokumentieren
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 2.5, 5.5, 17.5_
  - [x] 0.3 Gate-Test-Wrapper bereitstellen
    - Nur die für den Gate-Lauf benötigten Teile von `tools/run-limited.sh` und `tools/test-budget.mjs` technisch prüfen, anpassen und deren Tests aus Task 2.5 bereits hier ausführen; das vollständige App-Gerüst ist keine Voraussetzung
    - _Requirements: 7.5, 35.7, 35.8, 47.9_

- [-] 1. Integrations-Gate-Prototyp gegen das offizielle DMS-Image (`tools/integration-gate/`)
  - [x] 1.1 Gate-Compose-Umgebung und Startbefehl anlegen
    - `tools/integration-gate/compose.yaml`: DMS_Container aus dem offiziellen Image `docker-mailserver/docker-mailserver`, Version per Parameter `DMS_VERSION`, über Tag mit Digest gepinnt, ohne Build-Stufe, Overlay oder Zusatzprozess
    - Runner-Container mit Python 3.14 ohne Docker-Socket, ohne `privileged`, mit `cap_drop: ALL` und `no-new-privileges`, nur über ein internes Netz mit dem DMS_Container verbunden
    - Kein vollständig schreibbares Config-Verzeichnis im Runner: ein Rechte- und Mount-Modell nach Design A.4 erproben, das ausschließlich freigegebene Dateimutationen erlaubt; optional ein Log-Volume nur lesend
    - `tools/integration-gate/run.sh <dms-version>` als dokumentierter, reproduzierbarer Startbefehl, aufgerufen über `tools/run-limited.sh`
    - _Requirements: 47.1, 47.9, 3.1, 3.2, 3.5, 3.6, 4.5, 12.6, 12.7, 34.8_
  - [x] 1.2 Runner-Kern mit Allowlist und Report-Schema implementieren
    - `tools/integration-gate/runner/core.py`: Registry der Gate-Operationen 1–10 sowie Logzugriff und Kanalprüfungen; Prozesse nur mit fester Argumentliste ohne Shell; Zeitbegrenzung je Operation
    - `runner/report.py`: Ergebnis je Operation mit Status (erfolgreich, fehlgeschlagen, nicht unterstützt, Zeitüberschreitung), Dauer, bereinigter Fehlermeldung, Schnittstelle, Nachweis (Beobachtung aus dem Runner, nicht die bloße Existenz eines Befehls), benötigten Berechtigungen, Sicherheitsgrenzen, Apply-Verhalten, kompatiblen DMS-Versionen, Einschränkungen, Ursache bei Fehlschlag und Nachweisstatus („nachgewiesen“, „nicht verifiziert“, „nicht realisierbar“)
    - _Requirements: 47.3, 47.4, 47.10, 11.1, 11.2, 11.5, 11.6, 12.9, 3.7_
  - [x] 1.3 Testfälle 1–2 umsetzen: DMS-Version und aktive Dienste oder Capabilities
    - `runner/cases/detect.py`: Einen aus dem Runner tatsächlich lesbaren, versionsgebundenen Nachweis für die DMS-Release-Version erproben; Image-Tag aus der Deployment-Datei und Protokollbanner allein gelten nicht als Laufzeitnachweis; nicht ermittelbare Version als „unbekannt“ melden
    - Dienste über Port- und Protokollproben (SMTP, Submission, IMAP, Rspamd-Controller) ermitteln; ein Dienst, der nur laut Konfigurationswert aktiv ist, wird als Unknown gemeldet
    - _Requirements: 47.2, 47.4, 13.1, 13.5, 13.9, 40.11, 45.6_
  - [x] 1.4 Testfälle 3–6 umsetzen: Postfach, Passwort, Alias, Quota-Soll
    - `runner/cases/provisioning.py`: Postfach in `postfix-accounts.cf` mit `passlib==1.9.5` erzeugtem SHA512-CRYPT-Hash samt Dovecot-Präfix anlegen; Salt/Arbeitsfaktor explizit dokumentieren und Erzeugung auf Python 3.14 prüfen; Passwort ändern; Alias in `postfix-virtual.cf` sowie Regex-Alias in `postfix-regexp.cf` anlegen und entfernen; Quota-Soll über `dovecot-quotas.cf` setzen
    - Wirkung nur von außen nachweisen: IMAP- und SMTP-AUTH-Login mit neuem und altem Passwort, Zustellung an den Alias, Quota-Antwort über IMAP `GETQUOTAROOT`, soweit DMS sie liefert
    - Übernahmeverzögerung bis zur Wirkung messen (`DMS_CONFIG_POLL`); einzelne Aliasvarianten getrennt testen: Einzelziel, Mehrfachempfänger, verschachtelt, Catch-all, Regex, jeweils mit aktivierten Quotas und Zustellproben an reguläre Postfächer; notwendige Selbsteinträge und Einschränkungen dokumentieren
    - _Requirements: 47.2, 47.4, 12.5, 17.5, 18.1, 18.2, 3.3_
  - [x] 1.5 Testfälle 8–10 umsetzen: Konfigurationsänderung, Rücklesen, externe Änderung
    - `runner/cases/state.py`: eine dokumentierte Konfigurationsänderung anwenden und ihre Wirkung beobachten; Zustand durch erneutes Parsen und eine Verhaltensprobe zurücklesen
    - Externe Änderung per Hash- und Re-Parse-Vergleich erkennen; konkurrierenden Schreibzugriff zwischen Prüfung und Ersetzung gezielt auslösen und das Koordinationsverfahren nach 14.13 prüfen; Domain ohne Einträge sowie Domain mit erstem Eintrag im selben Change_Set getrennt auf Persistenz und Rücklesbarkeit testen
    - _Requirements: 47.2, 44.5, 41.8_
  - [x] 1.6 Testfall 7 und Logzugriff umsetzen (nicht blockierend, dokumentiert)
    - `runner/cases/optional.py`: Rspamd-Controller-API (Port 11334) im internen Netz mit Controller-Passwort lesen, Statistik und Zähler (gescannt, Aktionen) abrufen, Erreichbarkeit ohne Passwort und aus dem veröffentlichten Netz prüfen
    - Logzugriff klären: geteiltes Log-Volume gegenüber Docker-Logs; je Logkategorie (SMTP, IMAP, Spam, Security) Zugriffsweg oder Einschränkung festhalten, ebenso ob ein- und ausgehender Mailverkehr ohne Adressen zählbar ist
    - _Requirements: 47.2, 47.5, 47.7, 12.4, 19.1, 21.6, 51.10_
  - [x] 1.7 Socket-pflichtige Wege prüfen und als Kanalbewertung dokumentieren
    - `runner/cases/channels.py`: Erreichbarkeit von `setup`, `doveadm` (Quota-Ist, Training), `postqueue` und `postsuper` sowie eines Container_Recreate-Mechanismus aus dem Runner ohne Socket prüfen; einen tatsächlich beobachtbaren Nachweis für externe Neuerstellung und eine exportierte Deployment-Einstellung erproben; Ergebnis mit Ursache als „nicht realisierbar“ oder „nachgewiesen“ festhalten
    - _Requirements: 12.1, 12.2, 12.3, 45.7, 47.10_
  - [-] 1.8 Gate-Auswertung implementieren
    - `runner/evaluate.py`: Gate bestanden genau dann, wenn die Operationen 1–6 und 8–10 sowie Rechtebegrenzung, atomare Ersetzung und Schreibkoordination nachgewiesen sind; Anlegen/Ersetzen von `user-patches.sh` und nicht freigegebenen Overrides muss scheitern, freigegebene Dateien müssen atomar und in DMS sichtbar ersetzt werden können; Einzeldatei-Mounts auf Ersetzbarkeit und Inode-Bindung testen; Testfall 7 und Logzugriff fließen nur als Einschränkung ein; bei Fehlschlag Status „nicht bestanden“ mit betroffenen Operationen und Alternativen mit Restrisiko
    - Ergebnis maschinenlesbar nach `.agents/contracts/integration/gate-result-<dms-version>.json` schreiben; ADR-001 bleibt „vorläufig“, bis ein Ergebnis „bestanden“ vorliegt
    - _Requirements: 47.3, 47.5, 47.6, 47.10, 47.11, 47.12, 4.7, 12.9, 12.10, 12.11, 14.13_
    - Stand 2026-11-28: Gate-Lauf wiederholt, `gate-result-17.0.0.json` aktualisiert, Ergebnis unverändert „nicht bestanden“. Einzeldatei-Mounts als alleiniges Modell sind widerlegt (Inode-Bindung, keine atomare Ersetzung mit Sichtbarkeit; Details in `.agents/reports/gate-result-17.0.0.md`). Haken 1.8 bleibt offen, bis das Gate besteht
  - [x] 1.9 Unit-Tests für die Gate-Auswertung schreiben
    - `tests/integration_gate/test_evaluate.py`: fehlende zentrale Operation oder fehlender Nachweis für Rechtebegrenzung/Ersetzung/Schreibkoordination ergibt „nicht bestanden“; fehlende Operation 7 oder fehlender Logzugriff ergeben „bestanden mit Einschränkung“; Existenz eines Befehls allein zählt nicht als Nachweis
    - _Requirements: 47.4, 47.5, 47.6_

- [x] 18. Gate-Checkpoint: Integrationsnachweis auswerten (Architektur-Gate, Anforderung 47)
  - `tools/run-limited.sh tools/integration-gate/run.sh <dms-version>` gegen jede zu unterstützende DMS-Version (zuerst DMS 17) ausführen und `gate-result-<dms-version>.json` prüfen
  - Bestehenskriterium: Die zentralen Operationen 1–6 und 8–10 sind unter Einhaltung der Anforderungen 3, 4, 11, 12 und 45 nachgewiesen. Rechtebegrenzung, atomare Ersetzung und Schreibkoordination sind blockierend. Rspamd-Statistik (Operation 7) und Logzugriff blockieren nicht, ihr Ergebnis muss aber mit Einschränkung dokumentiert sein
  - Diesen Checkpoint nach Task 1 ausführen. Bestanden: Rechte-, Ersetzungs- und Koordinationsnachweise prüfen, Container-Varianten nach allen Kriterien aus Anforderung 4 vergleichen, ADR-001 mit belegten Grenzen abschließen und reale DMS-Operationen freigeben. Nicht bestanden: Gate-abhängige Tasks 19–22 bleiben gesperrt; Gate-unabhängige Tasks 2–17 dürfen mit Simulation, temporären Verzeichnissen und netzseitigen Proben fortfahren. Jede reale Funktion benötigt zusätzlich ihren eigenen positiven Capability-Nachweis.
  - _Requirements: 47.5, 47.6, 47.11, 4.7, 36.4, 37.5_
  - Stand 2026-11-28: DMS 17.0.0 **bestanden mit Einschränkung** nach Entscheidungspaket M2b (Host-Mount nosymfollow, Sperre plus Ledger plus Compare-and-swap, Adressgrenze Alternative E, Versionsdeklaration mit Proben). Einschränkungen: leere Domain nicht darstellbar (nur diese Funktion), Rspamd/Logzugriff/Kanäle, Version nur plausibilisiert. Früherer Stand (nicht bestanden): Untersuchungsergebnisse und Alternativen mit Restrisiko stehen in `.agents/reports/gate-result-17.0.0.md`; Nutzerentscheidung offen; ADR-001 bleibt vorläufig, Tasks 19–23 gesperrt
  - Folgeaktionen laut `.agents/reports/gate-result-17.0.0.md` und `.agents/tasks/gate-investigation/report.md`:
    - Op 1, Versionserkennung: einen vertrauenswürdigen End-to-End-Nachweis entwickeln und testen, der den gepinnten Image-Digest mit der tatsächlich laufenden Container-Identität bindet; Neustart/Neuerstellung muss eine erneute Attestierung erzwingen. Erfolg: falsche oder veraltete Identität wird als unbekannt erkannt und Schreibzugriffe bleiben gesperrt.
    - Op 8, Dateimutationen: Einzeldatei-Mounts und alternative Rechte-/Dateisystemmodelle isoliert prüfen. Erfolg: freigegebene Dateien werden atomar ersetzt und von DMS sofort gesehen; nicht freigegebene Hooks/Overrides können nicht angelegt oder geändert werden; Symlink-, Inode-, Rechte- und Konkurrenzfälle erfüllen weiterhin 12.10/12.11.
    - Op 9, Authentifizierung: gemeldete Fremdpasswort-Authentifizierung als P0-Sicherheitsblocker behandeln und den DMS-17-Befund gezielt mit negativen Authentifizierungstests eingrenzen. Erfolg: eine Korrektur in einer unveränderten offiziellen DMS-Version verhindert die unberechtigte Anmeldung über die getesteten Protokolle; alle negativen Tests bestehen. Adressablehnungen allein und eine eigene Image-Modifikation erfüllen das Kriterium nicht.
    - Op 10, Schreibkoordination: eine technisch durchgesetzte oder von DMS unterstützte Koordination samt Konflikterkennung nachweisen; organisatorische Exklusivfenster reichen nicht. Erfolg: konkurrierende Manager- und DMS-Schreibvorgänge verlieren keine bestätigten Änderungen stillschweigend und nicht auflösbare Konflikte brechen mit einem erkennbaren Fehler ab.

- [x] 2. Projektgerüst nach justUp!-Stack (Gate-unabhängig)
  - [x] 2.1 `pyproject.toml` und App-Gerüst anlegen
    - `requires-python = ">=3.14"`; Laufzeitabhängigkeiten FastAPI, Uvicorn, Pydantic v2, Jinja2 und `passlib==1.9.5`; Dev-Abhängigkeiten pytest, pytest-xdist, Hypothesis und Ruff (mit Bandit-Regeln), alle in festen Versionen
    - Modulstruktur nach Design A.6 (`app/api`, `schemas`, `services`, `apply`, `settings`, `adapters`, `config`, `db/sqlite`, `auth`, `audit`, `middleware`, `templates`, `static`) und App-Factory
    - Health-Endpunkt ohne Authentifizierung und ohne interne Details; Startverweigerung ohne Session-Signaturschlüssel aus Umgebungsvariable oder Secret-Datei
    - _Requirements: 5.1, 5.3, 5.4, 5.6, 8.1, 22.2, 27.5, 30.1, 30.2_
  - [x] 2.2 Dev-Tooling, Test-Wrapper und `AGENTS.md` aus justUp! geprüft übernehmen
    - `package.json` mit exakt gepinnten Dev-Abhängigkeiten ESLint, Stylelint und Playwright sowie `node --test`; Node nur als Dev-Werkzeug
    - `tools/run-limited.sh` und `tools/test-budget.mjs` nach technischer Eignungsprüfung aus `/opt/justup/tools/` übernehmen und anpassen: Umgebungsvariablen-Präfix, Lock-Verzeichnis und Layout-Profile auf dieses Repository umstellen; justUp!-spezifische Teile (`/opt/justup/.venv`, sslyze, `setup.conf`, `/opt/ux-test-tools`, justUp!-CI-Tags) nicht übernehmen
    - `AGENTS.md` mit sinngemäß übernommenen Regeln aus `/opt/justup/AGENTS.md`: Wrapper-Pflicht für schwere Läufe, nur betroffene Tests starten, höchstens 2–3 parallele Implementierungsagenten, keine fremden Testprozesse beenden, keine `waitForTimeout` oder erhöhten Timeouts, Playwright nur aus der Repository-Installation, keine Tools ins Repository installieren
    - _Requirements: 7.2, 7.5, 35.7, 35.8_
  - [x] 2.3 Statische Frontend-Bibliotheken lokal einbinden
    - Bootstrap 5, HTMX, Chart.js, Material Icons und separat lizenzgeprüfte Schriften entsprechend Design C.9; GridStack.js nur bei Umsetzung der optionalen Kachelanordnung unter `app/static/vendor/` mit Versions- und Lizenzangabe; keine direkte Übernahme aus dem Stalwart-Bundle ohne gesonderte Lizenzprüfung; keine CDN-Verweise, kein Build-Schritt, keine weitere Dashboard- oder UI-Bibliothek
    - _Requirements: 6.1, 6.3, 6.4, 6.5, 6.6, 6.7, 7.1, 50.13_
  - [x] 2.4 Unit-Tests für App-Start schreiben
    - `tests/test_app_startup.py`: Start ohne Signaturschlüssel schlägt fehl; Health-Endpunkt antwortet ohne Authentifizierung und ohne interne Details; Templates enthalten keine externen Asset-URLs
    - _Requirements: 22.2, 27.5, 6.5_
  - [x] 2.5 Tests für den angepassten Test-Wrapper schreiben
    - `tests/tools/test_run_limited.py`: Budgetberechnung mit gepinnten Kern- und RAM-Werten, Mindestwert 1 je Kennzahl, verschachtelter Aufruf ohne erneutes Locking
    - _Requirements: 35.7, 35.8_

- [x] 3. Contract-Gerüst und Canonical_Domain_Model (Gate-unabhängig)
  - [x] 3.1 Vertragsverzeichnis und Canonical_Domain_Model anlegen
    - `.agents/contracts/{public-api,dms-adapter,settings,domain-model,integration}/` anlegen; `.gitignore` so begrenzt anpassen, dass ausschließlich Vertragsartefakte samt Elternpfaden freigegeben werden; `.agents/webui/` bleibt unverändert und ignoriert; erwartete Vertragsdateien müssen in Git erfasst sein
    - `app/schemas/domain.py`: Pydantic-Modelle für Domain, Mailbox, Alias (einschließlich Catch-all und Regex), Quota, DKIM-Status und Einstellungswerte mit Logischen_Schlüsseln; Export nach `domain-model/canonical-model.json`
    - _Requirements: 10.1, 10.2, 36.3, 39.3, 39.6, 10.3, 39.1_
  - [x] 3.2 Settings_Registry implementieren
    - `app/settings/registry.py`: typisierte Einträge mit Logischer_Schlüssel, Datentyp, Beschreibung, Validierung, zulässigen Werten, Abhängigkeiten, Berechtigung, Sensitivität, Capabilities, Apply_Klasse und Rücklesbarkeit
    - Funktionsprofil-Schlüssel (`services.*`, `spam.greylisting.enabled`, `spam.learning.auto.enabled` mit initialem Wert `false`) und Dienstabhängigkeiten (zum Beispiel OpenDKIM gegenüber Rspamd-DKIM) aufnehmen; nicht geführte Schlüssel abweisen
    - Export nach `settings/settings-schema.json`
    - _Requirements: 39.12, 39.13, 40.2, 40.5, 45.1, 19.7, 10.5_
  - [x] 3.3 DMS_Adapter_Contract als Operationsdefinitionen implementieren
    - `app/adapters/contract.py`: je Freigegebene_Operation Name, Parameterschema, Klassifikation (lesend, Konfiguration, Operational_Action), Capability-Anforderungen, Semantik, Ergebnistyp, getrennte fachliche und technische Fehlercodes, Rolle, Sicherheitsanforderungen, Zeitbegrenzung, Apply_Klasse, Mindest-DMS-Version, Idempotenz und als sicher gekennzeichnete Compensating_Actions; ohne DMS-Parameternamen und ohne Dateiformate
    - Export je Operation nach `.agents/contracts/dms-adapter/<operation>.json`
    - _Requirements: 39.4, 39.5, 39.11, 11.8, 11.10, 10.4, 43.17, 43.18, 45.1_
  - [x] 3.4 Capability_Matrix als Vertragsartefakt und Loader anlegen
    - `.agents/contracts/integration/capability-matrix.json` mit Funktion, Backend_Schnittstelle, Apply_Klasse, verifizierten Variablennamen und Defaults, getesteten Versionen und Einschränkungen; Nachweise aus dem Gate versionsgebunden übernehmen; jede nicht geprüfte Funktion bleibt „nicht verifiziert“
    - `app/adapters/capability_matrix.py`: Abgleich zu „unterstützt“, „eingeschränkt unterstützt“ oder „nicht unterstützt“; unbekannte Versionen gelten als nicht unterstützt, auch bei ähnlicher Versionsnummer
    - _Requirements: 13.2, 13.3, 13.4, 40.6, 40.8, 40.9_
  - [x] 3.5 Prüfwerkzeug für Vertragskonsistenz implementieren
    - `tools/check_contracts.py`: erzeugtes OpenAPI-Dokument gegen `public-api/openapi-v1.json`, Settings_Registry gegen `settings-schema.json`, Adapter-Operationen gegen `dms-adapter/*.json` vergleichen; erwartete Dateien explizit enumerieren, fehlende Dateien/leere Eingaben abweisen, Git-Erfassung und `git check-ignore` prüfen; bei Abweichung Abbruch mit Benennung der Pfade, Schlüssel oder Operationen
    - _Requirements: 10.6, 10.7, 10.8, 10.9, 9.2_
  - [x] 3.6 Contract-Tests für Public_API_Contract und Vertragsexporte schreiben
    - `tests/contracts/test_public_api_contract.py`: Public_API_Contract (nach Task 12.1) und Canonical-Model-Export enthalten keine DMS-Parameternamen, Pfade oder Kommandos; Exporte von Registry und Adapter-Contract stimmen mit den abgelegten Artefakten überein
    - _Requirements: 48.1, 39.3, 10.7, 39.10_

- [x] 4. Persistence_Layer mit SQLite (Gate-unabhängig)
  - [x] 4.1 Implement the connection and current schema initialization
    - `app/db/sqlite/connection.py` nach justUp!-Vorbild: WAL, `busy_timeout`, Foreign Keys, serialisierte Schreibzugriffe, Transaktion je zusammengehöriger Änderung
    - `app/db/sqlite/schema.py` initializes empty databases and rejects incompatible non-empty schemas without changes; no pre-1.0 upgrade mechanism.
    - _Requirements: 41.2, 41.3_
  - [x] 4.2 Kernschema und Repositories implementieren
    - Tabellen nach Design D.5 (`app_users`, `api_keys`, `sessions`, `settings_values`, `change_sets`, `change_items`, `desired_state_snapshots`, `config_snapshots`, `execution_journals`, `audit_log`, `login_attempts`, `dms_capabilities`, `dashboard_layouts`, `metric_samples`) und Repositories
    - Trigger, die UPDATE und DELETE auf `audit_log`, `execution_journals` und `desired_state_snapshots` abweisen; fortlaufende Revisionsnummer, Herkunft `bootstrap`/`apply`/`adopt`, Akteur und Ausgangsrevision; Change_Set-Verweis genau für Herkunft `apply` durch Constraints sichern
    - `metric_samples` nur mit Kennzahlname, Zeitstempel, Zählwerten, Lückenkennzeichnung und Quelle, ohne Adress- oder Inhaltsfelder
    - _Requirements: 41.1, 41.10, 41.13, 26.5, 43.12, 42.3, 42.4, 51.7_
  - [x] 4.3 Test schema initialization and append-only tables
    - Schema tests cover initialization, refusal without changes and append-only triggers; metrics contain no address or message content.
    - _Requirements: 41.3, 41.10, 26.5, 51.7_

- [x] 5. Config_Parser, Config_Printer und Config_Manager (Gate-unabhängig, gegen temporäre Verzeichnisse)
  - [x] 5.1 Parser und Printer für die DMS-Konfigurationsdateien implementieren
    - `app/adapters/formats/` (je Adapter-Version zugeordnet): `postfix-accounts.cf`, `postfix-virtual.cf`, `postfix-regexp.cf`, `dovecot-quotas.cf` als typisierte Modelle; nicht verwaltete Zeilen und Kommentare bleiben erhalten, ebenso Kommentare an verwalteten Einträgen, wo möglich
    - Fehler bei ungültigen Zeilen mit Dateiname, Zeilennummer und Grund; ohne verlustfreien Round-Trip werden nur die betroffenen Einträge geändert
    - _Requirements: 14.1, 14.2, 14.3, 14.10, 14.11, 14.12_
  - [x] 5.2 Property-Test für Config-Round-Trip schreiben
    - **Property 1: Config-Datei Round-Trip**
    - **Validates: Requirements 14.4**
    - In `tests/config/test_parsers.py`; Generatoren für Konten, Aliase, Regex-Aliase und Quotas einschließlich Nicht-ASCII-Zeichen und Kommentaren
  - [x] 5.3 Config_Manager implementieren
    - `app/config/manager.py`: Schreiben nur im Auftrag der Apply_Engine mit validierter Dateimutation aus dem versionsspezifischen Adapter; ausschließlich das im Gate nachgewiesene Rechte- und Koordinationsmodell verwenden; vorherigen Konfigurations_Snapshot sichern und geheime Inhalte verschlüsseln; atomar ersetzen (temporäre Datei, `fsync`, `os.replace`); bei Validierungsfehler bleibt die Datei unverändert; Konfliktfehler, wenn der Datei-Hash vom Stand der Ausgangsrevision abweicht
    - Dateirechte für Schlüssel- und Geheimnisdateien nur für den Dienstbenutzer
    - _Requirements: 14.5, 14.6, 14.7, 14.9, 14.13, 27.2, 27.4, 8.5_
  - [x] 5.4 Unit-Tests für den Config_Manager schreiben
    - `tests/config/test_config_manager.py`: atomares Ersetzen, Snapshot vor dem Schreiben, unveränderte Datei bei Validierungsfehler, Konflikt bei geänderter Ausgangsrevision, Dateirechte
    - _Requirements: 14.6, 14.7, 14.9, 27.4_

- [x] 6. DMS_Adapter-Schnittstelle, simulierter Adapter und Capability_Detector (Gate-unabhängig)
  - [x] 6.1 Adapter-Schnittstelle und Ergebnistypen implementieren
    - `app/adapters/base.py`: `DmsAdapter`-Protocol nach Design C.3, `OperationResult` mit Status, Dauer und bereinigter Meldung, getrennte fachliche und technische Fehlercodes, Validierung jedes Parameters gegen das Contract-Schema vor der Ausführung, Zeitbegrenzung, Antwort „nicht unterstützt“ ohne Ausführung
    - _Requirements: 8.6, 11.1, 11.3, 11.4, 11.5, 11.6, 11.7, 11.10_
  - [x] 6.2 `SimulatedDmsAdapter` implementieren
    - `app/adapters/simulated.py`: In-Memory-DMS_Configuration_State, Übersetzung Logischer_Schlüssel ↔ simulierte DMS-Darstellung nach dem DMS-17-Ausgangsvorschlag, Unknown für nicht rückübersetzbare Werte, Simulationsmarkierung an jedem Ergebnis, Konfigurationsoperationen nur im Apply-Auftrag
    - Simulierte kumulative Zähler (gescannt, Spam, ein- und ausgehend) mit einstellbarer Rücksetzung und Abfragefehlern als Quelle `simulated` für den Zeitreihen-Sampler
    - _Requirements: 39.7, 39.8, 11.9, 33.5, 47.8, 50.11_
  - [x] 6.3 Capability_Detector implementieren
    - `app/adapters/capability_detector.py`: Version und Capabilities beim Start und nach erkanntem Neustart oder Versionswechsel ermitteln, Abgleich gegen die Capability_Matrix, Status „DMS-Version unbekannt“ mit deaktivierten Schreiboperationen, Capability nur aus Statusabfrage oder beobachtetem Verhalten ableiten, sonst Unknown; Ergebnis in `dms_capabilities` speichern
    - _Requirements: 13.1, 13.2, 13.4, 13.5, 13.8, 13.9_
  - [x] 6.4 Property-Test für Parameter-Validierung schreiben
    - **Property 10: Parameter-Validierung des DMS_Adapter**
    - **Validates: Requirements 11.3, 11.4**
    - In `tests/adapters/test_adapter_contract.py`; Schema-Konformität darf Berechtigungs-, Capability- oder Apply-Prüfungen nicht ersetzen
  - [x] 6.5 Property-Test für Übersetzungs-Round-Trip schreiben
    - **Property 2: Canonical-Model Übersetzungs-Round-Trip je DMS-Version**
    - **Validates: Requirements 39.9**
    - In `tests/adapters/test_adapter_contract.py`, parametrisiert über alle registrierten Adapter-Implementierungen
  - [x] 6.6 Property-Test für Unknown-Zustände schreiben
    - **Property 6: Unknown bleibt Unknown**
    - **Validates: Requirements 13.9, 40.11, 44.12**
    - In `tests/adapters/test_capability_detector.py`
  - [x] 6.7 Kompatibilitätsprüfung und Diagnosedaten im Service_Layer implementieren
    - `app/services/compatibility.py`: Ziel-DMS-Version gegen Capability_Matrix und vorhandene Adapter prüfen, betroffene Funktionen und nötige Zustandsmigrationen (zum Beispiel Rspamd-Lerndaten Redis → Valkey) auflisten; Diagnosedaten fehlgeschlagener Operationen mit Operation, Version, Backend_Schnittstelle und bereinigter Meldung
    - _Requirements: 29.2, 29.3, 29.7_

- [x] 7. Change_Sets und Staging im Service_Layer (Gate-unabhängig)
  - [x] 7.1 Staging-Service implementieren
    - `app/services/staging.py`: Change_Set anlegen, Änderungen vormerken, einzeln bearbeiten, einzeln verwerfen, ganzes Change_Set verwerfen, Configuration_Diff, Abhängigkeiten und Konflikte abfragen; Validierung gegen die Settings_Registry; Statusmodell nach Anforderung 42.8; Neustart-Festigkeit
    - Mehrere parallele Change_Sets je DMS-Instanz führen; Konflikte über Ausgangsrevision, überlappende Schlüssel und gemeinsame fachliche Abhängigkeiten erkennen; einen freigegebenen Plan bei Bearbeitung invalidieren
    - Operational_Actions im Change_Set abweisen; Passwortänderung speichert nur den Ziel-Hash (SHA512-CRYPT nach Adapter-Contract), der Diff zeigt nur die Tatsache der Änderung
    - Berechtigungsprüfung über das Auth_Module und Audit jeder Aktion
    - _Requirements: 42.1, 42.2, 42.3, 42.4, 42.5, 42.6, 42.7, 42.8, 42.9, 42.11, 43.20, 27.2, 27.3, 39.13, 8.2, 8.4, 26.1, 40.4_
  - [x] 7.2 Fachliche Validierungen für Domains, Postfächer, Aliase und Quotas implementieren
    - `app/services/mail_objects.py`: Adresssyntax, nachgewiesener Domain-Lebenszyklus im Candidate_State, Duplikatkonflikte nur für Neuanlagen unter Beachtung bestätigter Catch-all-Selbsteinträge, Passwortrichtlinie, Quota-Vormerkung, Regex-Syntax nach der Postfix-Regex-Variante mit Fehlerstelle, Erkennung von Weiterleitungsschleifen, Abweisen beim Entfernen einer Domain mit abhängigen Objekten samt deren Anzahl, Catch-all-Aliase
    - _Requirements: 16.1, 16.2, 16.7, 17.1, 17.2, 17.3, 17.4, 17.7, 18.1, 18.2, 18.3, 18.4, 18.5_
  - [x] 7.3 Property-Test für Staging ohne DMS-Änderung schreiben
    - **Property 3: Staging verändert DMS nie**
    - **Validates: Requirements 42.1, 42.7, 48.7**
    - In `tests/services/test_staging.py`
  - [x] 7.4 Property-Test für die Abweisung ungültiger Strukturen schreiben
    - **Property 9: Abweisung ungültiger vorgemerkter Strukturen**
    - **Validates: Requirements 17.3, 18.5**
    - In `tests/services/test_mail_objects.py`
  - [x] 7.5 Staging-Tests für Neustart, Diff und veraltete Ausgangsrevision schreiben
    - In `tests/services/test_staging.py`: Change_Sets überdauern einen Neustart; Diff korrekt; Passwort-Hash erscheint nicht im Diff; veraltete Ausgangsrevision ergibt Konflikt; Operational_Action wird abgewiesen
    - _Requirements: 48.3, 42.4, 42.11, 27.3_

- [x] 8. Apply_Engine gegen den simulierten Adapter (Gate-unabhängig)
  - [x] 8.1 Phasen Load bis Plan mit Preflight_Validation implementieren
    - `app/apply/preflight.py` und `app/apply/plan.py`: Load, Refresh, Conflict Detection, Preflight (Eingaben, Berechtigungen, Capabilities, Abhängigkeiten, Apply_Klassen), Abweisung von Unsupported und unbekannten DMS-Parametern, Abweisung gemischter Container_Recreate-Change_Sets mit Benennung der Klassen und Aufteilungsangebot, deterministischer Ausführungsplan mit Reihenfolge, Diensten, Reloads und Neuerstellungen
    - _Requirements: 43.1, 43.2, 43.3, 43.4, 43.5, 43.6, 43.7, 43.16, 40.5, 45.3_
  - [x] 8.2 Phasen Review bis Finalize implementieren
    - `app/apply/engine.py`: Ausführung nur mit Bestätigung der unveränderlichen Change_Set-Version, Ausgangsrevision und Plan-ID; Zustand, Adapter, Capabilities und Berechtigungen unter Apply-Sperre unmittelbar vor Execute erneut prüfen; vor jeder Nebenwirkung Audit und geplante Operation dauerhaft persistieren, danach Ergebnis/Verifikation ergänzen; Apply-Sperre je DMS-Instanz; Konfigurations_Snapshot vor Execute; Verify je Operation; Execution_Journal ohne Geheimnisse; bei Erfolg neuer Desired_State_Snapshot; bei Teilfehler Actual_State neu ermitteln, Status teilweise oder fehlgeschlagen, letzten Snapshot unverändert lassen, keine automatische Wiederholung; erneute Verifikation ohne erneute Ausführung; Compensating_Action nur, wenn als sicher gekennzeichnet und bestätigt
    - Unterbrochene Applies beim Start kennzeichnen und die Sperre lösen; bei SIGTERM laufenden Apply als unterbrochen protokollieren und SQLite konsistent schließen
    - Wiederherstellung eines Konfigurations_Snapshot als Change_Set über den regulären Apply; Audit von Ersteller und Bestätiger getrennt
    - _Requirements: 43.6, 43.8, 43.9, 43.10, 43.11, 43.12, 43.14, 43.14, 43.15, 43.18, 43.19, 43.21, 43.22, 34.7, 26.2, 14.8, 45.2_
  - [x] 8.3 Deployment_Export und Lebenszyklus AwaitingExternalApply implementieren (v1-Weg für Container_Recreate)
    - `app/apply/deployment_export.py`: validierter Compose- und Env-Export, der nur Settings_Registry-Schlüssel ändert und jeden Funktionsprofil-Dienst ausdrücklich setzt, mit Anleitung zu Sicherung und Rückweg; Variablennamen kommen aus dem versionsspezifischen Adapter
    - Lebenszyklus in `app/apply/engine.py`: nach dem Export Status AwaitingExternalApply ohne Desired_State_Snapshot; nur die Übergänge nach Anforderung 42.14; Drift oder überschrittene Wartezeit nur anzeigen; Abschluss erst nach Verifikation der Running_Configuration (beim simulierten Adapter simuliert)
    - Umgebungsvariablen getrennt nach „festgelegt“, „im Container gesetzt“ und „vom Dienst übernommen“ ausweisen und erst nach Bestätigung als aktiv führen
    - _Requirements: 42.13, 42.14, 42.15, 42.16, 45.3, 45.4, 45.5, 45.9, 45.10, 45.11, 45.12, 40.3_
  - [x] 8.4 Property-Test für gemischte Apply_Klassen schreiben
    - **Property 4: Gemischte Apply_Klassen werden abgewiesen**
    - **Validates: Requirements 43.16, 48.10**
    - In `tests/apply/test_preflight.py`
  - [x] 8.5 Property-Test für Plan-Determinismus schreiben
    - **Property 7: Determinismus des Ausführungsplans**
    - **Validates: Requirements 43.7**
    - In `tests/apply/test_plan.py`
  - [x] 8.6 Property-Test für unveränderliche Desired_State_Snapshots schreiben
    - **Property 5: Desired_State_Snapshots sind unveränderlich**
    - **Validates: Requirements 41.10, 43.14, 43.14, 48.11**
    - In `tests/apply/test_engine.py`
  - [x] 8.7 Apply- und Deployment-Tests schreiben
    - In `tests/apply/test_deployment_export.py`: Export legt keinen Snapshot an; nur definierte Übergänge aus AwaitingExternalApply; Drift und Zeitüberschreitung ohne Statuswechsel; Umgebungsvariable nicht sofort aktiv
    - In `tests/apply/test_engine.py`: parallele Applies, unterbrochener Apply beim Start, Erkennung teilweiser Ausführung, Execution_Journal ohne Geheimnisse, verworfene Freigabe bei nachträglicher Change_Set-/Zustands-/Rechteänderung, Absturz zwischen Nebenwirkung und Ergebnis, Audit-/Journal-Schreibfehler vor und nach der Nebenwirkung
    - _Requirements: 48.4, 48.5, 48.9_

- [x] 9. Drift Detection und Reconciliation (Gate-unabhängig gegen den simulierten Adapter)
  - [x] 9.1 Drift-Erkennung und Reconciliation implementieren
    - `app/services/drift.py`: Configuration_Drift gegen den jüngsten Desired_State_Snapshot und Operational_Drift getrennt; Desired-Wert, Actual-Wert, letzter Prüfzeitpunkt und Ursache; Auslöser (Start, Intervall, Ansicht mit Mindestalter, vor und nach Apply, Neustart oder Versionswechsel); höchstens ein Abgleich je Instanz; im Hintergrund nur erkennen und melden; Unknown und Not_Observable statt Defaults
    - Restore_Desired_State erzeugt ein Change_Set; Adopt_Actual_State legt erst nach Bestätigung einen Snapshot an; Keep_Drift speichert Begründung und Akteur
    - Initialisierung: ohne Snapshot DMS-Schreiben sperren, validierten Actual_State anzeigen und nach Admin-Bestätigung ohne DMS-Änderung als `bootstrap`-Snapshot übernehmen; Adopt erzeugt nach erneuter Prüfung einen `adopt`-Snapshot. Getrennte Ausgabe von Desired_State, Actual_State (mit Ermittlungszeitpunkt) und Candidate_State; Zeitreihen fließen nicht in Desired_State, Actual_State oder Drift ein
    - _Requirements: 44.1, 44.2, 44.3, 44.4, 44.5, 44.6, 44.7, 44.8, 44.9, 44.10, 44.11, 44.12, 41.6, 41.7, 41.8, 41.11, 41.12, 41.13, 41.14_
  - [x] 9.2 State-Tests für Drift und Reconciliation schreiben
    - `tests/services/test_drift.py`: externe Änderung erzeugt Drift; leere Datenbank bleibt bis zur bestätigten Initialübernahme für DMS-Schreiben gesperrt; Bootstrap und Adopt erzeugen korrekte Herkunft ohne DMS-Schreibzugriff; Adopt wirkt erst nach Bestätigung; Restore löst einen regulären Apply aus; Zustände bleiben getrennt
    - _Requirements: 48.2_

- [x] 10. Auth_Module, Audit_Log und Web-Sicherheit (Gate-unabhängig)
  - [x] 10.1 Auth_Module implementieren
    - `app/auth/`: PBKDF2-HMAC-SHA256 mit dokumentierten Parametern, Sessions mit neuer ID beim Login und serverseitiger Invalidierung, Cookies `HttpOnly`, `Secure` (bei HTTPS) und `SameSite=Strict`, Sperre nach 5 Fehlversuchen in 15 Minuten je Konto und Quell-IP, zeitkonstanter Vergleich
    - Rollen Administrator, Operator und Lesezugriff mit getrennten Berechtigungen und Standardzuordnung; API-Keys mit einmaliger Klartextausgabe, Hash, Rolle, Ablaufdatum und letzter Nutzung; Schutz des letzten Administrators; erneute Authentifizierung bei sicherheitskritischen Änderungen; Management_Application_State direkt als SQLite-Transaktion mit Audit
    - _Requirements: 23.1, 23.2, 23.3, 23.4, 23.5, 23.6, 23.7, 23.8, 23.9, 23.10, 23.11, 24.1, 24.2, 24.3, 24.4, 24.5, 24.6, 42.12, 9.6_
  - [x] 10.2 Audit_Log-Service implementieren
    - `app/audit/service.py`: UTC-Zeit, Akteur oder API-Key, Quell-IP, Aktion, Ziel, Change_Set-ID, Ergebnis; Bestätiger getrennt vom Ersteller; Filter für Abfragen; Geheimnisse ausgeschlossen; Abbruch der Aktion, wenn der Audit-Eintrag nicht geschrieben werden kann
    - _Requirements: 26.1, 26.2, 26.3, 26.4, 26.6_
  - [x] 10.3 Sicherheits-Middleware implementieren
    - `app/middleware/`: `csrf.py` (Double-Submit-Cookie, Origin-Prüfung, 403), `body_limit.py` (413), `rate_limit.py` je Client und Endpunktgruppe (429); aus justUp! übernommen und angepasst
    - `security_headers.py`: durchsetzende CSP mit `script-src 'self'` ohne `unsafe-inline` und `unsafe-eval`, `style-src 'self'` nach Option A aus Design C.7 und parallel eine gleichlautende `Content-Security-Policy-Report-Only` mit Report-Endpunkt für die Prototyp-Phase; `X-Content-Type-Options`, `Referrer-Policy`, `frame-ancestors`
    - _Requirements: 25.1, 25.2, 25.3, 25.5, 25.6, 25.7, 25.8, 33.8_
  - [x] 10.4 Auth-Tests schreiben
    - `tests/auth/test_auth.py`: Sperrschwelle bei 4, 5 und 6 Versuchen und an der Fenstergrenze; sicherheitskritische Änderung ohne erfolgreiche Re-Auth wird ohne Wirkung abgewiesen und auditiert; letzter Administrator; API-Key nur einmal im Klartext
    - _Requirements: 48.12, 23.3, 23.6, 23.11, 24.5_
  - [x] 10.5 Middleware-Tests schreiben
    - `tests/middleware/test_security.py`: CSRF 403, CSP ohne `unsafe-inline` und `unsafe-eval` in `script-src` und ohne `unsafe-inline` in `style-src`, 413, 429, Sicherheitsheader auf allen Antworten
    - _Requirements: 25.1, 25.2, 25.3, 25.5, 25.6, 25.7, 25.8_

- [x] 11. DNS- und TLS-Diagnose als Operational_Action (Gate-unabhängig, netzseitig)
  - [x] 11.1 DNS- und TLS-Prüfung implementieren
    - `app/services/diagnostics.py`: MX, SPF, DKIM und DMARC als „korrekt“, „abweichend“ oder „fehlend“ mit Soll- und Ist-Wert; TLS-Gültigkeit, Ablaufdatum und Hostname für SMTP und IMAP; Zeitüberschreitung nach 10 Sekunden; Berechtigungsprüfung, Bestätigung und Audit ohne Change_Set
    - Eine zusätzliche DNS-Abhängigkeit (zum Beispiel für TXT-Abfragen) nur gepinnt und mit Begründung gegenüber der Standardbibliothek
    - _Requirements: 16.4, 16.5, 16.6, 42.10, 5.4, 5.5_
  - [x] 11.2 Unit-Tests für die Diagnose schreiben
    - `tests/services/test_diagnostics.py`: Bewertung von Soll und Ist mit gestubbten Resolvern, Zeitüberschreitung
    - _Requirements: 16.4, 16.6_

- [x] 12. Management_API `/api/v1` und Datenexport (Gate-unabhängig)
  - [x] 12.1 REST-Router für alle API-Bereiche implementieren
    - `app/api/v1/`: Endpunkte für alle Bereiche nach Anforderung 15.1, die ausschließlich den Service_Layer aufrufen; einheitliches Fehlerformat mit Code, Meldung und Korrelations-ID; 422, 403 und 409; Session- und API-Key-Auth; Kompatibilitäts-Endpunkt
    - Bereiche ohne nachgewiesenen Integrationsweg (Queue, Logs, Rspamd, Quota-Ist, Training) antworten als „nicht unterstützt“ oder simuliert mit Begründung; Simulationsfeld und Header `X-DMS-Simulated`
    - OpenAPI-Export nach `.agents/contracts/public-api/openapi-v1.json`; interaktive API-Dokumentation mit lokalen Assets und CSP-konformer Initialisierung ohne Standard-CDN oder unzulässige Inline-Skripte
    - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.6, 9.7, 13.7, 15.4, 33.3, 33.5, 42.6, 47.8, 8.3, 15.1, 15.5, 39.2_
  - [x] 12.2 Export und Import der Verwaltungsdaten implementieren
    - `app/services/export_import.py`: getrennt gekennzeichneter JSON-Export von DMS-Objekten ohne Passwörter und von Rollen/App-Einstellungen; DMS-Import ausschließlich über den Staging-Service als Change_Set mit exportierbarer Vorschau, ohne Änderung des Actual_State oder produktive SQLite-Kopie
    - Fehlende Postfach-Passwörter als offene Voraussetzung führen und Neuanlage bis zur sicheren Ergänzung sperren; bestehende Objekte aus DMS neu lesen und konfliktprüfen; Rollen/App-Einstellungen mit den regulären Berechtigungs- und Re-Auth-Regeln übernehmen
    - _Requirements: 28.5, 28.6_
  - [x] 12.3 Property-Test für Export-Import-Round-Trip schreiben
    - **Property 8: Export/Import-Round-Trip der Verwaltungsdaten**
    - **Validates: Requirements 28.6**
    - In `tests/services/test_export_import.py`: Importplan-Round-Trip ohne Laufzeit-IDs, Zeitstempel oder Geheimnisse; Import verändert DMS nicht, Neuanlage ohne Passwort bleibt gesperrt, fehlende Importberechtigung/Re-Auth verhindert die entsprechende Änderung
  - [x] 12.4 API-Tests schreiben
    - `tests/api/test_api_v1.py`: Fehlerformat, 403 ohne Berechtigung ohne Änderung, Simulationskennzeichnung, Listenanfragen mit 50 Postfächern, 5 Domains und 200 Aliasen funktional prüfen; die 500-ms-Anforderung in einem getrennten, reproduzierbaren Performance-Lauf mit dokumentierter Hardware, Last und Messmethode ohne DMS-Antwortzeit messen
    - _Requirements: 9.4, 9.5, 23.5, 33.5, 30.3_

- [x] 13. Management_Backup und Restore (Gate-unabhängig)
  - [x] 13.1 Backup_Service für Management_Backup implementieren
    - `app/services/backup.py`: SQLite-Online-Backup mit Prüfsumme und Verifikation; vor der Implementierung Verschlüsselungsverfahren und geprüfte Bibliothek samt Lizenz festlegen; Sicherungen mit Geheimnissen authentifiziert verschlüsseln, Schlüssel getrennt bereitstellen und Restore mit fehlendem/falschem Schlüssel ohne Änderung abweisen; Metadaten (DMS-Version, App-Version, Schema-Version); Restore erst nach Prüfsummen- und Kompatibilitätsprüfung, sonst Abbruch ohne Änderung; Restore-Protokoll; Bezeichnung ausschließlich als „Sicherung der Verwaltungsdaten“
    - Backup-Service und Verschlüsselungsprimitive vor Config_Manager und Apply bereitstellen; Task 8.2 bindet Management_Backup vor Execute bei Container_Recreate ein, weist den letzten verifizierten DMS_Backup im Plan aus und verlangt andernfalls eine gesonderte Risikobestätigung
    - _Requirements: 28.1, 28.2, 28.3, 28.4, 46.1, 46.2, 46.6, 46.7, 46.8, 46.9, 46.10, 46.12_
  - [x] 13.2 Recovery-Tests für Management_Backup schreiben
    - `tests/backup/test_management_backup.py`: Prüfsumme, Abbruch bei beschädigter Sicherung, fehlendem/falschem Schlüssel ohne Änderung, Restore aus Konfigurations_Snapshot über regulären Apply, Wiederherstellung nach fehlgeschlagenem Apply
    - _Requirements: 48.6, 46.11, 14.8_

- [x] 14. Dashboard-Logik: Kachel-Registry, Dashboard_Layout und Zeitreihen (Gate-unabhängig gegen simulierte Zähler)
  - [x] 14.1 Kachel-Registry, `resolve_layout` und Layout-Persistenz implementieren
    - `app/services/tiles.py`: Registry der Kacheln nach Design C.10 (`mailboxes`, `queue`, `spam-rate`, `dms-status`, `traffic-24h`, `pending-changes`, `drift`) mit Typ, Titel, Datenquelle und Standard_Layout im 12-Spalten-Raster; Kachelzustand („verfügbar“, „nicht verfügbar“ mit Begründung, „simuliert“, „Unknown“) entscheidet der Service_Layer anhand des Nachweisstatus der Capability und liefert ohne nachgewiesene Backend_Schnittstelle keinen Wert
    - `app/services/dashboard_layout.py`: reine Funktion `resolve_layout` nach Design C.11 (bekannte Version und Kachel-IDs, keine Duplikate, Grenzen für `x`, `y`, `w`, `h`, keine Überlappung, sonst Standard_Layout ohne Fehlermeldung, nur serverseitig geloggt); Speichern mit 422 bei ungültigem Layout, Zurücksetzen durch Löschen; direkte SQLite-Transaktion ohne Change_Set mit Audit, ohne Re-Auth
    - `app/api/v1/me.py`: `GET`, `PUT` und `DELETE /api/v1/me/dashboard-layout`
    - _Requirements: 50.1, 50.7, 50.8, 50.9, 50.12, 41.13, 42.12, 26.1_
  - [x] 14.2 Property-Test für den Layout-Rückfall schreiben
    - **Property 12: Ungültige Dashboard_Layouts fallen auf das Standard_Layout zurück**
    - **Validates: Requirements 48.14, 50.9**
    - In `tests/services/test_dashboard_layout.py`; Generatoren für beliebiges JSON und mutierte gültige Layouts (fremde IDs, Duplikate, negative oder überlaufende Positionen, Überlappung, falsche Typen, fremde Version)
  - [x] 14.3 Delta-Berechnung, Aggregation und Zeitreihen-Sampler implementieren
    - `app/services/metrics.py`: reine Funktion `compute_deltas` nach Design C.12 (Rücksetzung und fehlende Probe als Messlücke, nie negatives Delta, nächste Probe ohne Basis ergibt Lücke, erkannter DMS-Neustart als Lücke) und 24-h-Aggregation mit `null` für jeden unvollständigen Bucket, Teilsummen nur als ausdrücklich unvollständige Zusatzinformation; Spamquote aus denselben gültigen Intervallen für Zähler/Nenner samt Datenabdeckung
    - `app/services/metrics_sampler.py`: Hintergrundtask in der Management_App mit konfigurierbarem Intervall und Aufbewahrungsdauer; je Kennzahl nur aktiv bei nachgewiesener Capability, in der ersten Implementierungsstufe nur gegen die simulierten Zähler mit Quelle `simulated`; periodische Bereinigung in einer Transaktion; Log-Zählung verwirft Adressen und Inhalte vor dem Schreiben
    - `app/api/v1/metrics.py`: `GET /api/v1/metrics/timeseries?metric=…&range=24h` als JSON mit Zeitstempel, Wert, Lückenkennzeichnung und Simulationsfeld
    - _Requirements: 51.1, 51.2, 51.3, 51.4, 51.5, 51.7, 51.8, 51.9, 51.11, 41.13, 13.8_
  - [x] 14.4 Property-Test für Delta-Berechnung und Messlücken schreiben
    - **Property 11: Delta-Berechnung ohne negative Werte, Rücksetzung als Messlücke**
    - **Validates: Requirements 48.13, 51.3, 51.4, 51.5, 51.6**
    - In `tests/services/test_metrics.py`; Generatoren für monotone Zählerfolgen mit eingestreuten Rücksetzungen und `None`-Proben
  - [x] 14.5 Unit-Tests für den Sampler schreiben
    - `tests/services/test_metrics_sampler.py`: ohne nachgewiesene Capability wird nichts geschrieben; Bereinigung an der Altersgrenze; JSON-Format mit Lückenkennzeichnung
    - _Requirements: 51.1, 51.2, 51.9_
  - [x] 14.6 API-Tests für das Dashboard_Layout schreiben
    - `tests/api/test_dashboard_api.py`: Speichern und Zurücksetzen als Direkttransaktion mit Audit-Eintrag, 422 bei ungültigem Layout, Kachelzustand „nicht verfügbar“ ohne Wert bei nicht nachgewiesener Capability
    - _Requirements: 50.7, 50.8, 50.12, 51.8_

- [x] 15. Web_GUI, Designsystem und navigierbarer Prototyp (Gate-unabhängig, simulierte Funktionen gekennzeichnet)
  - [x] 15.1 Designsystem und Basislayout implementieren
    - `app/static/css/tokens.css` und Komponenten-CSS: Stalwart-orientierte Farbtokens, separat lizenzgeprüfte Typografie nach Design, Abstände, Light- und Dark-Mode mit gespeicherter Auswahl, Kontrast von mindestens 4,5:1, sichtbarer Fokus
    - `app/templates/layout/`: Stalwart-orientierte Sidebar, Topbar, Navigation, Seitenlayout, Statusindikatoren, Pending-Changes-Hinweis und Benachrichtigungen; Informationsarchitektur und Interaktionen nach DMS-Aufgaben gestalten, ohne Stalwart-Features oder Pixelgleichheit als Abnahmekriterium; Produktname „DMS Manager“
    - Gemeinsame Jinja2-Makros für Tabelle, Formular, Modal, Statusbadge (einschließlich simuliert, nicht unterstützt, Unknown, Not_Observable, Konzeptvorschau), Diagramm und Diff; Autoescaping; keine Inline-Skripte, keine `style`-Attribute und keine `<style>`-Blöcke
    - _Requirements: 6.1, 6.2, 25.3, 25.4, 25.8, 31.1, 31.2, 31.3, 31.5, 31.6, 31.7, 31.8, 49.1, 49.6, 32.15, 50.14, 51.12_
  - [x] 15.2 Live-Updates implementieren
    - SSE-Endpunkt nach justUp!-Vorbild (`app/api/events.py`) und gemeinsames Modul `app/static/js/live.js` für Fragmente und Diagramme: ausschließlich SSE ohne automatisches Polling im Browser, Pause bei unsichtbarem Tab, sichtbarer Unterbrechungsstatus, Reconnect mit zunehmendem Abstand bis höchstens 60 Sekunden, genau eine Synchronisation nach dem Wiederaufbau
    - _Requirements: 22.3, 22.4, 22.5, 50.5_
  - [x] 15.3 Verwaltungsansichten implementieren
    - `app/web/views/`: Domains, Postfächer, Aliase, Antispam, Mail-Queue, Logs, System mit „System → Services“ als Konzeptvorschau, Administration; HTMX-Teilaktualisierungen über dieselben Service_Layer-Funktionen wie die API; Bedienelemente ohne Berechtigung ausgeblendet oder deaktiviert; vorgemerkte Änderungen gekennzeichnet und Pending-Changes-Hinweis aktualisiert
    - Bestätigungsdialoge beim Entfernen eines Postfachs (Adresse, Maildaten) und beim Löschen aus der Queue (Anzahl); Antispam „nicht verfügbar: Rspamd deaktiviert“; nicht unterstützte Funktionen mit Begründung
    - _Requirements: 32.2, 32.3, 32.4, 32.5, 32.6, 32.7, 32.8, 32.9, 32.10, 32.11, 32.13, 33.2, 33.4, 33.10, 40.10, 40.12, 13.6, 17.8, 19.5, 20.4, 8.3_
  - [x] 15.4 Dashboard-Ansicht mit Kacheln, Diagrammen und Anordnung implementieren
    - `app/templates/components/tile.html` und `app/static/css/tiles.css`: Kacheln und Karten im Stalwart-inspirierten Stil mit Bootstrap Grid und Card, ausschließlich für Dashboard_Kacheln und Karten; Statusbadge je Kachelzustand und Simulationsmarkierung
    - Kennzahl_Kacheln ohne Chart.js über `GET /ui/dashboard/tiles/{tile_id}` per HTMX, ausgelöst nur durch Server-Sent Events (`dms-dashboard-changed`, `dms-live-sync`), ohne Timer; Pending Changes mit Hinweis „warten auf Prüfung und Apply“ und Link zur Ansicht Changes; Configuration Drift mit Link zum Abschnitt Abweichungen der Ansicht Changes
    - `app/static/js/dashboard-charts.js`: Chart.js-Instanz einmalig aus `data-*`-Attributen, Canvas außerhalb jedes `hx-target`, Aktualisierung über die Zeitreihen-API mit `chart.update()`, Lücken als `null` mit `spanGaps: false`, Taktung über `live.js`
    - `app/static/js/dashboard-layout.js`: GridStack optional; ohne GridStack voll bedienbares Standard_Layout; Speichern nach `change`, „Layout zurücksetzen“; Größe und Position nur durch Ziehen und Größenändern im Bearbeitungsmodus; Dialog „Edit widgets“ nur mit „Add“/„Remove“ je Kachel (per Tastatur bedienbar) und „Close“, ohne Tastatursteuerung für Breite, Höhe oder Verschieben (bekannte, akzeptierte Abweichung von WCAG 2.2 SC 2.5.7 und SC 2.1.1, siehe Anforderung 50.10)
    - _Requirements: 6.4, 6.7, 6.8, 31.9, 32.1, 32.14, 50.1, 50.2, 50.3, 50.4, 50.5, 50.6, 50.7, 50.8, 50.10, 50.11, 50.12, 51.6, 51.8_
  - [x] 15.5 Ansicht Changes implementieren
    - Änderungsliste: eigene Operationen mit Titel, bisherigem und neuem Wert, Hinweisen, „Edit“, „Remove“, „Remove all“; fremde Change_Sets getrennt und ohne Bearbeitung; Ausgangszustand mit Vorschau, solange keiner gespeichert ist
    - Prüfung: „Review and apply“ führt die Preflight_Validation aus; Plan mit Komponenten, Unterbrechung, Neuerstellung, Management_Backup, technischen Details, Aufteilung „Apply in two steps“ bei gemischten Klassen, Hinweis zur globalen Lerndatenbank beim Aktivieren des Auto-Learning, Risikokennzeichnung ohne DMS_Backup; Bestätigung erst nach vollständig angezeigtem Plan (Ausnahme nach 49.12: ein Plan ohne Entscheidung wird von „Review and apply“ selbst angewendet, ohne zweite Apply-Schaltfläche)
    - Ergebnisse: Fortschritt, Ergebnis je Änderung, Teilfehler, Verifikation, „Check again“, „Update to the latest state“, AwaitingExternalApply mit Export und Hinweis „noch nicht wirksam“, Historie
    - Abweichungen: Desired-Wert, Actual-Wert, Prüfzeitpunkt, Ursache, Restore, Keep, Adopt
    - _Requirements: 49.1, 49.2, 49.3, 49.4, 49.5, 49.7, 49.8, 49.9, 49.10, 49.11, 49.12, 32.12, 32.13, 19.8, 46.9_
  - [x] 15.6 Demodaten und Startbefehle des Prototyps implementieren
    - `app/db/seed.py`: bei leerer Datenbank mindestens 3 Domains, 50 Postfächer und 20 Aliase sowie simulierte Zeitreihen der letzten 24 Stunden mit Quelle `simulated`; dokumentierter lokaler Startbefehl und `docker/docker-compose.prototype.yml` mit simuliertem Adapter; Sicherheitsmiddleware auch im Demobetrieb aktiv; Ablauf Vormerken, Review, Apply, Drift und Reconciliation navigierbar
    - _Requirements: 33.1, 33.7, 33.8, 33.9, 50.11_
  - [x] 15.7 Playwright-Browsertests schreiben
    - `tests/layout/`: Gesamte Oberfläche gegen Stalwart-Designsystem und DMS-Aufgaben prüfen: Navigation, Tabellen, Formulare, Dialoge, Statusanzeigen und responsive Ansichten; Breiten 360–1920 px ohne horizontales Scrollen, Light- und Dark-Mode, Tastaturfokus, Pending-Changes-Hinweis, Ablauf in der Ansicht Changes (Vormerken, Prüfung, Apply, Ergebnisse, Abweichungen), Simulationsbadges
    - Dashboard: Standard_Layout ohne GridStack bedienbar, Kennzahl-Fragment-Update per HTMX, Diagramm-Update behält dasselbe Canvas-Element, Lücken als Unterbrechung, Dialog „Edit widgets“ nur mit Add/Remove und Close (Add/Remove per Tastatur bedienbar), keine CSP-Verletzungen im Report-Only-Lauf mit Chart.js und GridStack
    - Ausführung über `tools/run-limited.sh`, Warten nur über `expect.poll` oder `waitForFunction` auf Zustandssignale
    - _Requirements: 31.4, 31.6, 31.7, 49.1, 49.6, 49.7, 33.4, 50.4, 50.6, 50.10, 50.11, 51.6, 25.8, 33.11_
  - [x] 15.8 Node-Tests für die Live-Update-Logik schreiben
    - `tests/js/live.test.mjs` mit `node --test`: Backoff bis 60 Sekunden, Pause bei unsichtbarem Tab, genau eine Synchronisation nach dem Wiederaufbau, kein Timer und kein Polling-Intervall
    - _Requirements: 22.3, 22.4, 22.5, 50.5_

- [x] 16. Container-Image, Compose_Stack und CI (Gate-unabhängig)
  - [x] 16.1 Dockerfile und Compose_Stack anlegen
    - `docker/Dockerfile`: Multi-Stage, Runtime auf gepinntem Python-3.14-slim, wheel-only, ohne Build-Werkzeuge und ohne Node, nicht privilegierter Benutzer
    - `docker/docker-compose.yml`: offizielles DMS-Image ohne Build-Stufe; Volumes für SQLite, Sicherungen und nachgewiesenes eingeschränktes Config-Mount-Modell aus Task 1; Healthchecks; `init`; `stop_grace_period`; `cap_drop: ALL` und `no-new-privileges` für den Management_Container; kein Docker-Socket; internes Management-Netz zwischen den Containern; am Manager nur HTTP(S), am DMS separat die benötigten SMTP-/Submission-/IMAP-Ports und ein Netzpfad für ausgehende Zustellung/DNS; Controller unveröffentlicht; Rspamd-Backend nur im DMS_Container; Funktionsprofil-Variablen ausdrücklich gesetzt mit dem Hinweis „nicht verifiziert bis Gate“
    - _Requirements: 34.1, 34.2, 34.4, 34.5, 34.6, 34.7, 34.8, 3.1, 3.5, 3.6, 3.8, 4.3, 30.4, 40.1, 40.3, 40.7, 7.2, 5.2_
  - [x] 16.2 GitHub-Actions-Workflows anlegen
    - `ci.yml`: Ruff Lint und Format, pytest unter Python 3.14, `node --test`, ESLint, Stylelint, Playwright, `tools/check_contracts.py`; `security.yml`: Scans für Python, Node-Dev-Abhängigkeiten und Image; `docker-build.yml`: Multi-Arch amd64 und arm64; jeder Fehlschlag markiert den Lauf als fehlgeschlagen
    - `tools/list_licenses.py` (Standardbibliothek `importlib.metadata`) als CI-Schritt, der die Lizenz jeder Laufzeitabhängigkeit auflistet
    - DMS-Integrationsjobs und getrennte Restore-Jobs für DMS_Backup als deaktivierte Platzhalter, die erst nach dem Gate aktiviert werden
    - _Requirements: 35.1, 35.2, 35.3, 35.5, 35.6, 34.3, 10.6, 10.7, 10.8, 10.9, 2.5, 46.11_
  - [x] 16.3 Tests für Compose-Richtlinien schreiben
    - `tests/deploy/test_compose_policy.py`: kein `docker.sock`, kein `privileged`, `cap_drop: ALL`, `no-new-privileges`, DMS-Image offiziell und ohne `build`, `cap_drop: ALL` und `no-new-privileges` am Manager; am Manager ausschließlich HTTP(S), erforderliche Mailports ausschließlich am DMS, kein veröffentlichter Controller, DMS mit ausgehendem Netzpfad; nicht mehr als zwei Container
    - _Requirements: 3.1, 3.5, 3.6, 34.6, 34.8, 30.4_

- [x] 17. Checkpoint: Gate-unabhängige Basis
  - Betroffene Tests über `tools/run-limited.sh pytest -n auto` und die betroffenen Playwright-Specs ausführen; `tools/check_contracts.py` muss grün sein.

- [x] 19. Realer DMS_Adapter für nachgewiesene Operationen (abhängig vom Gate-Checkpoint 18)
  - [x] 19.1 Versionsspezifischen Adapter `DmsAdapterV17` implementieren
    - `app/adapters/v17.py`: nur die im Gate nachgewiesenen Operationen (Version, Dienste und Capabilities, Postfach, Passwort SHA512-CRYPT, Alias, Quota-Soll, Konfigurationsänderung, Rücklesen, Erkennung externer Änderungen) über Config_Manager und geteiltes Volume; Übersetzung mit den im Gate verifizierten Variablennamen und Defaults; alles andere als Unsupported
    - Capability_Matrix mit den verifizierten Werten aus `gate-result-*.json` aktualisieren
    - _Requirements: 39.7, 39.8, 39.14, 40.3, 40.6, 40.9, 13.3, 17.5, 3.3, 3.9, 22.1_
  - [x] 19.2 Adapterauswahl verdrahten
    - Adapter nach erkannter Version wählen; Simulationsmarkierung für real angebundene Funktionen und Kacheln (zum Beispiel `mailboxes`, `dms-status`) entfernen; nicht nachgewiesene Funktionen bleiben als simuliert oder nicht unterstützt gekennzeichnet; DMS-Integrationsjobs in der CI aktivieren
    - _Requirements: 8.6, 33.6, 47.8, 50.12, 29.5, 35.4_
  - [x] 19.3 Contract- und Integrationstests gegen das offizielle Image schreiben
    - `tests/integration/test_dms_adapter.py`, parametrisiert über die unterstützten Versionen und ausgeführt über `tools/run-limited.sh`: Zuordnungen, deklarierte Capabilities, Validierung, Fehlerverhalten, Ausführung der dokumentierten Backend-Operationen, richtige Zuordnung von Version zu Adapter
    - _Requirements: 39.15, 48.1, 29.5, 35.4_
  - [x] 19.4 Property 2 auf den realen Adapter ausweiten
    - **Property 2: Canonical-Model Übersetzungs-Round-Trip je DMS-Version**
    - **Validates: Requirements 39.9**
    - Bestehenden Test in `tests/adapters/test_adapter_contract.py` um `DmsAdapterV17` erweitern; kein neues Testmodul

- [x] 20. Reale Verifikation von Deployment_Export und Drift (abhängig vom Gate-Checkpoint 18)
  - [x] 20.1 Running_Configuration-Verifikation und Drift gegen den realen DMS anbinden
    - Für AwaitingExternalApply die Running_Configuration über die im Gate nachgewiesenen Beobachtungswege prüfen; was nicht beobachtbar ist, bleibt Not_Observable und schließt das Change_Set nicht ab
    - Drift-Erkennung auf das geteilte Volume und die Dienstproben umstellen; externe Neuerstellung des Containers erkennen
    - _Requirements: 45.4, 45.5, 45.6, 45.11, 44.2, 44.5, 41.6, 13.8_
  - [x] 20.2 Integrationstests für Deployment_Export und Drift schreiben
    - In `tests/integration/test_dms_adapter.py`: angewendeter Export führt erst nach Verifikation zu „erfolgreich angewendet“; manuelle Dateiänderung wird als Drift erkannt
    - _Requirements: 48.5, 48.9, 48.2_

- [x] 21. DMS_Backup (abhängig vom Gate-Checkpoint 18)
  - [x] 21.1 DMS_Backup im Umfang des Gate-Ergebnisses implementieren
    - `app/services/dms_backup.py`: nur Datenarten mit nachgewiesenem zulässigem Zugriff mit Prüfsumme, Konsistenzverfahren und Versionsmetadaten sichern; Geheimnisse authentifiziert verschlüsseln, Schlüsselaufbewahrung und Restore nach 46.12 abdecken; nicht erreichbare Datenarten (Maildaten, Rspamd-Lerndaten, `mail-state`, soweit nicht nachgewiesen) in API und GUI als „nicht gesichert“ mit Verweis auf ein vom Betreiber auszuführendes Verfahren ausweisen
    - Wiederherstellung der gesicherten Datenarten mit Prüfsummen-, Versions- und Entschlüsselungsprüfung implementieren; nicht gesicherte Bestandteile im Restore-Ergebnis ausweisen, ohne einen vollständigen Mailserver-Restore zu behaupten; getrennten Restore-Job in der CI aktivieren
    - App-Sicherungsumfang und vollständige Wiederherstellungsabdeckung getrennt in API, GUI und Manifest führen; Betreiberverfahren je ausgelassener Datenart mit Testnachweis verknüpfen, andernfalls Abdeckung als teilweise/nicht verifiziert ausweisen
    - _Requirements: 46.1, 46.3, 46.4, 46.5, 46.6, 46.7, 46.11, 46.12, 46.13, 28.1, 28.2, 28.3, 28.4_
  - [x] 21.2 Recovery-Tests für DMS_Backup schreiben
    - `tests/backup/test_dms_backup.py`: Prüfsumme, Abbruch bei Inkompatibilität, Kennzeichnung nicht gesicherter Datenarten, keine vollständige Wiederherstellungsabdeckung ohne getestete Betreiberverfahren, verschlüsselter Restore mit richtigem/falschem/fehlendem Schlüssel
    - _Requirements: 46.11, 48.6_

- [ ] 22. Folge-Tasks für nicht nachgewiesene Integrationswege (abhängig vom Gate-Checkpoint 18, nach Gate-Ergebnis konkretisieren)
  - [x] 22.1 Rspamd-Controller-API nach Gate-Ergebnis konkretisieren
    - Wenn Testfall 7 Erreichbarkeit und Authentifizierung nachweist: Implementierungstasks für Statistik, Listen, Scores, Filterregeln, manuelles Training (mit „bereits trainiert“) sowie die Sampler-Quelle `rspamd` für `spam.scanned` und `spam.rejected_or_junk` (Kachel „Spamquote“) in dieser Taskliste ergänzen. Sonst Antispam-Funktionen und die Kachel als nicht unterstützt beziehungsweise „nicht verfügbar“ mit Begründung belassen
    - _Requirements: 19.1, 19.2, 19.3, 19.4, 19.6, 19.10, 12.4, 47.7, 51.1, 51.8, 51.10_
    - Stand S6b (2026-11-28, umgesetzt): Gate-Op 7 mit `GATE_ENABLE_RSPAMD=1` erfolgreich (Statistik, 401 ohne/falsches Passwort, Port nicht veröffentlicht). Umgesetzt: V17-Handler `read-spam-statistics` (`app/adapters/v17_sources.py`), Sampler-Quelle `rspamd` für `spam.scanned` und `spam.rejected_or_junk`, Kachel „Spamquote“, Capability-Matrix `spam_statistics`. Das Controller-Passwort kommt aus einer Datei (`DMS_MANAGER_RSPAMD_PASSWORD_FILE`), nicht aus Compose. Offen als Folge-Tasks: 22.1a Listen (White-/Blacklist), 22.1b Scores/Schwellen, 22.1c Filterregeln, 22.1d manuelles Training mit „bereits trainiert“, 22.1e getrennter lesender Controller-Zugang; jeweils erst mit eigenem Gate-Nachweis, bis dahin „nicht unterstützt“.
  - [ ] 22.2 Logzugriff nach Gate-Ergebnis konkretisieren
    - Je nachgewiesener Logkategorie Tasks für Filter, Paginierung bis 500 Einträge, Maskierung von Geheimnissen und HTML sowie die Sampler-Quelle `log` für `mail.inbound` und `mail.outbound` (Kachel „Mailverkehr – letzte 24 Stunden“) ergänzen; nicht erreichbare Kategorien als Einschränkung kennzeichnen
    - Zugriff und Schreib-/Leseumfang je Logkategorie separat nachweisen; eine erreichbare Kategorie darf andere Kategorien nicht freigeben
    - _Requirements: 21.1, 21.2, 21.3, 21.4, 21.5, 21.6, 47.7, 51.1, 51.7, 51.8, 51.10_
    - Stand S6b (2026-11-28, nicht abgehakt): Handler `read-logs` (Filter, 500, Maskierung über `DmsViewService.logs`), Log-Volume ro im Compose und Sampler-Quelle `log` sind umgesetzt, aber `mail.log` ist nach DMS-Neustart und nach Rotation `root:root 0640` und für den Manager nicht lesbar (Gate-Fälle `after-restart`, `after-rotation`). Capability `log_access` bleibt „nicht verifiziert“, Kachel „Mailverkehr“ „nicht verfügbar“. Offen: Dateimodus im DMS ändern (nicht ohne Eingriff in DMS möglich) oder Gruppe root für den Manager ablehnen; erst danach abhaken.
    - Stand S6 (frühere Notiz): `mail.log` im geteilten Volume nur vor dem ersten DMS-Neustart lesbar nachgewiesen; Dienstschicht (Filter, 500, Maskierung) vorhanden, Handler `read-logs`, Volume-Mount und Sampler-Quelle `log` fehlen bis der Betreiberschritt (Lesbarkeit nach Neustart/Rotation) belegt ist. `spam`, `clamav`, Docker-Logs eingeschränkt. Verfahren: `docs/development/integration-paths.md`.
  - [x] 22.3 Mail Queue nach Gate-Ergebnis konkretisieren
    - Nur bei nachgewiesenem, eng begrenztem Ausführungskanal ohne Socket Tasks für Anzeige, Queue-Aktionen und die Kachel „Mail Queue“ ergänzen; sonst als „nicht umsetzbar im Zielbild“ kennzeichnen und die Kachel als „nicht verfügbar“ belassen
    - _Requirements: 20.1, 20.2, 20.3, 15.3, 47.7, 50.12_
    - Stand S6: als „nicht umsetzbar im Zielbild“ gekennzeichnet (`docs/development/integration-paths.md`), Kachel „nicht verfügbar“, Vertrag unverändert.
  - [x] 22.4 Tatsächlichen Quota-Verbrauch nach Gate-Ergebnis konkretisieren
    - Nur bei nachgewiesenem Weg (zum Beispiel IMAP `GETQUOTAROOT` aus Testfall 6) Tasks ergänzen; sonst Speicherverbrauch als Not_Observable ausweisen
    - _Requirements: 17.6, 47.7_
    - Stand S6: Verbrauch als Not_Observable ausgewiesen (GETQUOTAROOT braucht das Postfachpasswort, `doveadm` nicht erreichbar, Mail-Volume nicht eingehängt).
    - Entscheidung 2026-11-28 (Anforderung 12.12, 52.27): Umsetzung über Dovecot-Master-Account und IMAP `GETQUOTAROOT` (Backend: `app/services/quota_usage.py`, `app/adapters/imap_quota.py`, `app/provisioning/master.py`, Volume `manager-secrets`). Nachweis: Integrationstest `tests/integration/test_quota_usage_imap.py` grün gegen DMS 17.0.0 (2 passed, temporäre Volumes). Offen: Bestandsinstallationen brauchen den Betreiberschritt (`docs/first-start.md`).
  - [ ] 22.5 Container_Recreate-Mechanismus nach Gate-Ergebnis konkretisieren
    - Nur bei nachgewiesenem, eng begrenztem Mechanismus und ausdrücklicher Freigabe des Projektverantwortlichen Tasks ergänzen; bis dahin bleibt der Deployment_Export aus Task 8.3 der v1-Weg
    - _Requirements: 45.7, 45.8, 45.12_
    - Stand S6 (nicht abgehakt): kein Mechanismus nachgewiesen, Freigabe des Projektverantwortlichen steht aus; Deployment_Export bleibt der v1-Weg (`docs/development/integration-paths.md`).
  - [ ] 22.6 DKIM-Erzeugung nach Gate-Ergebnis konkretisieren
    - Erzeugungs- und Ablageweg des DKIM-Schlüssels gegen die verifizierte DMS-Version und Rspamd klären; danach Tasks für die Freigegebene_Operation und die DNS-Ausgabe ohne privaten Schlüssel ergänzen
    - _Requirements: 16.3, 27.1, 27.4_
    - Stand S6 (2026-11-28, Entscheidung b, nicht abgehakt): Ablageort und Format der DKIM-Schlüssel in DMS 17.0.0 nicht geprüft; `setup config dkim` in M2b nicht erreichbar. Offen: Host-Erzeugung und Ablageort belegen. Verfahren: `docs/development/integration-paths.md`.

- [x] 24. Architektur-, Betriebs- und Abnahmeartefakte fertigstellen
  - [x] 24.1 Architektur und Verträge dokumentieren
    - Bestandsaufnahme aus Task 0 und ADR aus Task 18 verlinken; API-/Adapterkonzept, Zustandsmodell, Mehrbenutzer-Change_Sets und Hashverfahren dokumentieren; Sicherheitsanforderungen den Komponenten und Tests zuordnen
    - API-Konzept vor dem Designsystem abschließen; Status jeder DMS-Anbindung und Capability-Matrix mit versionsgebundenen Quellen führen
    - _Requirements: 1.5, 4.1, 4.2, 4.6, 12.1, 15.2, 35.9, 36.1, 36.2, 38.4, 38.5, 38.6, 42.9, 43.17, 43.20, 3.4, 4.4, 7.3, 7.4, 7.6, 12.8, 29.1, 41.4, 41.5, 41.9, 48.8_
  - [x] 24.2 Restore- und Updateverfahren dokumentieren
    - Getrennte, ausführbare Verfahren für Management- und DMS-Backup/Restore, Konsistenz, Verschlüsselung und getrennte Schlüsselaufbewahrung; Update mit Backup und Kompatibilitätsprüfung sowie Einschränkungen und Rückweg beschreiben
    - _Requirements: 28.7, 29.4, 29.6, 46.4, 46.5, 46.12_
  - [x] 24.3 Roadmap und Risiken abnehmen
    - Integrationsnachweis, MVP und Erweiterungen mit Priorität, Abhängigkeit, Risiko und Abnahmekriterium; Eintrittswahrscheinlichkeit/Auswirkung/Gegenmaßnahme je Risiko; nicht nachgewiesene Funktionen offen lassen
    - Optionales GridStack nicht zur Voraussetzung für die Abnahme des Standard-Dashboards machen; keine zusätzlichen Stalwart-Funktionen aus der visuellen Referenz ableiten
    - _Requirements: 37.1, 37.2, 37.3, 37.4, 37.5, 37.6, 37.7, 31.10, 19.9_
  - [x] 24.4 Ergebnisindex und Phasenprotokoll vervollständigen
    - Alle Artefakte aus Anforderung 38 mit Ablageort, Nachweisstatus und Testergebnis verlinken; Prototyp-Abnahme und spätere MVP-Freigabe getrennt ausweisen
    - _Requirements: 36.2, 38.1, 38.2, 38.3_

- [ ] 25. Automatisierte DMS-Erstbereitstellung (Anforderung 52; Gate-unabhängig, öffnet kein DMS-Schreiben der Management_App)
  - [x] 25.1 Spec und Architektur ergänzen
    - Anforderung 52, Abschnitt „Automatisierte DMS-Erstbereitstellung“ im Design, Präzisierung von 4.4 und 41.14
    - _Requirements: 52.1, 52.4, 52.22, 3.5, 4.4, 41.14_
  - [x] 25.2 Provisioning-Befehl `app/provisioning` mit Eingabeprüfung, Zustandsautomat, Zertifikatserzeugung und Credential-Lebenszyklus
    - _Requirements: 52.7 bis 52.20_
  - [x] 25.3 Compose-Integration (`docker/docker-compose.yml`, `docker/docker-compose-dev.yml`)
    - _Requirements: 52.2, 52.5, 52.6, 52.11, 52.21_
  - [x] 25.4 Tests: `tests/provisioning`, Erweiterung von `tests/deploy/test_compose_policy.py`, Integrationstest `tools/provisioning-integration/run.sh`
    - _Requirements: 52.24_
  - [x] 25.5 GUI-Statusanzeige (Marker lesen, vier Zustände nach 52.23)
    - _Requirements: 52.23_
  - [x] 25.6 Anwenderdokumentation `docs/first-start.md`
    - _Requirements: 52.25_
  - [x] 25.8 Erststart-Rechte: `python -m app.provisioning prepare` (Job mit `cap_add: [CHOWN]`, Manager unverändert `cap_drop: ALL`), Compose ohne Profil, Startmeldung des Managers, Tests `tests/provisioning/test_prepare.py`, `tests/deploy`, `tests/test_main_storage_check.py`, Doku `docs/first-start.md`
    - _Requirements: 52.26, 4.4, 34.6_
  - [ ] 25.7 Lauf des Jobs aus dem gebauten Management-Image im Compose_Stack (`docker compose up -d --build`, benötigt `RELEASE_TOKEN`) und Eintrag in `docs/development/results.md`
    - _Requirements: 52.2, 52.21_
- [ ] 23. Abschluss-Checkpoint
  - Alle betroffenen Tests über `tools/run-limited.sh` ausführen; `tools/check_contracts.py` und die DMS-Integrationsjobs müssen grün sein.

## Notes

- Alle aufgeführten Abnahme- und Sicherheitstests sind Pflicht. Zusätzliche Testvarianten dürfen erst nach Zuordnung zu einer nicht verpflichtenden Zusatzabdeckung als optional bezeichnet werden.
- Ausführungsreihenfolge: Bestandsaufnahme und Gate-Voraussetzungen (0), Gate-Prototyp (1), Gate-Auswertung (18); Tasks 2–17 dürfen mit Simulation, temporären Verzeichnissen und netzseitigen Proben fortfahren. Reale DMS-Anbindung und Gate-abhängige Funktionen in Tasks 19–22 beginnen erst nach bestandenem Gate und jeweils positivem Capability-Nachweis.
- Die Tasks 22.x planen bewusst keine vollständige Implementierung: Ihr Ergebnis sind ergänzte Tasks oder eine begründete Kennzeichnung als nicht unterstützt.
- Dashboard und Zeitreihen werden zunächst gegen simulierte Zähler geprüft; reale Quellen benötigen je Kennzahl einen Nachweis. Stalwart bestimmt die visuelle Richtung, justUp! die Technik; Funktionen und Informationsarchitektur bleiben DMS-spezifisch.
- Durch Tasks 0, 18 und 24 verbindlich abgedeckte Dokumentationsarbeit: Bestandsaufnahme (Anforderung 1), Lizenzbewertung und Freigaben (2.1–2.4), Container-Vergleich und ADR-Text (4.1, 4.2, 4.6), textliche Integrationsbewertung (12, soweit der Gate-Report sie nicht maschinenlesbar liefert), Restore- und Updateverfahren (28.7, 29.4, 29.6), Teststrategie-Text (35.9), Phasenprotokoll (36.1, 36.2), Roadmap (37) und Ergebnisverzeichnis (38). Diese Artefakte gehören zur Abnahme und dürfen nicht außerhalb der Taskliste offen bleiben.
- Die Wahl zwischen gemeinsamem und parallelem Change_Set-Modell (42.9) und das Passwortverfahren (Ziel-Hash, 43.20) setzt Task 7.1 um; die Begründung gehört in die Architekturdokumentation.

## Requirement-to-Task-Matrix

Die Matrix zeigt Planabdeckung. Die Zuordnung einzelner Kriterien steht an den Tasks in `Requirements` beziehungsweise `Validates`; sie belegt weder Implementierung noch ausgeführte Tests. Nicht nachgewiesene Capabilities bleiben offen.

| Akzeptanzkriterien | Fachlicher Vertrag | Zugeordnete Tasks |
|---|---|---|
| 1.1–1.6 | Technische Bestandsaufnahme der Referenzprojekte | 0.1, 24.1 |
| 2.1–2.6 | Lizenzprüfung und Codeübernahme | 0.1, 0.2, 16.2 |
| 3.1–3.9 | Unverändertes DMS und ausgeschlossene Integrationsmuster | 1.1, 1.2, 1.4, 16.1, 16.3, 19.1, 24.1 |
| 4.1–4.7 | Begründete Container-Architektur | 1.1, 1.8, 16.1, 18, 24.1 |
| 5.1–5.6 | Backend-Technologiestack | 0.2, 2.1, 11.1, 16.1 |
| 6.1–6.8 | Frontend-Technologiestack | 2.3, 2.4, 15.1, 15.4 |
| 7.1–7.6 | Ausgeschlossene Technologien und Stack-Abweichungen | 0.3, 2.2, 2.3, 16.1, 24.1 |
| 8.1–8.6 | Schichtenarchitektur der Management_App | 2.1, 5.3, 6.1, 7.1, 12.1, 15.3, 19.2 |
| 9.1–9.7 | Versionierte REST-API mit OpenAPI | 3.5, 10.1, 12.1, 12.4 |
| 10.1–10.9 | Ablage der Vertragsartefakte | 3.1, 3.2, 3.3, 3.5, 3.6, 16.2 |
| 11.1–11.10 | DMS_Adapter mit freigegebenen Operationen | 1.2, 3.3, 6.1, 6.2, 6.4 |
| 12.1–12.11 | Bewertung der Integrationswege und geteilten Volumes | 1.1, 1.2, 1.4, 1.6, 1.7, 1.8, 22.1, 24.1 |
| 13.1–13.9 | Capability-Erkennung und Kompatibilitätsmatrix | 1.3, 3.4, 6.3, 6.6, 12.1, 14.3, 15.3, 19.1, 20.1 |
| 14.1–14.13 | Konfigurationsdateien mit Validierung und Wiederherstellung | 1.8, 5.1, 5.2, 5.3, 5.4, 8.2, 13.2 |
| 15.1–15.5 | Zuordnung der API-Bereiche zu Backend-Schnittstellen | 12.1, 22.3, 24.1 |
| 16.1–16.7 | Domainverwaltung und DNS-Diagnose | 7.2, 11.1, 11.2, 22.6 |
| 17.1–17.8 | Postfachverwaltung und Quotas | 0.2, 1.4, 7.2, 7.4, 15.3, 19.1, 22.4; 17.8 offen: Löschen oder Erhalt der Maildaten ist nicht verifiziert |
| 18.1–18.5 | Aliase und Weiterleitungen | 1.4, 7.2, 7.4 |
| 19.1–19.10 | Antispam, Rspamd und Learning | 1.6, 3.2, 15.3, 15.5, 22.1, 24.3 |
| 20.1–20.4 | Mail Queue | 15.3, 22.3 |
| 21.1–21.6 | Logs | 1.6, 22.2 |
| 22.1–22.5 | Monitoring, Systemstatus und Live-Updates | 2.1, 2.4, 15.2, 15.8, 19.1 |
| 23.1–23.11 | App-Benutzer, Rollen und API-Keys | 10.1, 10.4, 12.4 |
| 24.1–24.6 | Authentifizierung, Sessions und Brute-Force-Schutz | 10.1, 10.4 |
| 25.1–25.8 | Web-Sicherheit | 10.3, 10.5, 15.1, 15.7 |
| 26.1–26.6 | Audit-Logging | 4.2, 4.3, 7.1, 8.2, 10.2, 14.1 |
| 27.1–27.5 | Umgang mit Geheimnissen | 2.1, 2.4, 5.3, 5.4, 7.1, 7.5, 22.6 |
| 28.1–28.7 | Backup-Mechanik, Restore und Export | 12.2, 12.3, 13.1, 21.1, 24.2 |
| 29.1–29.7 | Updatefähigkeit und Kompatibilitätsprüfung | 6.7, 19.2, 19.3, 24.1, 24.2 |
| 30.1–30.4 | Unabhängigkeit und Ressourcenrahmen | 2.1, 12.4, 16.1, 16.3 |
| 31.1–31.10 | Layout und Designsystem der Web_GUI | 15.1, 15.4, 15.7, 24.3 |
| 32.1–32.15 | Verwaltungsansichten der Web_GUI | 15.1, 15.3, 15.4, 15.5 |
| 33.1–33.11 | Interaktiver Prototyp | 6.2, 10.3, 12.1, 12.4, 15.3, 15.6, 15.7, 19.2 |
| 34.1–34.8 | Container-Image und Deployment | 1.1, 8.2, 16.1, 16.2, 16.3 |
| 35.1–35.9 | Qualitätssicherung und CI | 0.3, 2.2, 2.5, 16.2, 19.2, 19.3, 24.1 |
| 36.1–36.4 | Arbeitsprozess und Phasen | 3.1, 18, 24.1, 24.4 |
| 37.1–37.7 | Priorisierte Roadmap | 18, 24.3 |
| 38.1–38.6 | Vollständigkeit der Ergebnisartefakte | 24.1, 24.4 |
| 39.1–39.15 | Contract-First-API und DMS-Adapter-Abstraktion | 3.1, 3.2, 3.3, 3.6, 6.2, 6.5, 7.1, 12.1, 19.1, 19.3, 19.4 |
| 40.1–40.12 | DMS-Dienstkonfiguration und Funktionsprofile | 1.3, 3.2, 3.4, 6.6, 7.1, 8.1, 8.3, 15.3, 16.1, 19.1 |
| 41.1–41.14 | Zustandsmodell und zwei Datenebenen | 1.5, 4.1, 4.2, 4.3, 8.6, 9.1, 14.1, 14.3, 20.1, 24.1 |
| 42.1–42.16 | Staged Configuration Management | 4.2, 7.1, 7.3, 7.5, 8.3, 10.1, 11.1, 12.1, 14.1, 24.1 |
| 43.1–43.22 | Apply Engine | 3.3, 4.2, 7.1, 8.1, 8.2, 8.4, 8.5, 8.6, 24.1 |
| 44.1–44.12 | Drift Detection und manuelle Reconciliation | 1.5, 6.6, 9.1, 20.1 |
| 45.1–45.12 | Runtime- und Deployment-Konfigurationsmanagement | 1.3, 1.7, 3.2, 3.3, 8.1, 8.2, 8.3, 20.1, 22.5 |
| 46.1–46.13 | Vollständiges Backup und Recovery | 13.1, 13.2, 15.5, 16.2, 21.1, 21.2, 24.2 |
| 47.1–47.12 | Technischer Integrationsnachweis als Architektur-Gate | 0.3, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 6.2, 12.1, 18, 19.2, 22.1, 22.2, 22.3, 22.4 |
| 48.1–48.14 | Contract-, State-, Apply- und Recovery-Tests | 3.6, 7.3, 7.5, 8.4, 8.6, 8.7, 9.2, 10.4, 13.2, 14.2, 14.4, 19.3, 20.2, 21.2, 24.1 |
| 49.1–49.11 | GUI-Workflows für Staging, Drift und Apply | 15.1, 15.5, 15.7 |
| 50.1–50.14 | Dashboard-Kacheln und Dashboard-Layout | 2.3, 6.2, 14.1, 14.2, 14.6, 15.1, 15.2, 15.4, 15.6, 15.7, 15.8, 19.2, 22.3 |
| 51.1–51.12 | Zeitreihen für Dashboard-Diagramme | 1.6, 4.2, 4.3, 14.3, 14.4, 14.5, 14.6, 15.1, 15.4, 15.7, 22.1, 22.2 |
| 52.1–52.25 | Automatisierte DMS-Erstbereitstellung | 25.1, 25.2, 25.3, 25.4, 25.5, 25.6, 25.7 |
| 3.1, 3.5, 12.10, 12.11, 27.5, 41.10, 41.14, 42.1, 42.17, 43.23, 45.10, 45.11, 45.13, 52.2, 52.7, 52.11, 52.21–52.23, 52.26, 52.28–52.31 | Zero-Config-Erststart (ADR-004, Variante B) | 27.1 bis 27.15 |

## Task Dependency Graph

Die Gruppen werden in dieser Reihenfolge abgeschlossen. Innerhalb einer Gruppe gilt die Reihenfolge der Liste; dies ist keine Freigabe für parallele Änderungen. Jeder Sub-Task einer genannten Hauptaufgabe gehört zur Gruppe, sofern er nicht ausdrücklich früher aufgeführt ist.

```json
{
  "stages": [
    {"id": "evidence", "tasks": ["0", "2.5"]},
    {"id": "integration-gate", "tasks": ["1", "18"]},
    {"id": "contracts-and-foundation", "tasks": ["2", "3.1", "3.2", "3.3", "3.4", "4.1", "4.2", "6", "10", "13", "4.3", "5", "24.1"]},
    {"id": "state-and-apply", "tasks": ["7", "8", "9", "11"]},
    {"id": "prototype", "tasks": ["12", "14", "3.5", "3.6", "15", "16", "17"]},
    {"id": "real-adapter", "tasks": ["19", "20", "21", "22"]},
    {"id": "acceptance", "tasks": ["24.2", "24.3", "24.4", "23"]}
  ]
}
```

Tasks 2.2 und 2.5 übernehmen die bereits in der Gate-Vorbereitung geprüften Wrapper-Artefakte; sie werden nur bei Änderungen erneut ausgeführt. Die Vertragsprüfung 3.5/3.6 folgt der Registrierung sämtlicher API-Router einschließlich Dashboard und Metriken. Erfordert Task 22 zusätzliche Implementierung, werden deren Aufgaben und Abnahmetests vor Task 23 ergänzt; ein fehlender Nachweis darf nicht durch Erledigen des Konkretisierungstasks als implementierte Funktion gelten.

## Task 26: Langzeitmetriken im eingebetteten Metrikspeicher (Anforderungen 42, 51; ADR-003)

- [x] 26.1 `TimeseriesService` liefert reale Zähler eines nicht simulierten Adapters (kein Simulationsabzeichen), je Metrik nur bei fehlender Quelle "nicht verfügbar" (`tests/services/test_timeseries_real.py`)
- [x] 26.2 Incremental rotation-safe `mail.log` reader with SQLite state (`tests/adapters/test_v17_logcursor.py`); best-effort source.
- [x] 26.3 Eingebetteter Metrikspeicher `app/metrics/tsdb.py`: feste Registry, Lücken, Rotation, Aggregation, Prune nur nach Aggregat, Snapshot, Wiederanlauf (`tests/metrics/`); Übernahme von `metric_samples` (51.7 unverändert: nur Namen, Zeitstempel, Zahlen, Lückenkennzeichen, Quelle)
- [x] 26.4 `TimeseriesService` supports 24h, 7d, 30d, 90d and 1y, with up to 720 points.
- [ ] 26.5 Chart range selection and de-DE/en-US browser specs are implemented; current browser acceptance evidence remains open.
- [ ] 26.6 Encrypted metrics snapshot and restore are implemented and tested in management backup. Assess separate export/import independently.
- [ ] 26.7 Dovecot OpenMetrics erst nach Nachweis im DMS-17-Integrationsgate

## Task 27: Zero-Config-Erststart und Onboarding (Anforderungen 3, 12, 27, 41, 42, 43, 45, 52; ADR-004)
The current first-start contract is Requirement 52 and `AGENTS.md`. ADR-004 is historical and superseded; completed items do not establish a successful real-DMS first-start gate.
- [x] 27.1 Phase A: Bestandsaufnahme, Abweichungsmatrix, Variantenvergleich, ADR-Entwurf und Freigabe-Gate (D1 bis D9)
  - _Requirements: 3.1, 3.5, 12.10, 12.11, 52.3_
- [x] 27.2 Schlüsselerzeugung nur bei neuer Installation (`app/provisioning/keys.py`, `tests/provisioning/test_keys.py`)
  - _Requirements: 27.5, 52.26, 52.30_
- [x] 27.3 The manager is reachable without DMS; `dms-prepare` requires no DMS inputs (`tests/test_manager_without_dms.py`, `tests/deploy`).
  - _Requirements: 52.2, 52.21, 52.31_
- [x] 27.4 Superseded: pre-1.0 legacy volume migration is not supported.
  - _Requirements: 52.20, 52.31_
- [x] 27.5 The manager writes adapter-defined value files and Compose uses fixed `__FILE` pointers; no activation command or DMS entrypoint override.
  - _Requirements: 3.1, 3.5, 12.10, 12.11, 52.11, 52.28, 52.29_
- [x] 27.6 Eine führende Konfigurationsverwaltung: Zustandsableitung (`app/services/config_lifecycle.py`)
  - _Requirements: 41.14, 42.17, 52.23_
- [x] 27.7 Wizard-Dienst und -GUI: Zustandsautomat, Autorisierung, Validierung, TLS, Profil, Recovery-Paket, Sitzungsschutz (`app/services/onboarding*.py`, `app/web/views/onboarding.py`)
  - _Requirements: 41.14, 52.7, 52.30, 52.31_
- [x] 27.8 Bereitschaftsanzeige „Einrichtung erforderlich“ und „Noch nicht produktionsbereit“ (`app/services/readiness.py`)
  - _Requirements: 52.23_
- [x] 27.9 Aktivierung und Verifikation über die bestehende Apply-Linie (`app/services/onboarding_activation.py`, `onboarding_verification.py`)
  - _Requirements: 43.23, 45.11, 42.17_
- [x] 27.10 Browser-Specs Chromium (`tests/layout/browser/onboarding.spec.mjs`)
  - _Requirements: 52.31_
- [ ] 27.11 Firefox and WebKit browser specs exist; current successful CI evidence remains open.
- [ ] 27.12 Echte `DeploymentProbe` (Container-Umgebung, Digest, SMTP, IMAP, TLS, Postmaster) und Verdrahtung; bis dahin bleibt die Produktionsverifikation „Unbekannt“
  - _Requirements: 43.23, 45.11_
- [ ] 27.13 Review deployment export and read-state contracts and the capability matrix against the current adapter and real gate evidence; the former ADR-004 `dms.env` extension is superseded.
  - _Requirements: 45.10_
- [ ] 27.14 Run the complete `tools/integration-gate/first-start/run.sh` against the pinned real DMS and record its result. Legacy volume migration is unsupported; preserve regular backup and restore checks.
  - _Requirements: 52.21, 52.24, 12.11_
- [ ] 27.15 D9 vorbereiten, nichts veröffentlichen: Distribution des Manager-Images ohne `release_token` beim Betreiber (Lizenz, Verteilung, Geheimnisschutz prüfen)
