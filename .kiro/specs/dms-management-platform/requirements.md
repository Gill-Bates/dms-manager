# Requirements Document

## Introduction

Dieses Dokument beschreibt die Anforderungen an den DMS Manager (DMS Management Platform), eine leichtgewichtige Administrationsplattform für Docker Mailserver (DMS). Die Plattform besteht aus drei Schichten: (1) DMS als unverändertes offizielles Upstream-Image, (2) eine eigene Management API mit Apply Engine und versionierten DMS-Adaptern und (3) eine eigene Web GUI. Management API, Web GUI, Service Layer, DMS Adapter, Apply Engine und SQLite-Persistenz laufen gemeinsam in einer FastAPI-Anwendung in einem Container; es gibt kein separates Frontend-Projekt mit eigener Runtime. „DMS Manager“ ist der Produktname in Dokumentation und Web GUI.

Die Zielgröße ist zunächst ein Betrieb mit etwa 50 Postfächern über mehrere Domains. Der verbindliche Technologiestack entspricht dem Referenzprojekt justUp! (`/opt/justup`). Ergebnis ist nicht nur ein Konzeptpapier, sondern ein Integrationsnachweis gegen das offizielle DMS-Image und eine ausführbare, navigierbare Designvorlage (Prototyp) auf diesem Stack, ergänzt um Bestandsaufnahme, Architekturentscheidung, Contract-First-API- und Adapterkonzept, Zustandsmodell, Funktions- und Kompatibilitätsmatrix, Designsystem, Sicherheits-, Deployment- und Updatekonzept, Test- und CI-Strategie sowie eine priorisierte Roadmap.

Die Stalwart Web UI ist die verbindliche visuelle und UX-Referenz für die gesamte Oberfläche; justUp! bestimmt Technologiestack und technische Architektur. Das bereitgestellte Bundle unter `.agents/webui/` dient der Designanalyse. Code und Assets daraus dürfen erst nach gesonderter Lizenzprüfung übernommen werden. Fachliche Funktionen und Workflows bestimmen die Anforderungen dieses Dokuments.

Die visuelle Referenz begründet keine Pflicht zur Übernahme des Stalwart-Featuresets, seiner Seitenstruktur oder einer pixelgleichen Darstellung. Navigation, Informationsarchitektur, Komponentenanordnung und Interaktionen dürfen für DMS-Aufgaben angepasst werden; verbindlich bleiben ein konsistentes Designsystem, die DMS-Anforderungen und die Zugänglichkeitskriterien.

Abnahmegrenze: Integrationsnachweis, Konzepte und navigierbarer Prototyp bilden die erste Lieferung. Eine erfolgreiche Prototyp-Abnahme ist keine MVP-Freigabe. Reale Funktionen benötigen jeweils einen eigenen Integrationsnachweis; fehlende Nachweise bleiben mit Ursache und Einschränkung offen.

### Leitbild und Grundprinzipien

Leitbild: „Contract-First Declarative Configuration Management with Staging, Drift Detection and Explicit Reconciliation“.

- Unmodified Upstream DMS: DMS läuft als unverändertes offizielles Image (Anforderung 3).
- One Management Monolith: Management_API, Web_GUI, Service_Layer, DMS_Adapter, Apply_Engine und SQLite bilden eine Python-Anwendung (Anforderungen 4 und 8).
- Stable Contracts: Public_API_Contract und DMS_Adapter_Contract sind getrennt, versioniert und maschinenlesbar (Anforderungen 10 und 39).
- Versioned Adapters: Versionsabhängige DMS-Details liegen ausschließlich in versionierten DMS_Adapter-Implementierungen (Anforderungen 13 und 39).
- Two Data Planes: Verwaltungsdaten liegen in SQLite, die DMS-Konfiguration ausschließlich in nativen DMS-Mechanismen (Anforderung 41).
- Staged Changes: Konfigurationsänderungen werden zuerst als Change_Set vorgemerkt (Anforderung 42).
- Explicit Apply: Änderungen wirken erst nach ausdrücklich bestätigtem Apply (Anforderungen 43 und 45).
- Drift Detection without Forced Reconciliation: Abweichungen werden erkannt und gemeldet, aber nur nach Freigabe aufgelöst (Anforderung 44).
- Security over Convenience: Kein Komfortgewinn rechtfertigt zusätzliche Privilegien (Anforderungen 11, 12, 25 bis 27 und 45).
- Independent Upgrades: Neue DMS-Versionen dürfen Anpassungen am DMS_Adapter erfordern, aber keine Änderungen an den übrigen Schichten, solange die fachlichen Verträge gleich bleiben (Anforderungen 3, 29 und 39).

### Verbindlichkeit

- MUSS: verbindlich; eine Abweichung erfordert eine Änderung dieses Dokuments.
- SOLL: bevorzugt; eine Abweichung ist zulässig, wenn die Architekturdokumentation sie begründet.
- KANN: optional.

Die Akzeptanzkriterien folgen den EARS-Satzmustern in deutscher Form: ohne Vorbedingung (ubiquitär), WENN (Ereignis), SOLANGE (Zustand), FALLS … DANN (unerwünschtes Ereignis), WO (optionale Funktion) sowie FÜR ALLE (Eigenschaft). Je nach Verbindlichkeit variiert nur das Modalverb (MUSS/MÜSSEN, SOLL/SOLLEN, KANN/KÖNNEN).

### Grundlage

Grundlage der Anforderungen ist eine erste Sichtung echter Projektdateien:

- justUp! (`/opt/justup`, lokaler Stand Branch `feature/v1.0.4`, HEAD `9c97c801ce3dcffde885e5a8590fc60ea4bf6dc4`): `pyproject.toml` (FastAPI, Uvicorn, Pydantic, Jinja2, Ruff mit Bandit-Regeln, pytest; `requires-python` siehe Abschnitt Python-Version), `package.json` (Node nur als Dev-Tooling: ESLint, Stylelint, Playwright, `node --test`), `app/api/`, `app/db/sqlite/`, `app/middleware/` (`csrf.py` mit Double-Submit-Cookie und Origin-Prüfung, `security_headers.py`, `body_limit.py`), `app/models/users.py` (PBKDF2-HMAC-SHA256), `app/db/sqlite/login_attempts`, `app/api/events.py` (SSE), `app/static/` (Bootstrap, HTMX, Chart.js, GridStack, Material Icons, Gentelella-Layout), `docker/Dockerfile` (Multi-Stage, wheel-only, digest-pinnbare Basis), `docker/docker-compose.yml` (`init`, Healthcheck, `cap_drop: ALL`, `no-new-privileges`, `stop_grace_period`), `.github/workflows/` (`ci.yml`, `docker-build.yml`, `security.yml`, `docs-build.yml`), `AGENTS.md`, `tools/run-limited.sh`.
- dms-gui (audioscavenger, ausschließlich funktionale Referenz): Node.js/React-Stack mit better-sqlite3; die Kommunikation mit DMS erfolgt über ein generiertes Python-REST-API-Skript, das als Volume in den DMS-Container gemountet und dort als zusätzlicher Dienst betrieben wird. Stack und dieses Integrationsmuster werden nicht übernommen (Anforderungen 3 und 7); Codeübernahme ist nur nach Lizenzprüfung zulässig (Anforderung 2).
- Zielrepository `/opt/dms-gui`: derzeit `README.md`, `LICENSE`, Spec-Verzeichnis `.kiro/` und leeres Verzeichnis `.agents/`.

Python-Version: Referenzprojekt_justUp nennt je nach Stand unterschiedliche Mindestversionen. Der lokale Referenzstand (Branch `feature/v1.0.4`, HEAD `9c97c801ce3dcffde885e5a8590fc60ea4bf6dc4` vom 22.11.2026) verlangt `requires-python = ">=3.14"`, angehoben in Commit `8aeddf082f2b66744d93639c63e6d1b1299f28a3`; der öffentliche GitHub-Branch `main` nennt `requires-python = ">=3.14"`. Die Nutzervorgabe lautet „3.14 oder neuer“. Festlegung: Mindestversion 3.14; Ziel- und Runtime-Version 3.14, begründet mit dem lokalen Referenzstand (Anforderungen 1, 5, 34 und 35).

Vertragsartefakte (Public_API_Contract mit OpenAPI-Dokument, DMS_Adapter_Contracts, Settings_Schemas, Datenmodell- und Integrationsverträge) werden im repository-relativen Verzeichnis `.agents/` abgelegt (Anforderung 10).

### Ausgangsvorschlag für das DMS-17-Funktionsprofil (nicht verifiziert)

DMS bringt die benötigten Dienste bereits mit. Die Plattform baut keine Dienste nach, sondern legt über ein versioniertes Funktionsprofil fest, welche Dienste im DMS_Container aktiviert sind (Anforderung 40). Deaktivieren reduziert Prozesse und RAM, aber nicht die Image-Größe; das ist akzeptiert.

Ausgangsvorschlag des Projektverantwortlichen für DMS 17 (nach dessen Angabe gegen das offizielle Release v17.0.0 geprüft; in diesem Release ist laut Angabe noch der Legacy-Antispam-Stack Default und Rspamd muss explizit aktiviert werden; DMS 18 ist laut Angabe auf Rspamd als Default ausgerichtet). Der Vorschlag ist nach Anforderung 40 zu verifizieren, das Ergebnis wird in der Capability_Matrix (Anforderung 13) festgehalten, und die Apply_Klasse jeder Variable folgt Anforderung 45:

```env
ENABLE_RSPAMD=1
ENABLE_RSPAMD_VALKEY=1
ENABLE_AMAVIS=0
ENABLE_SPAMASSASSIN=0
ENABLE_OPENDKIM=0
ENABLE_OPENDMARC=0
ENABLE_POLICYD_SPF=0
ENABLE_POSTGREY=0
ENABLE_CLAMAV=0
ENABLE_FETCHMAIL=0
ENABLE_GETMAIL=0
ENABLE_POP3=0
ENABLE_MANAGESIEVE=1
RSPAMD_GREYLISTING=1
RSPAMD_LEARN=0
```

Variablennamen und Defaults (zum Beispiel `ENABLE_RSPAMD_VALKEY` gegenüber `ENABLE_RSPAMD_REDIS`) gelten erst nach Verifikation gegen Dokumentation und Code der jeweils unterstützten DMS-Version als belegt; Defaults werden nicht versionsübergreifend vorausgesetzt.

### Offene Architekturfragen und technische Risiken

Die folgenden Punkte sind nicht verifiziert und werden im Integrationsnachweis (Anforderung 47) oder in der Design-Phase entschieden:

- Speicherort und Versionierung des Desired_State sind nach Anforderung 41 festgelegt: unveränderliche SQLite-Snapshots aus Initialübernahme, erfolgreichem Apply oder bestätigtem Adopt; Deployment und native DMS-Konfiguration bilden den Actual_State.
- Ausführungskanal für `setup`, `doveadm` und Postfix-Queue-Werkzeuge aus dem Management_Container ohne Docker-Socket und ohne Zusatzdienst im DMS_Container (Anforderungen 3, 12 und 47).
- Existenz eines ausreichend sicheren Mechanismus für Container_Recreate; andernfalls bleibt v1 beim Deployment_Export (Anforderung 45).
- Beobachtung der Running_Configuration (gesetzte Umgebung, Dienstzustand) und des Logzugriffs ohne Docker-Socket; DMS dokumentiert Docker-Logs als Diagnoseweg (Anforderungen 21, 40, 45 und 47).
- Umfang der Berechtigung eines schreibbar eingebundenen DMS-Konfigurationsvolumes und die Folgen eines kompromittierten Management_Container (Anforderung 12).
- Erreichbarkeit und Authentifizierung der Rspamd-Controller-HTTP-API aus dem internen Netz (Anforderungen 12 und 19).
- Verifikation der DMS-17-Variablennamen und Defaults, insbesondere des Valkey- oder Redis-Backends von Rspamd (Anforderung 40).
- Migration der Rspamd-Lerndaten beim Übergang von Redis zu Valkey und globale Lerndatenbank beim automatischen Learning (Anforderungen 19, 29 und 46).
- Verfahren für vorgemerkte Passwortänderungen (Ziel-Hash im Change_Set oder erneute Eingabe beim Apply) und Verifikation von SHA512-CRYPT je DMS-Version (Anforderungen 17 und 43).
- Konsistente Sicherung von Maildaten und Zugriff des Management_Container auf das Mail-Volume (Anforderung 46).
- Modell gemeinsamer oder paralleler Change_Sets bei mehreren Administratoren (Anforderung 42).
- Lizenz von Referenzprojekt_dms_gui (nach Angabe AGPL, nicht verifiziert; Anforderung 2).

## Glossary

- **DMS**: Docker Mailserver, offizielles Upstream-Image `docker-mailserver/docker-mailserver` mit Postfix, Dovecot, Rspamd und weiteren Diensten.
- **DMS_Manager**: Produktname der Plattform (DMS Management Platform) in Dokumentation und Web_GUI; technisch umgesetzt durch die Management_App.
- **DMS_Container**: Container, der das unveränderte offizielle DMS-Image ausführt.
- **Management_App**: Die eigene FastAPI-Anwendung, die Management_API, Web_GUI, Service_Layer, Settings_Registry, Apply_Engine, DMS_Adapter, Config_Manager und Persistence_Layer in einem Prozess und einem Container bündelt.
- **Management_Container**: Container, der die Management_App ausführt.
- **Management_API**: Die versionierte REST-API der Management_App unter einem Versionspräfix (zum Beispiel `/api/v1`), beschrieben durch den Public_API_Contract.
- **Web_GUI**: Die serverseitig gerenderte Oberfläche (Jinja2, HTMX, Bootstrap 5, Vanilla JS), die von der Management_App ausgeliefert wird.
- **Service_Layer**: Schicht der Management_App, die die Geschäftslogik enthält und von Management_API und Web_GUI gleichermaßen genutzt wird.
- **DMS_Adapter**: Schicht der Management_App, die ausschließlich Freigegebene_Operationen gegen DMS ausführt; je unterstützter DMS-Version oder Versionsfamilie existiert eine versionierte Implementierung, für Tests und Prototyp zusätzlich eine simulierte.
- **Public_API_Contract**: Vertrag der Management_API mit Endpunkten, Schemas, Fehlercodes, Authentifizierung, Berechtigungen, Versionierungsregeln und OpenAPI-Dokument, ohne DMS-Implementierungsdetails.
- **DMS_Adapter_Contract**: Fachlicher Vertrag der DMS-Anbindung mit Operationen, Parameterschemas, Capability-Anforderungen, Semantik, Ergebnistypen, Fehlerverhalten, Sicherheitsanforderungen und Apply_Klassen, ohne Festlegung auf DMS-Parameternamen oder Dateiformate.
- **Freigegebene_Operation**: Eine im DMS_Adapter_Contract namentlich definierte DMS-Operation mit festem Parameterschema, fester Backend_Schnittstelle, Apply_Klasse und definierter Rechtestufe.
- **Backend_Schnittstelle**: Der tatsächliche technische Weg, über den eine Funktion umgesetzt wird (zum Beispiel geteiltes Konfigurationsvolume, DMS-CLI `setup`, `doveadm`, Rspamd-Controller-HTTP-API, Postfix-Queue-Werkzeuge, Logdateien, DNS-Abfrage).
- **Canonical_Domain_Model**: Versionsunabhängiges fachliches Datenmodell mit stabilen logischen Schlüsseln, das Web_GUI, Management_API, Service_Layer, Persistence_Layer und Change_Sets einheitlich verwenden.
- **Logischer_Schlüssel**: Stabiler Bezeichner einer Einstellung im Canonical_Domain_Model (zum Beispiel `spam.greylisting.enabled`).
- **Settings_Registry**: Zentrales, typisiertes Verzeichnis aller verwalteten Einstellungen mit ihren Eigenschaften nach Anforderung 39.
- **Settings_Schema**: Maschinenlesbare Beschreibung der Settings_Registry im Vertragsverzeichnis.
- **Capability**: Eine Funktion, die eine konkrete DMS-Version über einen nachgewiesenen Integrationsweg bereitstellt.
- **Capability_Detector**: Komponente des DMS_Adapter, die DMS-Version und verfügbare Capabilities erkennt.
- **Capability_Matrix**: Dokumentierte Zuordnung von DMS-Versionen zu unterstützten, eingeschränkten und nicht unterstützten Funktionen einschließlich verifizierter Variablennamen, Defaults und Apply_Klassen.
- **Config_Manager**: Komponente, die unterstützte DMS_Konfigurationsdateien im Auftrag der Apply_Engine liest, validiert, schreibt und Konfigurations_Snapshots erstellt.
- **DMS_Konfigurationsdatei**: Eine von DMS dokumentierte Konfigurationsdatei im Konfigurationsvolume (zum Beispiel `postfix-accounts.cf`, `postfix-virtual.cf`, `postfix-regexp.cf`, `dovecot-quotas.cf`, Rspamd-Overrides, DKIM-Schlüssel).
- **Config_Parser**: Komponente, die eine DMS_Konfigurationsdatei in ein typisiertes Datenmodell überführt.
- **Config_Printer**: Komponente, die ein typisiertes Datenmodell in eine gültige DMS_Konfigurationsdatei überführt.
- **Deployment_Konfiguration**: Die Compose-Datei und die Env-Dateien des Compose_Stack, mit denen der DMS_Container gestartet wird.
- **Deployment_Export**: Von der Management_App erzeugte, validierte Fassung der Deployment_Konfiguration, die der Betreiber kontrolliert anwendet.
- **Persistence_Layer**: SQLite-basierte Speicherung des Management_Application_State.
- **Management_Application_State**: Datenebene A; Verwaltungsdaten der Management_App in SQLite nach Anforderung 41.
- **DMS_Configuration_State**: Datenebene B; die produktive DMS-Konfiguration in nativen DMS-Mechanismen nach Anforderung 41.
- **Desired_State**: Zuletzt ausdrücklich freigegebene, versionierte Sollkonfiguration in SQLite; entsteht durch Initialübernahme, erfolgreichen verifizierten Apply oder bestätigtes Adopt_Actual_State.
- **Desired_State_Snapshot**: Unveränderliche, revisionsnummerierte Sollkonfiguration mit Herkunft `bootstrap`, `apply` oder `adopt`, Akteur, Zeitpunkt und Ausgangsrevision; bei `apply` zusätzlich mit zugehörigem Change_Set.
- **AwaitingExternalApply**: Status eines Change_Set, dessen Deployment_Export erzeugt wurde und dessen externe Anwendung durch den Betreiber und anschließende Verifikation noch ausstehen; kein erfolgreicher Apply.
- **Actual_State**: Tatsächlich aus DMS_Konfigurationsdateien, Deployment_Konfiguration und unterstützten Schnittstellen ermittelte Konfiguration.
- **Running_Configuration**: Die im laufenden DMS_Container und seinen Diensten tatsächlich wirksame Konfiguration; sie kann vom Actual_State abweichen, zum Beispiel wenn eine Umgebungsvariable geändert, der Container aber nicht neu erstellt wurde.
- **Operational_State**: Gemessener Betriebszustand und Gesundheit der DMS-Dienste.
- **Candidate_State**: Zustand, der sich aus der Ausgangsrevision und den vorgemerkten Änderungen eines Change_Set ergibt.
- **Staging_Area**: Persistenter Bereich im Management_Application_State, in dem Change_Sets mit vorgemerkten Änderungen liegen.
- **Change_Set**: Persistente Sammlung vorgemerkter Konfigurationsänderungen mit Metadaten nach Anforderung 42.
- **Ausgangsrevision**: Revision von Desired_State und Actual_State, auf der ein Change_Set erstellt wurde.
- **Configuration_Diff**: Gegenüberstellung von bisherigem und neuem Wert je Änderung eines Change_Set.
- **Apply**: Ausdrücklich bestätigte Ausführung eines Change_Set durch die Apply_Engine (synonym: Commit).
- **Apply_Engine**: Komponente der Management_App, die Change_Sets in den Phasen nach Anforderung 43 ausführt.
- **Apply_Klasse**: Einordnung einer Einstellung oder Operation nach Wirkungsweg: Runtime_Change (ohne Neuerstellung des DMS_Container), Service_Reload (gezielter unterstützter Reload), Container_Recreate (kontrollierte Neuerstellung des DMS_Container), Operational_Action (direkte, berechtigungspflichtige Aktion ohne persistente Konfigurationsänderung), Unsupported (kein zulässiger Integrationsweg).
- **Operational_Action**: Direkt ausgeführte, berechtigungspflichtige und auditierte Aktion ohne persistente Konfigurationsänderung (zum Beispiel Queue-Nachricht erneut zustellen, Spam-/Ham-Training, Diagnose).
- **Preflight_Validation**: Prüfung eines Change_Set auf Eingaben, Berechtigungen, Capabilities, Abhängigkeiten und Apply_Klassen vor jeder Ausführung.
- **Ausführungsplan**: Von der Apply_Engine erzeugte, geordnete Liste der auszuführenden Operationen mit Apply_Klassen, betroffenen Diensten, Reloads und Neuerstellungen.
- **Execution_Journal**: Nur anhängend beschriebenes Protokoll aller Schritte eines Apply, ohne Geheimnisse.
- **Konfigurations_Snapshot**: Gesicherte Fassung der betroffenen Konfiguration vor einem Apply.
- **Compensating_Action**: Als sicher gekennzeichnete Folgeoperation, die die Wirkung einer bereits ausgeführten Operation aufhebt.
- **Rollback**: Rückkehr zu einem früheren Zustand; im DMS_Manager ausschließlich als Wiederherstellung aus einem Konfigurations_Snapshot über einen regulären Apply, ohne Atomaritätsgarantie.
- **Transactional_Apply**: Apply mit Alles-oder-nichts-Garantie; wird über DMS, Postfix, Dovecot und Rspamd hinweg ausdrücklich nicht zugesagt.
- **Configuration_Drift**: Abweichung des Actual_State (Dateien, Deployment_Konfiguration, Einstellungen) vom Desired_State.
- **Operational_Drift**: Abweichung des Operational_State vom vorgesehenen Betrieb, zum Beispiel ein aktivierter, aber nicht laufender Dienst.
- **Reconciliation**: Vom Administrator entschiedene Auflösung einer Drift über Restore_Desired_State, Adopt_Actual_State oder Keep_Drift.
- **Im_Image_enthalten**: Ein Dienst ist als Software im DMS-Image vorhanden, unabhängig davon, ob er läuft.
- **Aktiviert**: Ein Dienst ist per dokumentierter Konfiguration eingeschaltet und ist für den Betrieb im DMS_Container vorgesehen.
- **Deaktiviert**: Ein Dienst ist per dokumentierter Konfiguration ausgeschaltet; das spart Prozesse und RAM, aber keine Image-Layer-Größe.
- **Funktionsprofil**: Versionierte Festlegung, welche DMS-Dienste aktiviert oder deaktiviert sind.
- **Unknown**: Zustand, der aktuell nicht sicher ermittelt werden konnte (zum Beispiel wegen fehlgeschlagener Abfrage).
- **Not_Observable**: Zustand, der über keinen zulässigen Integrationsweg ermittelbar ist.
- **Integrationsnachweis**: Architektur-Gate nach Anforderung 47.
- **Audit_Log**: Unveränderbar angehängtes Protokoll administrativer Aktionen in der Management_App.
- **Auth_Module**: Komponente für Authentifizierung (Sessions, API-Keys) und Autorisierung (RBAC).
- **App_Benutzer**: Ein Benutzerkonto der Management_App (nicht identisch mit einem Postfach).
- **Rolle**: Eine benannte Menge von Berechtigungen für App_Benutzer oder API-Keys.
- **Backup_Service**: Komponente für Sicherung, Export und Wiederherstellung.
- **Management_Backup**: Sicherung des Management_Application_State; keine Mailserver-Sicherung.
- **DMS_Backup**: Sicherung der Mailserver-Daten und des DMS_Configuration_State nach Anforderung 46.
- **Prototyp**: Die ausführbare, navigierbare Designvorlage auf dem justUp!-Stack mit SQLite-Demodaten.
- **Vertragsverzeichnis**: Das repository-relative Verzeichnis `.agents/` für Vertragsartefakte.
- **Vertragsartefakt**: Ein maschinen- oder menschenlesbares Dokument, das eine Schnittstelle verbindlich beschreibt (Public_API_Contract mit OpenAPI-Dokument, DMS_Adapter_Contract, Settings_Schema, Datenmodell-Vertrag, Integrationsvertrag).
- **Architekturdokumentation**: Die schriftlichen Ergebnisse im Zielrepository (Bestandsaufnahme, Architekturentscheidung, Konzepte, Matrizen, Roadmap).
- **CI_Pipeline**: Die GitHub-Actions-Workflows des Zielrepositorys.
- **Compose_Stack**: Die Docker-Compose-Definition für Management_Container und DMS_Container.
- **Referenzprojekt_justUp**: Das lokale Projekt unter `/opt/justup`.
- **Referenzprojekt_dms_gui**: Das Projekt `https://github.com/audioscavenger/dms-gui`.
- **Simulationsmarkierung**: Sichtbare Kennzeichnung in Web_GUI und Management_API, dass eine Funktion mit Demodaten oder simuliert statt real an DMS angebunden arbeitet.
- **Dashboard_Kachel**: In sich geschlossene Karte der Dashboard-Ansicht, die eine Kennzahl, einen Status oder ein Diagramm darstellt.
- **Kennzahl_Kachel**: Dashboard_Kachel, die einen Einzelwert oder Status als Zahl, Text und Statusbadge ohne Chart.js darstellt (zum Beispiel Anzahl der Postfächer, Queue-Umfang, DMS-Status, Pending Changes, Drift).
- **Diagramm_Kachel**: Dashboard_Kachel, die eine Zeitreihe mit Chart.js darstellt (zum Beispiel Mailverkehr, Spamquote im Zeitverlauf, Ressourcennutzung).
- **Dashboard_Layout**: Anordnung, Größe und Sichtbarkeit der Dashboard_Kacheln eines App_Benutzers; Teil der Web_GUI-Präferenzen im Management_Application_State.
- **Standard_Layout**: Fest definiertes Dashboard_Layout, das ohne gespeicherte Präferenz, nach einem Zurücksetzen und als Rückfall bei ungültigem Dashboard_Layout gilt.
- **Zeitreihe**: Von der Management_App periodisch erhobene und in SQLite gespeicherte Folge aggregierter Messwerte (Zählerstände oder daraus berechnete Deltas) mit Zeitstempel, ohne Nachrichteninhalte und ohne personenbezogene Daten.
- **Zählerrücksetzung**: Rückgang eines kumulativen Zählers einer Backend_Schnittstelle, zum Beispiel nach Neustart eines Dienstes oder Neuerstellung des DMS_Container.
- **Messlücke**: Zeitraum einer Zeitreihe ohne gültigen Messwert, zum Beispiel wegen fehlgeschlagener Abfrage, Zählerrücksetzung oder Stillstand der Management_App.

## Requirements

### Requirement 1: Technische Bestandsaufnahme der Referenzprojekte

**User Story:** Als Architekt möchte ich eine belegte Bestandsaufnahme von justUp!, DMS und dms-gui, damit Architekturentscheidungen auf echtem Code statt auf README-Aussagen beruhen.

#### Acceptance Criteria

1. Die Architekturdokumentation MUSS für Referenzprojekt_justUp Technologiestack, Schichtung (Routes, Schemas, Services, Persistenz, Middleware), Sicherheitsmechanismen, Frontend-Struktur, Dockerfile, Compose-Definition, CI-Workflows und Agentenregeln mit Verweis auf die jeweilige Quelldatei beschreiben.
2. Die Architekturdokumentation MUSS für DMS die dokumentierten Konfigurationsdateien, Umgebungsvariablen, Volumes, die CLI `setup`, die Rspamd-Schnittstellen, Logpfade und den Release-Prozess mit Verweis auf die jeweilige Upstream-Quelle beschreiben.
3. Die Architekturdokumentation MUSS für Referenzprojekt_dms_gui Funktionen, REST-Endpunkte, Auth-Architektur, Domain-, Benutzer- und Alias-Verwaltung, DMS-Kommunikation, Datenhaltung, unterstützte DMS-Versionen, Einschränkungen und Sicherheitsrisiken mit Verweis auf die jeweilige Quelldatei beschreiben.
4. Die Architekturdokumentation MUSS jede Aussage zur Bestandsaufnahme als „aus Code belegt“, „aus Dokumentation übernommen“ oder „nicht verifiziert“ kennzeichnen.
5. Die Architekturdokumentation MUSS für jedes aus Referenzprojekt_dms_gui übernommene Konzept angeben, wie das Konzept auf dem justUp!-Stack umgesetzt wird.
6. Die Architekturdokumentation MUSS für jedes analysierte Referenzprojekt den analysierten Stand mit Repository, Branch, Commit-Hash und Commit-Datum dokumentieren und abweichende Stände desselben Projekts (für Referenzprojekt_justUp lokal `feature/v1.0.4` bei `9c97c801ce3dcffde885e5a8590fc60ea4bf6dc4` mit `requires-python = ">=3.14"` gegenüber GitHub `main` mit `requires-python = ">=3.14"`) mit ihren Unterschieden ausweisen.

### Requirement 2: Lizenzprüfung und Codeübernahme

**User Story:** Als Projektverantwortlicher möchte ich die Lizenzfolgen jeder Übernahme kennen, damit das Projekt keine ungeplanten Copyleft-Pflichten eingeht.

#### Acceptance Criteria

1. Die Architekturdokumentation MUSS die Lizenzen von DMS, Referenzprojekt_dms_gui und Referenzprojekt_justUp anhand der jeweiligen Lizenzdatei feststellen und dokumentieren.
2. Die Architekturdokumentation MUSS die Folgen einer AGPL-Lizenz von Referenzprojekt_dms_gui für Codeübernahme, Netzwerkbereitstellung und die Lizenz des Zielrepositorys beschreiben.
3. FALLS Code aus Referenzprojekt_dms_gui übernommen werden soll, DANN MUSS die Architekturdokumentation die Übernahme vor der Umsetzung mit Quelle, Lizenz, Umfang und Lizenzfolge aufführen und eine ausdrückliche Freigabe des Projektverantwortlichen ausweisen.
4. SOLANGE keine Freigabe nach Kriterium 3 vorliegt, MUSS die Management_App aus Referenzprojekt_dms_gui ausschließlich Konzepte übernehmen.
5. Die Architekturdokumentation MUSS für jede Laufzeitabhängigkeit der Management_App die Lizenz aufführen.
6. Das Projekt MUSS das Stalwart-Web-UI-Bundle ausschließlich als visuelle Referenz verwenden, solange keine gesonderte Lizenzprüfung die direkte Übernahme von Code oder Assets freigibt; die eigenständige Umsetzung MUSS auf dem Stack nach Anforderung 6 erfolgen.

### Requirement 3: Unverändertes DMS und ausgeschlossene Integrationsmuster

> The historical ADR-004 start flow is superseded by Requirement 52 and [AGENTS.md](../../../AGENTS.md).

> **Entscheidung ADR-001 (Projektverantwortlicher, 2026-11-28, Gate-Paket M2b):** Die Compose-Annahme ohne Host-Voraussetzung entfällt für das Config-Wurzelverzeichnis (3.5): Der Betreiber stellt ein Host-Verzeichnis für `managed/` mit `nosymfollow` bereit (Compose/Moby kann das Flag nicht ausdrücken; temporärer Host-Mount, Beispiel in `tools/integration-gate/run.sh`). DMS erhält Config-Wurzel und `managed/` nur lesend; der Manager ist einziger Schreiber, Operator-`setup email|alias|quota` gegen die Config entfällt. Überholt (Stand AGENTS.md, Anforderung 52): `docker/docker-compose.yml` setzt `nosymfollow` nicht und kann es nicht setzen; es ist optionale Härtung, das Restrisiko ist dokumentiert (`docs/security/overview.md`).

**User Story:** Als Betreiber möchte ich DMS unverändert und unabhängig aktualisieren können, damit Sicherheitsupdates des Mailservers nicht von der Management_App blockiert werden.

#### Acceptance Criteria

1. Der Compose_Stack MUSS für den DMS_Container ein offizielles DMS-Image ohne eigene Build-Stufe, Patches, Overlay-Dateien, geänderte Startskripte oder geänderte Binärdateien referenzieren. Ein Override von `entrypoint` oder `command` ist ausgeschlossen.
2. Das Zielrepository MUSS ohne Fork des DMS-Projekts und ohne modifiziertes oder abgeleitetes DMS-Image auskommen.
3. Die Management_App MUSS DMS ausschließlich über dokumentierte Umgebungsvariablen, dokumentierte Konfigurationsdateien, persistente Volumes und die nach Anforderung 12 bewerteten und nach Anforderung 47 nachgewiesenen Backend_Schnittstellen beeinflussen.
4. FALLS eine Funktion nur über undokumentierte DMS-Interna umsetzbar ist, DANN MUSS die Architekturdokumentation die Nutzung als technisches Risiko mit betroffener DMS-Version und Ausweichweg aufführen, und die Management_App MUSS die Nutzung erst nach ausdrücklicher Freigabe des Projektverantwortlichen enthalten.
5. Der Compose_Stack MUSS den DMS_Container ohne zusätzliche API-Dienste, Skripte oder Prozesse der Management_App betreiben.
6. Der Compose_Stack MUSS den Management_Container ohne Einbindung des vollständigen Docker-Sockets betreiben.
7. Die Management_App MUSS ohne generische Remote-Shell und ohne Endpunkt auskommen, der frei wählbare DMS-, Compose- oder Shell-Befehle annimmt.
8. WENN die DMS-Image-Version im Compose_Stack auf eine laut Capability_Matrix unterstützte Version geändert wird, MUSS der Compose_Stack ohne Änderung an Image oder Code der Management_App startbar bleiben.
9. WENN eine neue DMS-Version Anpassungen der Management_App erfordert und die fachlichen Verträge nach Anforderung 39 unverändert bleiben, MÜSSEN die Anpassungen auf DMS_Adapter, DMS_Adapter_Contract-Zuordnungen und Capability_Matrix beschränkt bleiben.

### Requirement 4: Begründete Container-Architektur

> **Entscheidung ADR-001 (Projektverantwortlicher, 2026-11-28, Gate-Paket M2b):** Das Modell M2b (root-eigenes Config-Wurzelverzeichnis mit relativen Symlinks, schreibgeschützt in DMS; `managed/` in DMS schreibgeschützt und `nosymfollow`, im Manager schreibbar) ist der Rechtekandidat der Zwei-Container-Architektur (4.x). Es erfordert einen Host-Mount außerhalb von Compose; ungetestet bleiben Rspamd aktiv, userns/rootless, SELinux, NFS und andere Kernel. Überholt (Stand AGENTS.md, Anforderung 52): `docker/docker-compose.yml` setzt `nosymfollow` nicht und kann es nicht setzen; es ist optionale Härtung, das Restrisiko ist dokumentiert (`docs/security/overview.md`).

**User Story:** Als Architekt möchte ich eine begründete Entscheidung zwischen Ein- und Zwei-Container-Lösung, damit Sicherheit, Updatefähigkeit und Betriebsaufwand nachvollziehbar abgewogen sind.

#### Acceptance Criteria

1. Die Architekturdokumentation MUSS prüfen und dokumentieren, ob eine Ein-Container-Lösung alle Anforderungen dieses Dokuments, insbesondere Anforderung 3, erfüllt.
2. Die Architekturdokumentation MUSS Ein-Container- und Zwei-Container-Variante nach den Kriterien Sicherheit, Updatefähigkeit, Betriebsaufwand, Rechtebedarf und Fehlerisolation vergleichen.
3. FALLS eine Ein-Container-Lösung mindestens eine Anforderung verletzt, DANN MUSS die Architekturdokumentation die Zwei-Container-Zielarchitektur festlegen: DMS_Container (offizielles DMS-Image mit Postfix, Dovecot, Rspamd und persistenten Daten) und Management_Container (Management_App mit FastAPI, Management_API, Web_GUI mit Jinja2 und HTMX, DMS_Adapter, Apply_Engine und SQLite).
4. Die Architekturdokumentation MUSS für jeden weiteren Container über Management_Container und DMS_Container hinaus eine konkrete technische Notwendigkeit nachweisen. Der einmalige Job `dms-prepare` nach Anforderung 52 ist eine solche begründete, nicht dauerhafte Serviceinstanz. Er bereitet außerdem die Datenverzeichnisse des Management_Container vor (Anforderung 52, Kriterium 26) und ist deshalb der einzige Container mit der zusätzlichen Capability `CAP_CHOWN`; ein `gosu`- oder Entrypoint-Ansatz im Management_Container wurde verworfen, weil er `CAP_SETUID`, `CAP_SETGID` und `CAP_CHOWN` in einem dauerhaft laufenden, netzwerkexponierten Dienst erforderte (Anforderung 34, Kriterium 6).
5. Die Architekturdokumentation MUSS jeden Integrationspfad zwischen Management_Container und DMS_Container mit Richtung, Protokoll, Authentifizierung, benötigten Rechten und Ausfallverhalten beschreiben.
6. Die Architekturdokumentation MUSS die Entscheidung als Architecture Decision Record mit Kontext, Optionen, Entscheidung und Konsequenzen festhalten.
7. SOLANGE der Integrationsnachweis nach Anforderung 47 nicht bestanden ist, MUSS die Architekturdokumentation die Container-Entscheidung als vorläufig kennzeichnen.

### Requirement 5: Backend-Technologiestack

**User Story:** Als Entwickler möchte ich denselben Backend-Stack wie justUp!, damit Wissen, Werkzeuge und bewährte Muster übertragbar sind.

#### Acceptance Criteria

1. Die Management_App MUSS in Python implementiert sein und Python 3.14 als Mindestversion in `pyproject.toml` festlegen (`requires-python = ">=3.14"`).
2. Das Runtime-Image des Management_Container MUSS Python 3.14 als Zielversion verwenden, entsprechend dem nach Anforderung 1, Kriterium 6 dokumentierten lokalen Referenzstand von Referenzprojekt_justUp (`requires-python = ">=3.14"`).
3. Die Management_App MUSS FastAPI mit Uvicorn als ASGI-Server, Pydantic für Schemas und SQLite für den Management_Application_State verwenden.
4. Die Management_App MUSS für Aufgaben, die die Python-Standardbibliothek abdeckt, die Standardbibliothek statt einer zusätzlichen Abhängigkeit verwenden.
5. Die Architekturdokumentation MUSS für jede Laufzeitabhängigkeit der Management_App den Zweck und die Begründung gegenüber der Standardbibliothek angeben.
6. Die Management_App MUSS ohne Redis, PostgreSQL oder weitere Datenbank- und Cache-Dienste lauffähig sein.

### Requirement 6: Frontend-Technologiestack

**User Story:** Als Entwickler möchte ich ein serverseitig gerendertes Frontend ohne eigene Runtime, damit Auslieferung und Wartung einfach bleiben.

#### Acceptance Criteria

1. Die Web_GUI MUSS mit Jinja2-Templates, HTMX, Bootstrap 5, Material Icons und eigenen CSS-Dateien umgesetzt sein. Layout, Typografie und Komponenten MÜSSEN der Stalwart-Referenz nach Anforderung 31 folgen; benötigte Schriften MÜSSEN separat lizenzgeprüft und lokal ausgeliefert werden.
2. Die Web_GUI MUSS Vanilla JavaScript ausschließlich für Interaktionen verwenden, die HTMX nicht abdeckt, und die Architekturdokumentation MUSS diese Fälle benennen.
3. Die Web_GUI MUSS Chart.js für Diagramme verwenden.
4. WO das Dashboard frei anordenbare Kacheln anbietet, MUSS die Web_GUI GridStack.js verwenden.
5. Die Management_App MUSS alle statischen Frontend-Dateien einschließlich Bibliotheken und Schriften selbst ausliefern, ohne externe CDN-Abrufe zur Laufzeit.
6. Die Web_GUI MUSS ohne Frontend-Build-Schritt aus den im Repository abgelegten Dateien lauffähig sein.
7. Die Web_GUI MUSS Dashboard_Kacheln, Karten und das Dashboard-Raster mit Bootstrap 5 und eigenen CSS-Dateien umsetzen, ohne zusätzliche Dashboard- oder UI-Bibliothek und ohne weitere Runtime oder weiteres Frontend-Framework über die in den Kriterien 1 bis 4 genannten hinaus.
8. Die Web_GUI MUSS Chart.js ausschließlich für Diagramm_Kacheln und weitere Darstellungen von Zeitreihen verwenden und Einzelwerte und Statusangaben als Kennzahl_Kachel ohne Chart.js darstellen.

### Requirement 7: Ausgeschlossene Technologien und Stack-Abweichungen

**User Story:** Als Projektverantwortlicher möchte ich, dass vom Stack nur begründet und freigegeben abgewichen wird, damit kein unnötiger Technologieballast entsteht.

#### Acceptance Criteria

1. Die Management_App MUSS ohne React, Vue, Angular, Tailwind, Next.js, Nuxt und ohne Node.js-Produktionsserver auskommen.
2. Das Zielrepository MUSS Node.js ausschließlich als Entwicklungswerkzeug für Lint, Tests und optionale Build-Hilfen einsetzen, und das Runtime-Image des Management_Container MUSS ohne Node.js auskommen.
3. FALLS eine Anforderung eine Abweichung vom Stack nach Anforderung 5 oder 6 nahelegt, DANN MUSS die Architekturdokumentation die Abweichung mit konkreter technischer Begründung und Alternativenbewertung als offene Entscheidung aufführen.
4. Die Management_App MUSS eine Abweichung nach Kriterium 3 erst nach ausdrücklicher Freigabe des Projektverantwortlichen enthalten.
5. Die Architekturdokumentation MUSS jedes aus Referenzprojekt_justUp übernommene Skript, Werkzeug oder jede übernommene Abhängigkeit mit dem Ergebnis einer technischen Eignungsprüfung aufführen.
6. Die Architekturdokumentation MUSS Stack und DMS-Integrationsmuster von Referenzprojekt_dms_gui als nicht übernommen ausweisen.

### Requirement 8: Schichtenarchitektur der Management_App

**User Story:** Als Entwickler möchte ich eine klare Schichtentrennung, damit Geschäftslogik unabhängig von der Oberfläche test- und wiederverwendbar ist.

#### Acceptance Criteria

1. Die Management_App MUSS Routes, Pydantic-Schemas, Service_Layer, Settings_Registry, Apply_Engine, DMS_Adapter, Config_Manager, Persistence_Layer, Audit_Log und Auth_Module als getrennte Module führen.
2. Die Management_App MUSS Geschäftslogik ausschließlich im Service_Layer und in der Apply_Engine implementieren, und Jinja2-Views, HTMX-Endpunkte und Management_API MÜSSEN den Service_Layer aufrufen.
3. WENN die Web_GUI eine Verwaltungsaktion ausführt, MUSS die Web_GUI dieselbe Service_Layer-Funktion nutzen, die die Management_API für diese Aktion nutzt.
4. Der Service_Layer MUSS lesende Zugriffe und Operational_Actions auf DMS ausschließlich über den DMS_Adapter und Änderungen am DMS_Configuration_State ausschließlich über die Apply_Engine ausführen.
5. Die Apply_Engine MUSS DMS ausschließlich über den DMS_Adapter und den Config_Manager verändern.
6. Der DMS_Adapter MUSS über eine Schnittstelle austauschbar sein, sodass versionierte Implementierungen nach Anforderung 39 und eine simulierte Implementierung für Tests und Prototyp verwendet werden können.

### Requirement 9: Versionierte REST-API mit OpenAPI

**User Story:** Als Automatisierer möchte ich eine stabile, dokumentierte REST-API, damit ich die Plattform aus Skripten und externen Systemen steuern kann.

#### Acceptance Criteria

1. Die Management_API MUSS alle Endpunkte unter einem Versionspräfix bereitstellen.
2. Die Management_API MUSS ein OpenAPI-Dokument als Bestandteil des Public_API_Contract erzeugen, das alle Endpunkte, Schemas, Fehlerantworten und Sicherheitsverfahren beschreibt.
3. Die Management_API MUSS Anfrage- und Antwortdaten über Pydantic-Schemas validieren.
4. WENN eine Anfrage das Schema verletzt, MUSS die Management_API mit HTTP-Status 422 und einer maschinenlesbaren Fehlerbeschreibung antworten.
5. Die Management_API MUSS Fehler in einem einheitlichen Fehlerformat mit Fehlercode, Meldung und Korrelations-ID zurückgeben.
6. Die Management_API MUSS Authentifizierung per Session für die Web_GUI und per API-Key für externe Automatisierung unterstützen.
7. WENN ein Endpunkt inkompatibel geändert wird, MUSS die Management_API die Änderung unter einer neuen Versionsnummer bereitstellen und die Vorgängerversion bis zu einer dokumentierten Abkündigung weiter anbieten.

### Requirement 10: Ablage der Vertragsartefakte

**User Story:** Als Projektverantwortlicher möchte ich alle Verträge an einem festgelegten Ort, damit Schnittstellen auffindbar und prüfbar sind.

#### Acceptance Criteria

1. Das Zielrepository MUSS alle Vertragsartefakte (Public_API_Contract mit OpenAPI-Dokument, DMS_Adapter_Contracts, Settings_Schemas, Datenmodell-Verträge, Integrationsverträge) versioniert und maschinenlesbar im Vertragsverzeichnis `.agents/` ablegen.
2. Das Zielrepository MUSS Vertragsartefakte so im Vertragsverzeichnis ablegen, dass bestehende Inhalte und deren Struktur unverändert bleiben.
3. Das Vertragsverzeichnis MUSS das OpenAPI-Dokument der Management_API in einer versionierten Datei enthalten.
4. Das Vertragsverzeichnis MUSS für jede Freigegebene_Operation einen DMS_Adapter_Contract nach Anforderung 39 enthalten.
5. Das Vertragsverzeichnis MUSS das Settings_Schema der Settings_Registry enthalten.
6. WENN die CI_Pipeline läuft, MUSS die CI_Pipeline prüfen, dass das von der Management_App erzeugte OpenAPI-Dokument mit dem OpenAPI-Dokument im Vertragsverzeichnis übereinstimmt.
7. WENN die CI_Pipeline läuft, MUSS die CI_Pipeline prüfen, dass Settings_Registry und DMS_Adapter-Implementierungen mit Settings_Schema und DMS_Adapter_Contracts im Vertragsverzeichnis übereinstimmen.
8. FALLS eine Prüfung nach Kriterium 6, 7 oder 9 eine Abweichung feststellt, DANN MUSS die CI_Pipeline mit einem Fehler abbrechen, der die abweichenden Pfade, Schlüssel oder Operationen benennt.
9. WENN die CI_Pipeline läuft, MUSS die CI_Pipeline per `git check-ignore` prüfen, dass kein Vertragsartefakt unter `.agents/` durch `.gitignore` ausgeschlossen ist.

### Requirement 11: DMS_Adapter mit freigegebenen Operationen

**User Story:** Als Sicherheitsverantwortlicher möchte ich, dass die Management_App nur definierte DMS-Operationen ausführen kann, damit eine Kompromittierung der Oberfläche nicht zu beliebiger Befehlsausführung führt.

#### Acceptance Criteria

1. Der DMS_Adapter MUSS ausschließlich Freigegebene_Operationen ausführen.
2. WENN der DMS_Adapter einen Prozess startet, MUSS der DMS_Adapter eine feste Argumentliste ohne Shell-Interpretation übergeben.
3. WENN eine Freigegebene_Operation Parameter erhält, MUSS der DMS_Adapter jeden Parameter gegen das Parameterschema des DMS_Adapter_Contract validieren, bevor die Operation ausgeführt wird.
4. FALLS ein Parameter das Parameterschema verletzt, DANN MUSS der DMS_Adapter die Operation abweisen und einen Validierungsfehler mit dem betroffenen Parameternamen zurückgeben.
5. Der DMS_Adapter MUSS für jede Freigegebene_Operation ein Ergebnis mit Status (erfolgreich, fehlgeschlagen, nicht unterstützt, Zeitüberschreitung), Dauer und bereinigter Fehlermeldung liefern.
6. Der DMS_Adapter MUSS jede Freigegebene_Operation mit der im DMS_Adapter_Contract festgelegten Zeitbegrenzung ausführen.
7. FALLS eine Freigegebene_Operation in der erkannten DMS-Version nicht unterstützt ist, DANN MUSS der DMS_Adapter die Operation ohne Ausführung mit dem Status „nicht unterstützt“ beantworten.
8. Der DMS_Adapter_Contract MUSS jede Freigegebene_Operation als lesende Operation, Konfigurationsoperation oder Operational_Action klassifizieren.
9. Der DMS_Adapter MUSS Konfigurationsoperationen ausschließlich im Auftrag der Apply_Engine innerhalb eines bestätigten Apply ausführen.
10. Der DMS_Adapter MUSS fachliche Fehler (zum Beispiel „Postfach existiert bereits“) und technische Fehler (zum Beispiel „Schnittstelle nicht erreichbar“) mit getrennten Fehlercodes melden.

### Requirement 12: Bewertung der Integrationswege und geteilten Volumes

> **Entscheidung ADR-001 (Projektverantwortlicher, 2026-11-28, Gate-Paket M2b):** 12.6/12.7: geteilte Dateien werden mit M2b betrieben (DMS lesend). 12.10/12.11: Rechtebegrenzung und atomare Ersetzung sind im Gate für DMS 17.0.0 nachgewiesen (Symlink-Fall scheitert mit ELOOP, Hooks/Overrides nicht anlegbar, Temp-Datei plus Rename ohne zerrissene Lesezugriffe). Einzeldatei-Bind-Mounts als Alleinmodell sind widerlegt.

**User Story:** Als Architekt möchte ich für jeden Integrationsweg eine Sicherheits- und Machbarkeitsbewertung, damit privilegierte Zugriffe nur dort entstehen, wo sie begründet sind.

#### Acceptance Criteria

1. Die Architekturdokumentation MUSS die Integrationswege geteiltes Konfigurationsvolume, DMS-CLI `setup`, `doveadm`, Postfix-Queue-Werkzeuge, Rspamd-Controller-HTTP-API, Logzugriff, DMS-Statusabfrage und Deployment-Mechanismus nach Anforderung 45 hinsichtlich Machbarkeit aus einem separaten Container, benötigter Rechte und Sicherheitsrisiken bewerten.
2. Die Architekturdokumentation MUSS für jeden Integrationsweg angeben, ob der Weg ohne Docker-Socket, ohne zusätzliche Dienste im DMS_Container und ohne Veränderung des DMS-Images umsetzbar ist.
3. FALLS ein Integrationsweg nur mit privilegierter Integration umsetzbar ist, DANN MUSS die Architekturdokumentation dies dokumentieren und eine begründete Alternative mit Restrisiko und eingeschränktem Funktionsumfang beschreiben.
4. WO ein eingeschränkter Ausführungskanal in den DMS_Container verwendet wird, MUSS die Architekturdokumentation die Begrenzung auf Freigegebene_Operationen, die Authentifizierung und die Unerreichbarkeit aus dem öffentlichen Netz nachweisen.
5. Die Architekturdokumentation MUSS beschreiben, wie DMS Änderungen an geteilten DMS_Konfigurationsdateien übernimmt und welche Verzögerung dabei auftritt.
6. Die Architekturdokumentation MUSS für jedes zwischen Management_Container und DMS_Container geteilte Volume Zweck, Einbindungsart (lesend oder schreibend), betroffene Pfade und die daraus folgenden Rechte dokumentieren und prüfen, ob ein schreibbar eingebundenes DMS-Konfigurationsvolume mehr Berechtigungen gewährt, als die Freigegebenen_Operationen benötigen.
7. FALLS ein geteiltes Volume mehr Berechtigungen gewährt als benötigt, DANN MUSS der Compose_Stack die Einbindung auf die benötigten Unterverzeichnisse oder Dateien und auf lesenden Zugriff begrenzen, soweit DMS dies zulässt, und die Architekturdokumentation MUSS das verbleibende Risiko dokumentieren.
8. Die Architekturdokumentation MUSS die Folgen eines kompromittierten Management_Container (erreichbare Daten, veränderbare DMS-Konfiguration, erreichbare Dienste, mögliche Rechteausweitung) beschreiben und je Folge die begrenzende Maßnahme nennen.
9. Die Architekturdokumentation MUSS jede Bewertung als „nachgewiesen nach Anforderung 47“ oder „nicht verifiziert“ kennzeichnen und nicht verifizierte Integrationswege als offene technische Risiken führen.
10. Der Management_Container MUSS ohne Schreibrecht auf ausführbare Hooks und nicht benötigte Overrides im DMS-Konfigurationsvolume auskommen, insbesondere auf `user-patches.sh`; eine Allowlist im Anwendungscode allein MUSS als unzureichende Grenze bei kompromittierter Anwendung bewertet werden.
11. Der Integrationsnachweis MUSS für das gewählte Rechte- und Mount-Modell das Anlegen, Überschreiben und Ersetzen nicht freigegebener Dateien ausschließen und zugleich atomare Änderungen freigegebener Dateien samt Sichtbarkeit in DMS nachweisen. Einzeldatei-Bind-Mounts MÜSSEN auf Ersetzbarkeit und veraltete Inode-Bindung geprüft werden. Ohne tragfähiges Modell MUSS das Gate als nicht bestanden gelten.
12. Master-Account für den Quota-Verbrauch (Entscheidung des Projektverantwortlichen, 2026-11-28, ausdrückliche Ausweitung der Rechte): Der Management_Container DARF den Quota-Ist-Wert je Postfach über einen Dovecot-Master-Account (`dovecot-masters.cf`, Anmeldung `<Postfach>*<Master>`) per IMAP über implizites TLS im Management-Netz lesen. Ein Master-Benutzer kann technisch jedes Postfach öffnen; Auflagen: Der Code sendet ausschließlich CAPABILITY, LOGIN oder AUTHENTICATE, GETQUOTAROOT und LOGOUT (kein SELECT, kein FETCH, keine Maildaten), kein Klartext-Fallback, Zertifikatsprüfung mit Hostnamenprüfung, zufälliges Master-Passwort ohne Logs, Audit, Konfigurationsexport, Backups, Compose-YAML und Contract-Export, Zugangsdatei nur lesbar für den Manager. Bestehende Installationen werden nicht automatisch geändert (Anforderung 52.27).

### Requirement 13: Capability-Erkennung und Kompatibilitätsmatrix

> **Entscheidung ADR-001 (Projektverantwortlicher, 2026-11-28, Gate-Paket M2b):** 13.1: Die DMS-Version wird vom Betreiber zusammen mit dem Image-Digest im Deployment-Export deklariert; der Manager prüft per Verhaltensproben (SMTP/IMAP) auf Plausibilität und sperrt Schreiben bei Abweichung oder ungeprüfter Kombination (13.5). Restrisiko: Proben belegen Plausibilität, nicht das Release; ein falsch deklariertes, ähnlich verhaltendes Image bleibt unerkannt.

**User Story:** Als Betreiber möchte ich sehen, welche Funktionen meine DMS-Version unterstützt, damit ich keine stillschweigend fehlschlagenden Aktionen auslöse.

#### Acceptance Criteria

1. WENN die Management_App startet, MUSS der Capability_Detector die DMS-Version und die verfügbaren Capabilities ermitteln.
2. WENN der Capability_Detector eine DMS-Version ermittelt hat, MUSS die Management_App die Version mit der Capability_Matrix abgleichen und das Ergebnis als „unterstützt“, „eingeschränkt unterstützt“ oder „nicht unterstützt“ speichern.
3. Die Architekturdokumentation MUSS die Capability_Matrix mit Funktion, Backend_Schnittstelle, Apply_Klasse, verifizierten Variablennamen und Defaults, getesteten DMS-Versionen und Einschränkungen enthalten.
4. FALLS die ermittelte DMS-Version nicht in der Capability_Matrix enthalten ist, DANN MUSS die Management_App die Version unabhängig von der Ähnlichkeit ihrer Versionsnummer zu unterstützten Versionen als „nicht unterstützt“ behandeln, und die Web_GUI MUSS einen Warnhinweis anzeigen und schreibende Operationen, deren Unterstützung nicht nachgewiesen ist, deaktivieren.
5. FALLS der Capability_Detector die DMS-Version nicht ermitteln kann, DANN MUSS die Management_App den Status „DMS-Version unbekannt“ melden und schreibende DMS-Operationen deaktivieren.
6. Die Web_GUI MUSS nicht unterstützte Funktionen als nicht unterstützt mit Begründung anzeigen.
7. Die Management_API MUSS einen Endpunkt bereitstellen, der DMS-Version, Kompatibilitätsstatus und Capability-Liste liefert.
8. WENN der Capability_Detector einen Neustart oder Versionswechsel des DMS_Container erkennt, MUSS der Capability_Detector DMS-Version und Capabilities neu ermitteln.
9. Der Capability_Detector MUSS die Verfügbarkeit einer Capability aus einer Statusabfrage oder dem beobachteten Verhalten der zugehörigen Backend_Schnittstelle ableiten und eine allein aus Konfigurationswerten abgeleitete Capability als Unknown kennzeichnen.

### Requirement 14: Konfigurationsdateien mit Validierung und Wiederherstellung

> **Entscheidung ADR-001 (Projektverantwortlicher, 2026-11-28, Gate-Paket M2b):** 14.13: Schreibkoordination über `flock` auf einer eigenen Sperrdatei, Ledger-Hash und Compare-and-swap unter der Sperre (Austausch per `renameat2(RENAME_EXCHANGE)` mit Rückabwicklung). Externe Änderungen führen zum Abbruch mit erkennbarem Fehler und bleiben erhalten. DMS ist unter M2b kein Schreiber mehr.

**User Story:** Als Betreiber möchte ich, dass Konfigurationsänderungen geprüft und rückgängig machbar sind, damit eine fehlerhafte Änderung den Mailbetrieb nicht unterbricht.

#### Acceptance Criteria

1. WENN eine gültige DMS_Konfigurationsdatei eingelesen wird, MUSS der Config_Parser die Datei in ein typisiertes Datenmodell überführen.
2. FALLS eine DMS_Konfigurationsdatei ungültige Zeilen enthält, DANN MUSS der Config_Parser einen Fehler mit Dateiname, Zeilennummer und Grund zurückgeben.
3. Der Config_Printer MUSS ein typisiertes Datenmodell in eine gültige DMS_Konfigurationsdatei überführen.
4. FÜR ALLE gültigen Datenmodelle MUSS das Drucken durch den Config_Printer, das anschließende Einlesen durch den Config_Parser und das erneute Drucken ein äquivalentes Datenmodell und eine identische Datei ergeben (Round-Trip-Eigenschaft).
5. Der Config_Manager MUSS ausschließlich validierte, vom versionsspezifischen DMS_Adapter erzeugte Dateimutationen ausführen. Dateiformate und deren Parser/Printer MÜSSEN der Adapter-Version zugeordnet sein; der fachliche DMS_Adapter_Contract bleibt nach Anforderung 39 unabhängig davon.
6. WENN der Config_Manager im Auftrag der Apply_Engine eine DMS_Konfigurationsdatei schreibt, MUSS der Config_Manager den neuen Inhalt vorher validieren, die vorherige Fassung als Konfigurations_Snapshot sichern und die Datei atomar ersetzen.
7. FALLS die Validierung nach Kriterium 6 fehlschlägt, DANN MUSS der Config_Manager die bestehende Datei unverändert lassen und den Validierungsfehler zurückgeben.
8. WENN ein berechtigter App_Benutzer die Wiederherstellung eines Konfigurations_Snapshot anfordert, MUSS der Service_Layer die Wiederherstellung als Change_Set vormerken, und die Apply_Engine MUSS die gewählte Fassung im regulären Apply nach Anforderung 43 validieren und atomar wiederherstellen.
9. FALLS eine DMS_Konfigurationsdatei unmittelbar vor dem Schreiben vom Stand der Ausgangsrevision abweicht, DANN MUSS der Config_Manager den Schreibvorgang mit einem Konfliktfehler abweisen und den Konflikt an die Apply_Engine melden; die laufende Drift-Erkennung regelt Anforderung 44.
10. Der Config_Manager MUSS Zeilen und Kommentare einer DMS_Konfigurationsdatei außerhalb der von der Management_App verwalteten Einträge unverändert erhalten.
11. Der Config_Manager SOLL Kommentare innerhalb verwalteter Einträge erhalten.
12. FALLS für einen Dateityp kein verlustfreier Round-Trip nach Kriterium 4 möglich ist, DANN MUSS der Config_Manager Änderungen eintragsbasiert an den betroffenen Einträgen vornehmen, statt die gesamte Datei neu zu erzeugen.
13. Die Architekturdokumentation MUSS die Konkurrenz mit externen Schreibern und dem DMS-Changedetector bewerten. Ein Hashvergleich vor `os.replace` allein MUSS als nicht atomarer Konfliktschutz gelten; ein unterstütztes Koordinationsverfahren oder ein dokumentiertes Betriebsmodell mit exklusivem Schreibfenster MUSS verlorene externe Änderungen verhindern.

### Requirement 15: Zuordnung der API-Bereiche zu Backend-Schnittstellen

**User Story:** Als Architekt möchte ich für jede Funktion wissen, über welche reale Schnittstelle sie umgesetzt wird, damit keine Funktion ohne technische Grundlage geplant wird.

#### Acceptance Criteria

1. Die Architekturdokumentation MUSS die API-Bereiche Domains, Postfächer, Aliase und Weiterleitungen, Quotas, DKIM, DNS-Diagnose, Rspamd, Spam-/Ham-Learning, Filterregeln, Mail Queue, Logs, Monitoring, Dienste und Funktionsprofil, Change_Sets und Apply, Drift und Reconciliation, Benutzer und Rollen, Backup und Restore, Systemstatus und DMS-Kompatibilität enthalten.
2. Die Architekturdokumentation MUSS für jede Funktion jedes API-Bereichs die Backend_Schnittstelle, die Lese- oder Schreibart, die Apply_Klasse, die benötigte Rolle, die Mindest-DMS-Version und den Nachweisstatus nach Anforderung 47 angeben.
3. FALLS für eine Funktion keine Backend_Schnittstelle ohne Verletzung von Anforderung 3 existiert, DANN MUSS die Architekturdokumentation die Funktion als „nicht umsetzbar im Zielbild“ mit Begründung kennzeichnen.
4. Die Management_API MUSS für jeden API-Bereich mit mindestens einer umsetzbaren Funktion Endpunkte bereitstellen, die im OpenAPI-Dokument dem API-Bereich zugeordnet sind.
5. Für die DMS-gestützten Funktionen der Anforderungen 16 bis 22 MUSS die Management_App immer den Capability-Status mit Begründung ausweisen. Die reale Ausführung und Datenlieferung ist bei nachgewiesener Backend_Schnittstelle verbindlich; ohne Nachweis MUSS die Funktion nach Anforderung 47.7/47.8 gesperrt oder im Prototyp ausdrücklich simuliert sein. Das hebt keine zentrale Gate-Bedingung auf und gilt nicht als erfolgreiche MVP-Implementierung einer fehlenden Funktion.

### Requirement 16: Domainverwaltung und DNS-Diagnose

> **Entscheidung ADR-001 (Projektverantwortlicher, 2026-11-28, Gate-Paket M2b):** Adressgrenze (Alternative E): Adressen und Aliase, die Teilzeichenfolge einer anderen Adresse sind oder eine enthalten, werden abgelehnt (DMS-17-Fehler bei Aliasauflösung per `grep`). Beim Bootstrap/Adopt gefundene Kollisionen sperren das Schreiben bis zur Bereinigung. Upstream: DMS 17.0.0 ist das neueste Release (Stand 2026-11-28), ohne Korrektur.

**User Story:** Als Administrator möchte ich Domains verwalten und deren DNS- und TLS-Zustand prüfen, damit Mails zugestellt und nicht als Spam eingestuft werden.

#### Acceptance Criteria

1. Die Management_API MUSS Domains auflisten und das Anlegen und Entfernen von Domains als Änderung eines Change_Set nach Anforderung 42 entgegennehmen.
2. FALLS ein Change_Set das Entfernen einer Domain enthält, die nach Anwendung des Change_Set noch Postfächer oder Aliase enthielte, DANN MUSS die Preflight_Validation das Change_Set abweisen und die Anzahl der abhängigen Postfächer und Aliase melden. Die Web_GUI MUSS beim Entfernen einer Domain nach Bestätigung durch Eingabe des Domainnamens alle Postfächer sowie alle Adress- und Catch-all-Aliase der Domain gemeinsam mit der Domain in einem atomaren Schritt vormerken (alles oder nichts); Regex-Aliase werden nicht mitentfernt, sondern gemeldet.
3. WENN ein berechtigter App_Benutzer die DKIM-Erzeugung für eine Domain vormerkt, MUSS die Apply_Engine den DKIM-Schlüssel im Apply über eine Freigegebene_Operation erzeugen, und die Management_API MUSS nach dem Apply den zu veröffentlichenden DNS-Eintrag zurückgeben.
4. WENN eine DNS-Prüfung für eine Domain angefordert wird, MUSS der Service_Layer MX-, SPF-, DKIM- und DMARC-Einträge als Operational_Action abfragen und jeden Eintrag als „korrekt“, „abweichend“ oder „fehlend“ mit Soll- und Ist-Wert bewerten.
5. WENN eine TLS-Prüfung für eine Domain angefordert wird, MUSS der Service_Layer als Operational_Action Gültigkeit, Ablaufdatum und Hostnamen-Übereinstimmung des Zertifikats für SMTP und IMAP ermitteln.
6. FALLS eine DNS- oder TLS-Abfrage nicht innerhalb von 10 Sekunden antwortet, DANN MUSS der Service_Layer den Prüfpunkt als „Zeitüberschreitung“ melden.
7. Der Integrationsnachweis MUSS klären, ob eine Domain ohne Postfach oder Alias nativ und rücklesbar darstellbar ist. Ohne diesen Nachweis MUSS die Management_App eigenständiges Anlegen leerer Domains als nicht unterstützt kennzeichnen; eine Domain mit erstem Postfach oder Alias im selben Change_Set MUSS getrennt geprüft werden.

### Requirement 17: Postfachverwaltung und Quotas

> **Entscheidung ADR-001 (Projektverantwortlicher, 2026-11-28, Gate-Paket M2b):** Quota-Schlüssel unterliegen der Adressgrenze aus Anforderung 16 (Teilzeichenfolge-Kollision).

**User Story:** Als Administrator möchte ich Postfächer mit Quotas und Passwörtern verwalten, damit ich Benutzer ohne Shell-Zugriff betreuen kann.

#### Acceptance Criteria

1. Die Management_API MUSS Postfächer auflisten und das Anlegen, Ändern und Entfernen von Postfächern als Änderung eines Change_Set entgegennehmen.
2. WENN ein Postfach zum Anlegen vorgemerkt wird, MUSS der Service_Layer die Adresse auf gültige Syntax und eine im Candidate_State verwaltete Domain prüfen.
3. FALLS die Adresse eines anzulegenden Postfachs im Actual_State oder im Candidate_State bereits als Postfach oder Alias existiert, DANN MUSS die Management_API das Vormerken mit einem Konfliktfehler abweisen.
4. WENN ein Passwort für ein Postfach vorgemerkt wird, MUSS der Service_Layer das Passwort gegen die konfigurierte Passwortrichtlinie prüfen und das Passwort nach dem Verfahren für Geheimnisse aus Anforderung 43 behandeln.
5. Der DMS_Adapter_Contract MUSS das Passwort-Hashverfahren je Backend_Schnittstelle festlegen, und für den dateibasierten DMS-Provisioner MUSS der DMS_Adapter das von DMS dokumentierte Verfahren SHA512-CRYPT verwenden, solange die Verifikation nach Anforderung 47 für die unterstützte DMS-Version kein anderes Verfahren ergibt.
6. Die Management_API MUSS für jedes Postfach Quota und den Capability-Status für die Ermittlung des Speicherverbrauchs liefern. WO ein zulässiger Integrationsweg nachgewiesen ist, MUSS sie den aktuellen Verbrauch mit Ermittlungszeitpunkt liefern; andernfalls MUSS sie ihn ohne erfundenen Zahlenwert als Unknown oder Not_Observable begründen.
7. WENN eine Quota für ein Postfach vorgemerkt wird, MUSS die Apply_Engine die Quota im Apply über eine Freigegebene_Operation an DMS übergeben.
8. WENN ein Postfach zum Entfernen vorgemerkt wird, MUSS die Web_GUI eine Bestätigung mit der Postfachadresse anfordern, und die Prüfung in der Ansicht Changes nach Anforderung 49 MUSS ausweisen, ob die Maildaten des Postfachs gelöscht oder erhalten werden. **Offener Punkt, noch nicht erfüllt:** Die Prüfung weist derzeit nur aus, dass nicht verifiziert ist, ob DMS die Maildaten löscht oder erhält.

### Requirement 18: Aliase und Weiterleitungen

> **Entscheidung ADR-001 (Projektverantwortlicher, 2026-11-28, Gate-Paket M2b):** Alias-Quellen unterliegen der Adressgrenze aus Anforderung 16; Catch-all und Regex-Aliase sind keine Adressen im Sinne dieser Grenze.

**User Story:** Als Administrator möchte ich Aliase, Weiterleitungen, Catch-all- und Regex-Aliase verwalten, damit Mails an die richtigen Empfänger gelangen.

#### Acceptance Criteria

1. Die Management_API MUSS Aliase auflisten und das Anlegen, Ändern und Entfernen nachgewiesener Aliasvarianten als Änderung eines Change_Set entgegennehmen. Einzelziele, Mehrfachempfänger und verschachtelte Aliase MÜSSEN getrennte Capabilities sein; nicht nachgewiesene Varianten MÜSSEN ohne Ausführung als nicht unterstützt beantwortet werden.
2. WO Catch-all-Aliase nachgewiesen sind, MUSS die Management_API sie für eine Domain unterstützen. Der Nachweis MUSS die Zustellung an bestehende Postfächer, Priorität expliziter Aliase, notwendige Selbsteinträge und das Verhalten bei aktivierten Quotas prüfen, statt nur das Dateiformat zu prüfen.
3. WENN ein Regex-Alias vorgemerkt wird, MUSS der Service_Layer den regulären Ausdruck auf Syntax nach der von Postfix verwendeten Regex-Variante prüfen.
4. FALLS ein Regex-Alias syntaktisch ungültig ist, DANN MUSS die Management_API das Vormerken mit einer Fehlermeldung abweisen, die die Fehlerstelle benennt.
5. FALLS ein Alias im Candidate_State eine Weiterleitungsschleife zwischen verwalteten Adressen erzeugen würde, DANN MUSS die Management_API das Vormerken mit einer Fehlermeldung abweisen, die die Schleife benennt.

### Requirement 19: Antispam, Rspamd und Learning

**User Story:** Als Administrator möchte ich Rspamd-Statistiken, Bayes-Training und Listen verwalten, damit die Spam-Erkennung nachvollziehbar und steuerbar ist.

#### Acceptance Criteria

1. WO Rspamd aktiviert und die Statistik-Schnittstelle nachgewiesen ist, MUSS die Management_API Statistiken (gescannte Nachrichten, Aktionen, Lernzustände) über diese Schnittstelle liefern; andernfalls gilt der Capability-Status nach Anforderung 15.5.
2. WO Rspamd aktiviert und die jeweilige Verwaltungsfunktion nachgewiesen ist, MUSS die Management_API Allow- und Blocklisten sowie Score-Schwellen lesen und deren Änderung als Change_Set entgegennehmen, das die Apply_Engine über den Config_Manager anwendet.
3. WENN ein berechtigter App_Benutzer Nachrichten als Spam oder Ham trainiert, MUSS der Service_Layer das Training nach Bestätigung als Operational_Action über eine Freigegebene_Operation auslösen und das Ergebnis zurückgeben.
4. WO Filterregeln über einen zulässigen Weg nachgewiesen sind, MUSS die Management_API sie lesen und deren Anlegen, Ändern und Entfernen als Change_Set entgegennehmen, das die Apply_Engine über den Config_Manager anwendet.
5. FALLS Rspamd im DMS_Container deaktiviert ist, DANN MUSS die Web_GUI den Antispam-Bereich als „nicht verfügbar: Rspamd deaktiviert“ kennzeichnen.
6. Die Architekturdokumentation MUSS automatisches Training (DMS-integriert über IMAP-Ordnerwechsel) und manuelles Training über die Web_GUI getrennt bewerten nach Integrationsweg, globalen oder benutzerspezifischen Lerndaten, Schutz gegen Doppel- und Fehltraining, Persistenz und Sicherung der Lerndaten sowie Versionsabhängigkeit des Rspamd-Backends.
7. Das Funktionsprofil MUSS das automatische Rspamd-Learning (logischer Schlüssel zum Beispiel `spam.learning.auto.enabled`, für DMS 17 `RSPAMD_LEARN=0`) initial deaktiviert führen, weil DMS bei IMAP-Ordnerwechseln in eine für alle Postfächer gemeinsame Lerndatenbank lernt.
8. WENN ein Change_Set das automatische Rspamd-Learning aktiviert, MUSS die Prüfung in der Ansicht Changes nach Anforderung 49 ausweisen, dass Trainingsaktionen jedes Postfachs die globale Lerndatenbank beeinflussen.
9. Die Roadmap MUSS die Aktivierung des automatischen Rspamd-Learning erst nach einem dokumentierten Test mit dem Zielumfang von etwa 50 Postfächern vorsehen.
10. FALLS eine Nachricht bereits mit derselben Klasse trainiert wurde, DANN MUSS der Service_Layer das erneute Training als „bereits trainiert“ melden.

### Requirement 20: Mail Queue

**User Story:** Als Administrator möchte ich wartende Nachrichten und Zustellprobleme sehen, damit ich Zustellfehler schnell erkenne.

#### Acceptance Criteria

1. Die Management_API MUSS den Capability-Status der Queue-Anzeige ausweisen. WO ein zulässiger Leseweg nachgewiesen ist, MUSS sie wartende Nachrichten mit Queue-ID, Absender, Empfänger, Größe, Alter und letztem Zustellfehler auflisten; andernfalls MUSS sie die Anzeige als nicht unterstützt begründen.
2. WO Queue-Details nachgewiesen sind, MUSS die Management_API für eine Nachricht die Fehlerdetails liefern.
3. WENN ein berechtigter App_Benutzer eine nachgewiesene Queue-Aktion (erneut zustellen, zurückhalten, freigeben, löschen) auslöst, MUSS der Service_Layer sie nach gesonderter Berechtigungsprüfung als Operational_Action über eine Freigegebene_Operation ausführen. Nicht nachgewiesene Aktionen MÜSSEN ohne Ausführung als nicht unterstützt beantwortet werden.
4. WENN eine Queue-Aktion Nachrichten löscht, MUSS die Web_GUI vor der Ausführung eine Bestätigung mit der Anzahl der betroffenen Nachrichten anfordern.

### Requirement 21: Logs

**User Story:** Als Administrator möchte ich SMTP-, IMAP-, Spam- und Sicherheitslogs durchsuchen, damit ich Probleme ohne Shell-Zugriff diagnostizieren kann.

#### Acceptance Criteria

1. Die Management_API MUSS den Capability-Status jeder Logkategorie SMTP, IMAP, Spam und Security ausweisen. WO ein zulässiger Leseweg nachgewiesen ist, MUSS sie die zugehörigen Einträge liefern; andernfalls MUSS sie die Kategorie als nicht unterstützt mit Begründung anzeigen.
2. WO Logeinträge nach Kriterium 1 zugänglich sind, MUSS die Management_API sie nach Zeitraum, Kategorie, Schweregrad und Freitext filtern.
3. WO Logeinträge nach Kriterium 1 zugänglich sind, MUSS die Management_API Logabfragen seitenweise mit einer Höchstzahl von 500 Einträgen je Seite beantworten.
4. Die Web_GUI MUSS Logwerte als Text darstellen und HTML-Inhalte in Logeinträgen maskieren.
5. Die Management_API MUSS Passwörter und Authentifizierungsgeheimnisse in Logausgaben vor der Auslieferung maskieren.
6. FALLS Logs einer Kategorie nur über die Docker-Logs des DMS_Container zugänglich sind, DANN MUSS die Architekturdokumentation einen Zugriffsweg ohne vollständigen Docker-Socket festlegen oder die betroffene Logkategorie als Einschränkung ausweisen.

### Requirement 22: Monitoring, Systemstatus und Live-Updates

**User Story:** Als Betreiber möchte ich den Zustand von DMS und Management_App auf einen Blick sehen, damit ich Störungen früh bemerke.

#### Acceptance Criteria

1. Die Management_API MUSS den Operational_State der DMS-Dienste (Postfix, Dovecot, Rspamd und weitere aktivierte Dienste), DMS-Version, Ressourcennutzung, Kompatibilitätsstatus und letzte Sicherung liefern und den Dienstzustand nach Anforderung 40 ermitteln.
2. Die Management_App MUSS einen Health-Endpunkt ohne Authentifizierung bereitstellen, der ausschließlich den Betriebszustand der Management_App ohne interne Details meldet.
3. Die Web_GUI MUSS Live-Daten ausschließlich per Server-Sent Events aktualisieren; ein automatisches Polling durch den Browser findet nicht statt.
4. SOLANGE der Browser-Tab der Web_GUI nicht sichtbar ist, MUSS die Web_GUI Live-Aktualisierungen pausieren.
5. FALLS die Verbindung zur Live-Datenquelle abbricht, DANN MUSS die Web_GUI einen Verbindungsstatus anzeigen und die Verbindung mit zunehmendem Abstand bis höchstens 60 Sekunden erneut aufbauen; nach dem Wiederaufbau MUSS sie genau eine Synchronisation ausführen.

### Requirement 23: App-Benutzer, Rollen und API-Keys

**User Story:** Als Administrator möchte ich Benutzer, Rollen und API-Keys verwalten, damit jeder nur die benötigten Rechte erhält.

#### Acceptance Criteria

1. Das Auth_Module MUSS rollenbasierte Zugriffskontrolle mit mindestens den Rollen Administrator, Operator und Lesezugriff bereitstellen.
2. Die Management_API MUSS App_Benutzer, Rollenzuordnungen und API-Keys auflisten, anlegen, ändern, deaktivieren und entfernen.
3. WENN ein API-Key angelegt wird, MUSS das Auth_Module den Schlüssel genau einmal im Klartext ausgeben und ausschließlich einen Hash speichern.
4. Das Auth_Module MUSS für jeden API-Key Rolle, Ablaufdatum und Zeitpunkt der letzten Nutzung speichern.
5. FALLS eine Anfrage eine Aktion ohne die erforderliche Berechtigung ausführt, DANN MUSS die Management_API mit HTTP-Status 403 antworten und keine Änderung vornehmen.
6. FALLS der letzte aktive Administrator deaktiviert oder entfernt werden soll, DANN MUSS die Management_API die Aktion abweisen.
7. Das Auth_Module MUSS die Berechtigungen „Konfiguration vormerken“, „Change_Set anwenden“, „Reconciliation entscheiden“ und „Operational_Action ausführen“ getrennt vergeben.
8. Das Auth_Module MUSS in der Standardzuordnung der Rolle Operator die Berechtigungen „Konfiguration vormerken“ und „Operational_Action ausführen“ und ausschließlich der Rolle Administrator zusätzlich „Change_Set anwenden“ und „Reconciliation entscheiden“ zuordnen.
9. Das Auth_Module MUSS Änderungen an App_Benutzern, Rollen, API-Keys, Sessions und Einstellungen der Management_App nach Anforderung 42, Kriterium 12 direkt ohne Change_Set anwenden.
10. WENN eine sicherheitskritische Änderung (Rollen- oder Rechteänderung, Erzeugung eines API-Keys, Änderung einer Sicherheitseinstellung der Management_App) angefordert wird, MUSS das Auth_Module vor der Ausführung die Berechtigung prüfen und eine zusätzliche Bestätigung durch erneute Authentifizierung des handelnden App_Benutzers verlangen.
11. FALLS die erneute Authentifizierung nach Kriterium 10 fehlschlägt oder ausbleibt, DANN MUSS das Auth_Module die sicherheitskritische Änderung ohne Wirkung abweisen und den Versuch nach Anforderung 26 auditieren.

### Requirement 24: Authentifizierung, Sessions und Brute-Force-Schutz

**User Story:** Als Sicherheitsverantwortlicher möchte ich sichere Anmeldung und Sessions, damit Konten nicht übernommen werden können.

#### Acceptance Criteria

1. Das Auth_Module MUSS Passwörter von App_Benutzern mit einem gesalzenen, langsamen Hashverfahren (zum Beispiel PBKDF2-HMAC-SHA256 nach justUp!-Vorbild oder scrypt) mit dokumentierten Parametern speichern.
2. Das Auth_Module MUSS Session-Cookies mit den Attributen `HttpOnly`, `Secure` bei HTTPS und `SameSite=Strict` oder `SameSite=Lax` setzen.
3. WENN sich ein App_Benutzer anmeldet, MUSS das Auth_Module eine neue Session-ID ausstellen.
4. WENN sich ein App_Benutzer abmeldet, MUSS das Auth_Module die Session serverseitig ungültig machen.
5. FALLS für ein Konto oder eine Quell-IP innerhalb von 15 Minuten 5 fehlgeschlagene Anmeldungen auftreten, DANN MUSS das Auth_Module weitere Anmeldeversuche für dieses Konto oder diese Quell-IP für mindestens 15 Minuten abweisen.
6. Das Auth_Module MUSS Anmeldedaten mit zeitkonstantem Vergleich prüfen.

### Requirement 25: Web-Sicherheit

**User Story:** Als Sicherheitsverantwortlicher möchte ich Schutz gegen CSRF, XSS und Missbrauch, damit die Web_GUI keine Angriffsfläche auf den Mailserver öffnet.

#### Acceptance Criteria

1. WENN eine zustandsändernde Anfrage mit Session-Authentifizierung eingeht, MUSS die Management_App ein gültiges CSRF-Token und einen zum Host passenden Origin-Header verlangen.
2. FALLS das CSRF-Token fehlt oder ungültig ist, DANN MUSS die Management_App die Anfrage mit HTTP-Status 403 abweisen.
3. Die Management_App MUSS eine Content-Security-Policy ohne `unsafe-inline` und ohne `unsafe-eval` für Skripte setzen.
4. Die Web_GUI MUSS alle dynamischen Werte über Jinja2-Autoescaping ausgeben.
5. Die Management_App MUSS Anfragen je Client und Endpunktgruppe nach konfigurierbaren Grenzwerten begrenzen und Überschreitungen mit HTTP-Status 429 beantworten.
6. Die Management_App MUSS die Größe von Anfragekörpern begrenzen und Überschreitungen mit HTTP-Status 413 beantworten.
7. Die Management_App MUSS Sicherheitsheader (`X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options` oder `frame-ancestors`) auf allen Antworten setzen.
8. Die Architekturdokumentation MUSS die `style-src`-Regel der Content-Security-Policy für die von Chart.js und GridStack.js gesetzten Inline-Styles festlegen und entweder die benötigten Inline-Styles mit dokumentiertem Restrisiko zulassen oder eine Umsetzung ohne Inline-Styles beschreiben, und die Management_App MUSS dabei `script-src` nach Kriterium 3 ohne `unsafe-inline` und ohne `unsafe-eval` belassen.

### Requirement 26: Audit-Logging

**User Story:** Als Sicherheitsverantwortlicher möchte ich jede administrative Aktion nachvollziehen, damit Änderungen zuordenbar sind.

#### Acceptance Criteria

1. WENN über Management_API oder Web_GUI eine schreibende Aktion, ein Vormerken, ein Verwerfen, ein Apply, eine Reconciliation-Entscheidung oder eine Operational_Action ausgeführt wird, MUSS das Audit_Log Zeitpunkt (UTC), handelnden App_Benutzer oder API-Key, Quell-IP, Aktion, Zielobjekt, Change_Set-ID soweit vorhanden und Ergebnis speichern.
2. WENN die Apply_Engine ein Change_Set ausführt, MUSS das Audit_Log den bestätigenden App_Benutzer oder API-Key getrennt vom Ersteller des Change_Set speichern.
3. Das Audit_Log MUSS Passwörter, Passwort-Hashes, private DKIM-Schlüssel und API-Key-Klartexte ausschließen.
4. Die Management_API MUSS das Audit_Log für berechtigte App_Benutzer gefiltert nach Zeitraum, Akteur, Aktion und Change_Set bereitstellen.
5. Die Management_API MUSS ohne Endpunkte zum Ändern oder Löschen einzelner Audit_Log-Einträge auskommen.
6. FALLS ein Audit_Log-Eintrag nicht geschrieben werden kann, DANN MUSS der Service_Layer die zugehörige Aktion abbrechen und einen Fehler zurückgeben.

### Requirement 27: Umgang mit Geheimnissen

**User Story:** Als Sicherheitsverantwortlicher möchte ich, dass Passwörter und DKIM-Schlüssel geschützt sind, damit ein Lesezugriff auf die Oberfläche keine Geheimnisse offenlegt.

#### Acceptance Criteria

1. Die Management_API MUSS private DKIM-Schlüssel in keiner Antwort ausgeben.
2. Die Management_App MUSS Postfach-Passwörter ausschließlich während der Anfrage im Speicher halten und danach nur den Ziel-Hash speichern. Private Schlüssel dürfen ausschließlich in den für DMS nötigen, zugriffsgeschützten nativen Schlüsseldateien und verschlüsselt in Sicherungen persistieren; Change_Sets und Desired_State_Snapshots MÜSSEN dafür Referenzen oder Fingerprints verwenden. Journals, Audit, Logs, API-Antworten und allgemeine JSON-Exporte MÜSSEN Schlüsselmaterial ausschließen; geheime Inhalte in Konfigurations_Snapshots MÜSSEN verschlüsselt sein.
3. Die Management_App MUSS in Change_Sets gespeicherte Passwort-Hashes in keiner API-Antwort und keiner Web_GUI-Ansicht ausgeben und im Configuration_Diff ausschließlich die Tatsache der Passwortänderung anzeigen.
4. Der Management_Container MUSS Dateien mit privaten Schlüsseln und Geheimnissen mit Dateirechten speichern, die nur dem Dienstbenutzer Lesezugriff erlauben.
5. Die Management_App MUSS den Signaturschlüssel für Sessions aus einer Umgebungsvariable, einer Secret-Datei oder einer vom Erststart erzeugten Schlüsseldatei (Verzeichnis `DMS_MANAGER_SECRETS_DIR`) lesen und den Start verweigern, wenn aus keiner dieser Quellen ein Schlüssel verfügbar ist.

### Requirement 28: Backup-Mechanik, Restore und Export

**User Story:** Als Betreiber möchte ich Verwaltungsdaten und Konfiguration sichern und wiederherstellen, damit Updates und Fehler beherrschbar bleiben.

#### Acceptance Criteria

1. WENN ein berechtigter App_Benutzer eine Sicherung auslöst, MUSS der Backup_Service eine Sicherung der gewählten Ebene nach Anforderung 46 mit Prüfsumme erstellen.
2. WENN eine Sicherung erstellt wurde, MUSS der Backup_Service die Prüfsumme der Sicherung verifizieren und das Ergebnis protokollieren.
3. WENN ein berechtigter App_Benutzer eine Wiederherstellung auslöst, MUSS der Backup_Service die Prüfsumme und die Kompatibilität der Sicherung prüfen, bevor Daten ersetzt werden.
4. FALLS die Prüfung nach Kriterium 3 fehlschlägt, DANN MUSS der Backup_Service die Wiederherstellung abbrechen und den bestehenden Zustand unverändert lassen.
5. Die Management_API MUSS Domains, Postfächer ohne Passwörter, Aliase, Rollen und Einstellungen in einem dokumentierten JSON-Format exportieren, das DMS-Konfigurationsobjekte und Verwaltungsdaten getrennt kennzeichnet. Der Import von DMS-Objekten MUSS ausschließlich ein persistentes Change_Set mit Vorschau erzeugen; produktive Objekte dürfen weder direkt in SQLite noch ohne regulären Apply in DMS entstehen. Rollen und App-Einstellungen MÜSSEN die regulären Berechtigungs- und Re-Auth-Prüfungen durchlaufen.
6. FÜR ALLE gültigen Exportdokumente MUSS Import, anschließender Export des daraus erzeugten Importplans und erneutes Einlesen dieselben exportierbaren fachlichen Daten ergeben. Laufzeit-IDs, Zeitstempel und nicht exportierte Geheimnisse gehören nicht zur Äquivalenz. Fehlende Postfach-Passwörter MÜSSEN als offene Voraussetzung markiert werden und den Apply einer Neuanlage bis zur sicheren Ergänzung sperren; ein JSON-Round-Trip beweist keine produktive Wiederherstellung.
7. Die Architekturdokumentation MUSS das Restore-Verfahren für Management_Backup und DMS_Backup getrennt Schritt für Schritt beschreiben.

### Requirement 29: Updatefähigkeit und Kompatibilitätsprüfung

**User Story:** Als Betreiber möchte ich DMS und Management_App unabhängig aktualisieren, damit ich Updates sicher einspielen kann.

#### Acceptance Criteria

1. Das Zielrepository MUSS die Management_App unabhängig von DMS versionieren.
2. WENN ein Betreiber eine Kompatibilitätsprüfung für eine Ziel-DMS-Version anfordert, MUSS die Management_App die Ziel-Version gegen die Capability_Matrix und die vorhandenen DMS_Adapter-Implementierungen prüfen und betroffene Funktionen auflisten.
3. WENN eine Kompatibilitätsprüfung für eine Ziel-DMS-Version läuft, MUSS die Management_App ausweisen, ob persistente Zustände laut DMS-Dokumentation migriert werden müssen (zum Beispiel Rspamd-Lerndaten beim Übergang von Redis zu Valkey).
4. Die Architekturdokumentation MUSS ein Updateverfahren beschreiben, das vor einem DMS-Update ein Management_Backup und ein DMS_Backup nach Anforderung 46 sowie eine Kompatibilitätsprüfung nach Kriterium 2 vorsieht.
5. Die CI_Pipeline MUSS Contract- und Integrationstests nach den Anforderungen 39 und 48 gegen jede in der Capability_Matrix als unterstützt geführte DMS-Version ausführen.
6. Die Architekturdokumentation MUSS ohne Zusage zur Unterstützung künftiger, nicht getesteter DMS-Versionen auskommen.
7. FALLS eine DMS-Operation nach einem Update fehlschlägt, DANN MUSS die Management_App die Operation, die erkannte DMS-Version, die Backend_Schnittstelle und die bereinigte Fehlermeldung in einer Diagnoseansicht anzeigen.

### Requirement 30: Unabhängigkeit und Ressourcenrahmen

**User Story:** Als Betreiber möchte ich eine Plattform ohne Lock-in und ohne unnötige Dienste, damit Betrieb und Kosten überschaubar bleiben.

#### Acceptance Criteria

1. Die Management_App MUSS ohne Lizenzaktivierung, Telemetrie an Dritte und externe SaaS-Dienste vollständig funktionsfähig sein.
2. Die Management_App MUSS ohne künstliche Begrenzungen der Anzahl von Domains, Postfächern, Aliasen oder App_Benutzern auskommen.
3. WENN die Management_App 50 Postfächer über 5 Domains mit 200 Aliasen verwaltet, MUSS die Management_API Listenanfragen innerhalb von 500 Millisekunden beantworten (gemessen ohne DMS-Antwortzeit).
4. Der Compose_Stack MUSS im Zielbild höchstens die in Anforderung 4 festgelegten Container enthalten.

### Requirement 31: Layout und Designsystem der Web_GUI

**User Story:** Als Administrator möchte ich eine kompakte, konsistente und eigenständige Oberfläche, damit ich effizient arbeiten kann.

#### Acceptance Criteria

1. Die Web_GUI MUSS Sidebar, Topbar, Navigation, Layout, Statusindikatoren, Pending-Changes-Indikator nach Anforderung 49 und Benachrichtigungsbereich nach der Stalwart Web UI gestalten; justUp! bleibt die technische und architektonische Referenz.
2. Die Architekturdokumentation MUSS das Designsystem mit Farbtokens, Typografie, Abständen, Komponenten (Tabellen, Formulare, Modals, Statusbadges, Diagramme, Benachrichtigungen, Diff-Darstellung) und Zuständen beschreiben.
3. Die Web_GUI MUSS einen Light- und einen Dark-Mode bereitstellen und die Auswahl des App_Benutzers speichern.
4. Die Web_GUI MUSS bei Viewport-Breiten von 360 Pixel bis 1920 Pixel ohne horizontales Scrollen der Seite bedienbar sein.
5. Die Web_GUI MUSS Formulare, Tabellen und Modals in allen Ansichten aus gemeinsamen Jinja2-Komponenten erzeugen.
6. Die Web_GUI MUSS für Text und Bedienelemente ein Kontrastverhältnis von mindestens 4,5:1 in Light- und Dark-Mode einhalten.
7. Die Web_GUI MUSS alle Bedienelemente per Tastatur erreichbar machen und einen sichtbaren Fokus anzeigen.
8. Die Web_GUI MUSS den Produktnamen „DMS Manager“ anzeigen.
9. Die Stalwart Web UI MUSS als primäre visuelle und UX-Referenz für die gesamte Oberfläche gelten: Farben, Typografie, Abstände, Light-/Dark-Mode, Tabellen, Formulare, Dialoge, Karten, Statusanzeigen und responsive Verhaltensweisen. Die eigenständige Umsetzung MUSS Anforderung 6 und die Lizenzgrenze aus Anforderung 2 einhalten; React, Tailwind und andere Stalwart-spezifische Frontend-Technologien werden nicht übernommen.
10. Das Designsystem MUSS DMS-gerechte Anpassungen von Navigation, Seitenstruktur, Komponenten und Interaktionen zulassen. Die Abnahme MUSS visuelle Konsistenz und die Erfüllung der DMS-Aufgaben prüfen; Stalwart-Funktionen und Pixelgleichheit dürfen keine zusätzlichen Abnahmekriterien bilden.

### Requirement 32: Verwaltungsansichten der Web_GUI

**User Story:** Als Administrator möchte ich für jeden Verwaltungsbereich eine eigene Ansicht, damit ich alle Aufgaben in der Oberfläche erledigen kann.

#### Acceptance Criteria

1. Die Web_GUI MUSS eine Dashboard-Ansicht mit Serverstatus, Anzahl der Postfächer und Domains, Zustellstatistik, Queue-Umfang, Spam-Statistik, offenen Change_Sets, erkannter Drift sowie Fehlern und Warnungen bereitstellen.
2. Die Web_GUI MUSS eine Domain-Ansicht mit Domainverwaltung, DKIM, SPF, DMARC, MX sowie TLS- und DNS-Prüfung bereitstellen.
3. Die Web_GUI MUSS eine Postfach-Ansicht mit Anlegen, Ändern, Entfernen, Quotas, Passwortänderung, Speicherverbrauch und Berechtigungen bereitstellen.
4. Die Web_GUI MUSS eine Alias-Ansicht mit Weiterleitungen, Catch-all, Regex-Aliasen und Empfängern bereitstellen.
5. Die Web_GUI MUSS eine Antispam-Ansicht mit Rspamd-Statistik, Bayes-Training, Allow- und Blocklisten, Scores, Filterregeln und Lernzuständen bereitstellen.
6. Die Web_GUI MUSS eine Mail-Queue-Ansicht mit wartenden Nachrichten, Zustellproblemen, Fehlerdetails und autorisierten Aktionen bereitstellen.
7. Die Web_GUI MUSS eine Log-Ansicht für SMTP-, IMAP-, Spam- und Security-Logs mit Suche, Filter und Detailansicht bereitstellen.
8. Die Web_GUI MUSS eine System-Ansicht mit DMS-Version, Service-Health, der Unteransicht „System → Services“ nach Anforderung 40, Ressourcen, Kompatibilität, Backups und Konfiguration bereitstellen.
9. Die Web_GUI MUSS eine Administrations-Ansicht mit App_Benutzern, Rollen, API-Keys sowie Sicherheits- und Systemeinstellungen bereitstellen.
10. Die Web_GUI MUSS Bedienelemente für Aktionen, für die der angemeldete App_Benutzer keine Berechtigung hat, ausblenden oder deaktivieren.
11. Die Web_GUI MUSS Teilaktualisierungen per HTMX ausführen und keinen globalen Anwendungszustand im Browser außer Theme-Auswahl und UI-Präferenzen halten.
12. Die Web_GUI MUSS genau eine Ansicht Changes (`/ui/changes`) nach Anforderung 49 bereitstellen, die Änderungsliste, Prüfung und Apply, Ergebnisse und Abweichungen zusammenfasst; getrennte Seiten für Review, Apply-Status oder Drift DÜRFEN NICHT bestehen.
13. WENN in einer Verwaltungsansicht eine Konfigurationsänderung abgeschickt wird, MUSS die Web_GUI die Änderung in das offene Change_Set des angemeldeten App_Benutzers vormerken, sie als vorgemerkt kennzeichnen und die Anzahl im Pending-Changes-Indikator nach Anforderung 49, Kriterium 1 ohne Neuladen der Seite aktualisieren; DMS bleibt bis zur Bestätigung nach Anforderung 49, Kriterium 7 unverändert.
14. Die Web_GUI MUSS die Inhalte der Dashboard-Ansicht nach Kriterium 1 als Dashboard_Kacheln nach Anforderung 50 und die Zeitreihen ihrer Diagramm_Kacheln nach Anforderung 51 bereitstellen.
15. Alle Verwaltungsansichten einschließlich der Ansicht Changes mit Änderungsliste, Configuration_Diff, Apply, Ergebnissen, Abweichungen und Reconciliation MÜSSEN in das gemeinsame Stalwart-orientierte Designsystem nach Anforderung 31 integriert sein. DMS-spezifische Ansichten dürfen neue, konsistente Komponenten und Interaktionsmuster verwenden, auch wenn Stalwart keine Entsprechung bietet.

### Requirement 33: Interaktiver Prototyp

**User Story:** Als Projektverantwortlicher möchte ich einen ausführbaren, navigierbaren Prototyp, damit Architektur und Design an einem lauffähigen Artefakt geprüft werden können.

#### Acceptance Criteria

1. Der Prototyp MUSS mit FastAPI, Jinja2, HTMX, Bootstrap 5, Vanilla JS und SQLite-Demodaten umgesetzt sein und mit einem dokumentierten Befehl lokal und per Docker Compose startbar sein.
2. Der Prototyp MUSS alle Ansichten aus Anforderung 32 über die Navigation erreichbar bereitstellen.
3. Der Prototyp MUSS die Management_API mit OpenAPI-Dokument und interaktiver API-Dokumentation bereitstellen.
4. Der Prototyp MUSS jede simulierte Funktion in der Web_GUI mit einer Simulationsmarkierung und nicht real angebundene Ansichten wie „System → Services“ als Konzeptvorschau kennzeichnen.
5. Die Management_API des Prototyps MUSS in Antworten simulierter Funktionen ein Feld oder einen Header enthalten, der die Antwort als simuliert ausweist.
6. WO der Prototyp mit einem realen DMS_Container verbunden ist, MUSS der Prototyp für real angebundene Funktionen ohne Simulationsmarkierung auskommen.
7. WENN der Prototyp mit leerer Datenbank startet, MUSS der Prototyp Demodaten mit mindestens 3 Domains, 50 Postfächern und 20 Aliasen anlegen.
8. Der Prototyp MUSS die Sicherheitsanforderungen 24 und 25 auch im Demobetrieb anwenden.
9. Der Prototyp MUSS den Ablauf Vormerken, Review, Apply, Drift-Anzeige und Reconciliation nach den Anforderungen 42 bis 44 und 49 mit dem simulierten DMS_Adapter navigierbar abbilden.
10. FALLS für eine Funktion kein Integrationsweg nach Anforderung 47 nachgewiesen ist, DANN MUSS der Prototyp die Funktion als simuliert oder nicht unterstützt kennzeichnen.
11. Die Prototyp-Abnahme MUSS die gesamte Oberfläche gegen die Stalwart-Referenz prüfen, einschließlich Navigation, Tabellen, Formularen, Dialogen, Light-/Dark-Mode und mobilen Ansichten; eine Prüfung ausschließlich der Dashboard-Karten genügt nicht.

### Requirement 34: Container-Image und Deployment

**User Story:** Als Betreiber möchte ich ein schlankes, reproduzierbares Image mit sicherem Betrieb, damit Deployment und Updates verlässlich sind.

#### Acceptance Criteria

1. Das Zielrepository MUSS ein Multi-Stage-Dockerfile enthalten, dessen Runtime-Stufe auf einem schlanken Python-3.14-Image (Zielversion nach Anforderung 5, Kriterium 2) basiert und keine Build-Werkzeuge enthält.
2. Das Zielrepository MUSS die Basis-Images des Dockerfiles über Digest oder feste Version referenzieren.
3. Die CI_Pipeline MUSS das Image des Management_Container für linux/amd64 und linux/arm64 bauen.
4. Der Compose_Stack MUSS persistente Volumes für die SQLite-Datenbank, die Sicherungen und die geteilte DMS-Konfiguration definieren.
5. Der Compose_Stack MUSS für Management_Container und DMS_Container Healthchecks definieren.
6. Der Management_Container MUSS die Management_App als nicht privilegierten Benutzer mit `cap_drop: ALL`, `no-new-privileges` und nur den in der Architekturdokumentation begründeten zusätzlichen Capabilities ausführen. Der Management_Container erhält keine zusätzliche Capability, keinen Entrypoint-Wechsel des Benutzers und kein `gosu`; die Eigentümerrechte seiner Datenverzeichnisse setzt der einmalige Job `dms-prepare`, der als einziger `CAP_CHOWN` erhält (Anforderung 52, Kriterium 26).
7. WENN der Management_Container ein SIGTERM erhält, MUSS die Management_App laufende Anfragen innerhalb der konfigurierten Grace Period abschließen, einen laufenden Apply nach Anforderung 43 als unterbrochen protokollieren, die SQLite-Datenbank konsistent schließen und sich beenden.
8. Der Compose_Stack MUSS den Management_Container über ein internes Management-Netz mit dem DMS_Container verbinden und am Management_Container nur den HTTP(S)-Port veröffentlichen. Der DMS_Container MUSS die benötigten SMTP-, Submission- und IMAP-Ports separat veröffentlichen und für Mailzustellung und DNS über einen eigenen Netzpfad ausgehend erreichbar sein; Rspamd-Controller und Verwaltungswege MÜSSEN unveröffentlicht bleiben.

### Requirement 35: Qualitätssicherung und CI

**User Story:** Als Entwickler möchte ich automatisierte Prüfungen nach justUp!-Vorbild, damit Fehler und Sicherheitsprobleme vor einem Release erkannt werden.

#### Acceptance Criteria

1. Die CI_Pipeline MUSS Ruff (Lint und Format-Prüfung), pytest, Node-Tests, ESLint, Stylelint und Playwright-Tests ausführen.
2. Die CI_Pipeline MUSS pytest mit der Mindestversion Python 3.14 und der Zielversion Python 3.14 nach Anforderung 5 ausführen.
3. Die CI_Pipeline MUSS Security- und Dependency-Scans für Python-Abhängigkeiten, Node-Dev-Abhängigkeiten und das Container-Image ausführen.
4. Die CI_Pipeline MUSS Integrationstests gegen einen DMS_Container mit dem offiziellen Image ausführen.
5. Die CI_Pipeline MUSS die Contract-, State-, Staging-, Apply-, Deployment- und Recovery-Tests nach Anforderung 48 ausführen.
6. FALLS eine Prüfung nach Kriterium 1 bis 5 fehlschlägt, DANN MUSS die CI_Pipeline den Lauf als fehlgeschlagen markieren.
7. Das Zielrepository MUSS Entwicklungswerkzeuge in festen Versionen pinnen.
8. Das Zielrepository MUSS eine `AGENTS.md` mit Regeln enthalten, die aus `/opt/justup/AGENTS.md` nach technischer Prüfung übernommen oder angepasst wurden.
9. Die Architekturdokumentation MUSS eine Test- und CI-Strategie mit Testebenen (Unit, Property-basiert, Contract, Integration, Browser), Testumfang je Ebene und zugehörigen Workflows beschreiben.

### Requirement 36: Arbeitsprozess und Phasen

**User Story:** Als Projektverantwortlicher möchte ich ein phasenweises Vorgehen, damit jede Phase auf belegten Ergebnissen der vorherigen aufbaut.

#### Acceptance Criteria

1. Das Projekt MUSS in den Phasen Codeanalyse, Integrationsnachweis nach Anforderung 47, Architekturentscheidung, API-Konzept, Designsystem, Prototyp und Roadmap in dieser Reihenfolge durchgeführt werden.
2. WENN eine Phase abgeschlossen wird, MUSS die Architekturdokumentation das Ergebnis der Phase mit Verweis auf die erzeugten Artefakte festhalten.
3. Das API-Konzept MUSS Public_API_Contract, DMS_Adapter_Contract, Canonical_Domain_Model, Settings_Registry, Zustandsmodell, Integrationsverträge und OpenAPI-Dokument umfassen und die Vertragsartefakte im Vertragsverzeichnis ablegen.
4. SOLANGE der Integrationsnachweis nach Anforderung 47 nicht bestanden ist, MUSS das Projekt die vollständige Implementierung von Management_API und Web_GUI für DMS-gestützte Funktionen zurückstellen.

### Requirement 37: Priorisierte Roadmap

**User Story:** Als Projektverantwortlicher möchte ich eine priorisierte Roadmap, damit Umsetzung und Risiken planbar sind.

#### Acceptance Criteria

1. Die Architekturdokumentation MUSS eine Roadmap mit den Stufen Integrationsnachweis, MVP und Erweiterungen enthalten.
2. Die Roadmap MUSS jedem Eintrag Priorität, Abhängigkeiten, Risiken und überprüfbare Abnahmekriterien zuordnen.
3. Die Roadmap MUSS für das MVP mindestens Domains, Postfächer, Aliase, Quotas, DKIM, DNS-Diagnose, Systemstatus, Kompatibilitätsprüfung, App-Benutzer mit Rollen, Audit-Logging, Change_Sets mit Staging, Apply_Engine, Drift-Erkennung mit manueller Reconciliation, Deployment_Export sowie Management_Backup und DMS_Backup mit Restore enthalten oder deren Ausschluss begründen.
4. Die Roadmap MUSS jedes Risiko mit Eintrittswahrscheinlichkeit, Auswirkung und Gegenmaßnahme beschreiben.
5. Die Roadmap MUSS den Integrationsnachweis nach Anforderung 47 als ersten Meilenstein führen und jeden MVP-Eintrag mit DMS-Anbindung vom Ergebnis des Integrationsnachweises abhängig machen.
6. Die Roadmap MUSS die offenen technischen Risiken aus dem Einleitungsabschnitt „Offene Architekturfragen und technische Risiken“ als Risiken führen.
7. Die Roadmap MUSS einen Eintrag, dessen Integration nach Anforderung 47, Kriterium 10 fehlgeschlagen oder nicht nachgewiesen ist, bis zum Nachweis der tatsächlichen Anbindung als offen führen, und die Abnahme MUSS einen solchen Eintrag als nicht erledigt werten.

### Requirement 38: Vollständigkeit der Ergebnisartefakte

**User Story:** Als Projektverantwortlicher möchte ich alle erwarteten Ergebnisse an einer definierten Stelle, damit die Abnahme prüfbar ist.

#### Acceptance Criteria

1. Das Zielrepository MUSS die Ergebnisse technische Bestandsaufnahme, Integrationsnachweis, begründete Container-Architektur, Contract-First-API- und Adapterkonzept, Zustandsmodell, DMS-Funktions- und Kompatibilitätsmatrix, GUI-Designsystem, interaktiven Prototyp, Sicherheits-, Deployment- und Updatekonzept, Backup- und Recovery-Konzept, Test- und CI-Strategie und priorisierte Roadmap enthalten.
2. Die Architekturdokumentation MUSS in der Design-Phase zusätzlich ein Zustands- und Datenzustandsdiagramm (Desired_State, Actual_State, Candidate_State, Running_Configuration, Operational_State), ein Architekturdiagramm (Public_API_Contract, Service_Layer, Apply_Engine, DMS_Adapter), den Change_Set-Lebenszyklus, die Spezifikation der Settings_Registry, das Contract-First-API-Konzept, das Integrations- und Deployment-Sicherheitskonzept und eine Testmatrix für die Anforderungen 39 bis 49 enthalten.
3. Die Architekturdokumentation MUSS ein Inhaltsverzeichnis enthalten, das jedes Ergebnis aus Kriterium 1 und 2 mit seinem Ablageort verknüpft.
4. Das Sicherheitskonzept MUSS jede Sicherheitsanforderung aus den Anforderungen 11, 12, 23 bis 27, 43, 44 und 45 der umsetzenden Komponente und dem zugehörigen Test zuordnen.
5. Das Sicherheitskonzept MUSS angeben, welche Sicherheitsmechanismen aus Referenzprojekt_justUp (zum Beispiel `app/middleware/csrf.py`, `app/middleware/security_headers.py`, `app/middleware/body_limit.py`, Login-Attempt-Sperre) übernommen, angepasst oder verworfen werden, jeweils mit Begründung.
6. Die Architekturdokumentation MUSS jede nicht verifizierte DMS-Schnittstelle als offenes technisches Risiko mit betroffenen Anforderungen führen.

### Requirement 39: Contract-First-API und DMS-Adapter-Abstraktion

**User Story:** Als Architekt möchte ich getrennte, stabile Verträge für die öffentliche API und die DMS-Anbindung, damit neue DMS-Versionen nur Adapter-Anpassungen erfordern.

#### Acceptance Criteria

1. Das Zielrepository MUSS einen Public_API_Contract und einen davon getrennten DMS_Adapter_Contract als Vertragsartefakte nach Anforderung 10 führen.
2. Der Public_API_Contract MUSS Endpunkte, Anfrage- und Antwortschemas, Fehlercodes, Authentifizierung, Berechtigungen, Versionierungsregeln und das OpenAPI-Dokument festlegen.
3. Der Public_API_Contract MUSS ausschließlich logische Schlüssel und Datentypen des Canonical_Domain_Model verwenden, ohne DMS-Parameternamen, DMS-Dateiformate, DMS-Pfade oder DMS-Kommandos.
4. Der DMS_Adapter_Contract MUSS für jede Freigegebene_Operation Name, Parameterschema, Capability-Anforderungen, Semantik, Ergebnistyp, Fehlerverhalten mit Fehlercodes, benötigte Rolle, Sicherheitsanforderungen, Zeitbegrenzung, Apply_Klasse und Mindest-DMS-Version festlegen.
5. Der DMS_Adapter_Contract MUSS Operationen ohne Festlegung auf DMS-Parameternamen und DMS-Dateiformate beschreiben, und die Zuordnung zu versionsabhängigen Parameternamen, Pfaden, Werteformaten und Kommandos MUSS ausschließlich in der versionsspezifischen DMS_Adapter-Implementierung stehen.
6. Web_GUI, Management_API, Service_Layer, Persistence_Layer und Change_Sets MÜSSEN Einstellungen ausschließlich über Logische_Schlüssel des Canonical_Domain_Model ansprechen (zum Beispiel `spam.greylisting.enabled = true`).
7. WENN der DMS_Adapter eine Einstellung an DMS übergibt, MUSS der DMS_Adapter den Logischen_Schlüssel in die versionsspezifische DMS-Darstellung übersetzen (zum Beispiel für DMS 17 `spam.greylisting.enabled = true` in `RSPAMD_GREYLISTING=1`).
8. WENN der DMS_Adapter einen DMS-Zustand ausliest, MUSS der DMS_Adapter den Zustand in Logische_Schlüssel zurückübersetzen und nicht zurückübersetzbare Werte als Unknown kennzeichnen.
9. FÜR ALLE als rücklesbar gekennzeichneten Einstellungen der Settings_Registry MUSS die Übersetzung in die DMS-Darstellung und die anschließende Rückübersetzung den ursprünglichen Wert ergeben (Round-Trip-Eigenschaft je unterstützter DMS-Version).
10. WENN eine DMS-Version einen Parameternamen oder ein Werteformat bei gleicher Semantik ändert, MUSS die Anpassung auf den DMS_Adapter beschränkt bleiben, ohne Änderung an Web_GUI, Public_API_Contract oder gespeicherten Change_Sets.
11. FALLS eine DMS-Version die Semantik einer Einstellung ändert, DANN MUSS der DMS_Adapter_Contract die Änderung als Semantikänderung mit eigener Behandlung (neuer Logischer_Schlüssel, Migration oder Apply_Klasse Unsupported) ausweisen statt als Umbenennung.
12. Die Settings_Registry MUSS jede verwaltete Einstellung typisiert mit Logischer_Schlüssel, Datentyp, Beschreibung, Validierungsregeln, zulässigen Werten, Abhängigkeiten, benötigten Berechtigungen, Sensitivität, zugehörigen Capabilities, Apply_Klasse und Rücklesbarkeit des tatsächlichen Zustands führen.
13. FALLS eine Änderung eine Einstellung betrifft, die nicht in der Settings_Registry geführt ist, DANN MUSS der Service_Layer das Vormerken abweisen.
14. Die Management_App MUSS für jede in der Capability_Matrix als unterstützt geführte DMS-Version oder Versionsfamilie eine getestete DMS_Adapter-Implementierung enthalten, die Capabilities deklariert, Logische_Schlüssel übersetzt und zurückübersetzt, nicht unterstützte Operationen ausdrücklich als Unsupported meldet, die Apply_Klasse je Änderung bestimmt und fachliche von technischen Fehlern nach Anforderung 11 trennt.
15. WENN die CI_Pipeline läuft, MUSS die CI_Pipeline für jede unterstützte DMS-Version Contract-Tests gegen das jeweilige offizielle DMS-Image ausführen, die Zuordnungen, Rückübersetzung, deklarierte Capabilities, Validierung, Fehlerverhalten, Kompatibilität des Public_API_Contract und die Ausführung der dokumentierten Backend-Operationen prüfen.

### Requirement 40: DMS-Dienstkonfiguration und Funktionsprofile

**User Story:** Als Betreiber möchte ich festlegen, welche im DMS-Image enthaltenen Dienste laufen, damit der Mailserver nur benötigte Prozesse betreibt, ohne die Upgradefähigkeit zu gefährden.

#### Acceptance Criteria

1. Die Management_App MUSS DMS-Dienste ausschließlich über dokumentierte Konfigurationsmechanismen des unveränderten DMS-Images aktivieren und deaktivieren, ohne Pakete zu entfernen oder reduzierte Images zu verwenden.
2. Die Management_App MUSS ein versioniertes Funktionsprofil führen, das für jeden verwalteten DMS-Dienst den gewünschten Zustand Aktiviert oder Deaktiviert über Logische_Schlüssel der Settings_Registry festlegt.
3. Der DMS_Adapter MUSS jeden vom Funktionsprofil verwalteten Dienst in der Deployment_Konfiguration ausdrücklich setzen, statt sich auf versionsabhängige Defaults zu verlassen.
4. WENN ein Dienstzustand geändert wird, MUSS der Service_Layer die Änderung als Change_Set vormerken.
5. FALLS eine vorgemerkte Dienständerung eine Abhängigkeit verletzt (zum Beispiel Deaktivierung von OpenDKIM ohne DKIM-Signierung durch Rspamd), DANN MUSS die Preflight_Validation das Change_Set mit Benennung der Abhängigkeit abweisen.
6. Die Architekturdokumentation MUSS folgendes Startprofil als technischen Ausgangspunkt je unterstützter DMS-Version verifizieren und das Ergebnis in der Capability_Matrix festhalten: Postfix, Dovecot (IMAP) und TLS aktiviert; dokumentierte Postfix-Schutzfunktionen wie Postscreen nach Eignungsprüfung; Rspamd aktiviert; Amavis, SpamAssassin und Postgrey deaktiviert; OpenDKIM und OpenDMARC deaktiviert, sofern Rspamd DKIM und DMARC übernimmt; Policyd-SPF deaktiviert, soweit Rspamd SPF abdeckt; Rspamd-Greylisting konfigurierbar.
7. Der Compose_Stack MUSS das Valkey- oder Redis-Backend von Rspamd ausschließlich über den von DMS unterstützten Mechanismus innerhalb des DMS_Container bereitstellen, ohne separaten Container.
8. Die Architekturdokumentation MUSS ClamAV, Fail2ban, ManageSieve und POP3 als optionale Dienste und Fetchmail, Getmail sowie externe LDAP-Anbindung als standardmäßig nicht benötigt führen.
9. Der DMS_Adapter MUSS Variablennamen und Defaults (zum Beispiel `ENABLE_RSPAMD_VALKEY` gegenüber `ENABLE_RSPAMD_REDIS`) erst nach Verifikation gegen Dokumentation und Code der jeweiligen DMS-Version verwenden und ohne versionsübergreifende Default-Annahmen auskommen.
10. Die Web_GUI MUSS in der Ansicht „System → Services“ je Dienst Dienstname, Zweck, gewünschten Zustand, tatsächlich erkannten Zustand, Verfügbarkeit in der erkannten DMS-Version (Im_Image_enthalten), Abhängigkeiten, geschätzte Auswirkungen auf Prozesse und RAM, Apply_Klasse und nötige Neustarts oder Neuerstellung des DMS_Container anzeigen.
11. Die Management_App MUSS den tatsächlichen Dienstzustand aus dem Operational_State ermitteln und einen Dienst, der nur laut Konfigurationswert aktiviert ist, ohne Zustandsnachweis als Unknown anzeigen.
12. SOLANGE die Ansicht „System → Services“ nicht real an DMS angebunden ist, MUSS die Web_GUI die Ansicht als Konzeptvorschau kennzeichnen.

### Requirement 41: Zustandsmodell und zwei Datenebenen

**User Story:** Als Architekt möchte ich eine eindeutige Zuständigkeit für Verwaltungsdaten und DMS-Konfiguration, damit es keine zweite, konkurrierende Wahrheit über die produktive Konfiguration gibt.

#### Acceptance Criteria

1. Der Persistence_Layer MUSS den Management_Application_State (App_Benutzer, Rollen, Sessions, API-Key-Hashes, Web_GUI-Präferenzen, Audit_Log, Change_Sets, Apply-Jobs, Execution_Journals, Konfigurations_Snapshots, bekannte DMS-Versionen und Capabilities, Zeitpunkte und Ergebnisse der letzten erfolgreichen Abgleiche) führend in SQLite speichern.
2. The persistence layer MUST use SQLite transactions for related changes, a current baseline schema, backups under Requirement 46 and a documented concurrency strategy including WAL, a busy timeout and serialized writes.
3. Before 1.0, the application MUST initialize an empty database from the current schema and refuse a non-empty incompatible schema without modifying it. No database upgrade or legacy conversion is performed; management backup and restore remain required under Requirement 46.
4. Die Management_App MUSS den DMS_Configuration_State ausschließlich in nativen DMS-Mechanismen (Umgebungsvariablen und Deployment_Konfiguration, dokumentierte DMS_Konfigurationsdateien, Volumes, dokumentierte CLI sowie Schnittstellen von Postfix, Dovecot und Rspamd) ablegen.
5. Der DMS_Container MUSS ohne Zugriff auf die SQLite-Datenbank der Management_App vollständig betriebsfähig sein.
6. Die Web_GUI MUSS eine DMS-Konfiguration erst dann als aktiv anzeigen, wenn der Actual_State und, soweit beobachtbar, Running_Configuration und Operational_State die Konfiguration bestätigen.
7. Die Management_App MUSS Desired_State, Actual_State und Candidate_State getrennt modellieren und in Management_API und Web_GUI getrennt ausweisen.
8. Die Management_App MUSS den Actual_State aus DMS ermitteln und mit dem Zeitpunkt seiner Ermittlung ausweisen, statt eine in SQLite gespeicherte Kopie als produktive Konfiguration auszugeben.
9. Die Architekturdokumentation MUSS die Zuständigkeiten festlegen: Management_Application_State in SQLite, Desired_State als zuletzt freigegebene versionierte Sollkonfiguration in SQLite nach Kriterium 10, Actual_State als ermittelte Deployment_Konfiguration und native DMS-Konfiguration, Operational_State als gemessene Dienstgesundheit, Candidate_State als persistentes Change_Set und Konfliktauflösung durch einen berechtigten App_Benutzer.
10. Der Persistence_Layer MUSS den Desired_State als unveränderliche Snapshots mit fortlaufender Revisionsnummer, Herkunft (`bootstrap`, `apply`, `adopt`), Akteur, Zeitpunkt und Ausgangsrevision speichern. Je erfolgreich verifiziertem Apply MUSS genau ein Snapshot mit Change_Set-Verweis entstehen; Initialübernahme und Adopt_Actual_State erzeugen je einen Snapshot ihrer eigenen Herkunft ohne vorgetäuschten Apply. Bestehende Snapshots MÜSSEN unverändert bleiben.
11. Die Management_App MUSS ausschließlich Deployment_Konfiguration (Compose- und Env-Dateien) und native DMS_Konfigurationsdateien und -Schnittstellen als Quelle des Actual_State verwenden und den Desired_State ausschließlich aus dem jüngsten Desired_State_Snapshot lesen, sodass SQLite das Freigegebene und DMS das tatsächlich Konfigurierte dokumentiert und keine Einstellung zwei konkurrierende Quellen desselben Zustands hat.
12. WENN der jüngste Desired_State_Snapshot und der Actual_State voneinander abweichen, MUSS die Management_App die Differenz als Configuration_Drift nach Anforderung 44 behandeln.
13. Der Persistence_Layer MUSS Dashboard_Layouts und Zeitreihen nach Anforderung 51 als Teil des Management_Application_State speichern, und die Management_App MUSS Zeitreihen weder als Desired_State noch als Actual_State verwenden.
14. SOLANGE kein Desired_State_Snapshot vorliegt, MUSS die Management_App den Zustand „nicht initialisiert“ ausweisen und DMS-Schreiboperationen sperren. Ein Administrator MUSS den validierten, beobachtbaren Actual_State als initiale Baseline ausdrücklich bestätigen können; unbekannte Werte bleiben markiert und verhindern die Freigabe betroffener Änderungen. Die Initialübernahme MUSS DMS unverändert lassen. Nach einem erfolgreich verifizierten Onboarding MUSS die Management_App diesen Ausgangszustand automatisch über denselben Snapshot- und Audit-Weg (Herkunft `bootstrap`, Ziel `onboarding`) anlegen, jedoch nur, wenn der Actual_State vollständig gelesen wurde, kein Apply läuft, keine verwaltete Datei extern geändert wurde und DMS keine Objekte außerhalb des Onboardings enthält; andernfalls MUSS die Übernahme ohne Schreibzugriff abgelehnt werden, und die ausdrückliche Bestätigung des Administrators bleibt der gesicherte Rückfall. Die automatische Provisionierung vor dem ersten DMS-Start nach Anforderung 52 ist weder eine Freigabe regulärer Apply-Operationen noch eine implizite Adoption und erzeugt keinen Desired_State_Snapshot.

### Requirement 42: Staged Configuration Management

**User Story:** Als Administrator möchte ich Konfigurationsänderungen sammeln, prüfen und gezielt anwenden, damit keine Änderung unbeabsichtigt den produktiven Mailbetrieb verändert.

#### Acceptance Criteria

1. WENN ein App_Benutzer über Web_GUI oder Management_API eine Änderung am DMS_Configuration_State anfordert, MUSS der Service_Layer die Änderung als vorgemerkte Änderung in einem Change_Set der Staging_Area speichern, ohne DMS zu verändern.
2. Die Management_App MUSS Änderungen am DMS_Configuration_State ausschließlich durch einen ausdrücklich bestätigten Apply nach Anforderung 43 wirksam machen, ohne Anwendung im Hintergrund.
3. Das Change_Set MUSS ID, Ersteller, Erstellungszeit, Ausgangsrevision, vorgemerkte Änderungen, fachliche Abhängigkeiten, Validierungsstatus, Freigabe- und Ausführungsstatus, Ergebnis und Verweis auf das Execution_Journal enthalten.
4. WENN die Management_App neu startet, MUSS der Persistence_Layer alle Change_Sets mit Inhalt und Status unverändert bereitstellen.
5. WENN eine Änderung vorgemerkt wird, MUSS der Service_Layer die Änderung gegen die Settings_Registry validieren und den Validierungsstatus im Change_Set speichern.
6. Die Management_API MUSS Endpunkte bereitstellen, um Änderungen vorzumerken, einzeln zu bearbeiten, einzeln zu verwerfen, ein ganzes Change_Set zu verwerfen, den vollständigen Configuration_Diff abzurufen, Abhängigkeiten und Konflikte abzufragen und den Apply ausdrücklich zu bestätigen.
7. WENN ein App_Benutzer eine vorgemerkte Änderung oder ein Change_Set verwirft, MUSS der Service_Layer ausschließlich die Staging_Area ändern und den DMS_Configuration_State unverändert lassen.
8. Die Management_App MUSS für jede verwaltete Einstellung und jedes Change_Set die Zustände aktuell aktiv, zuletzt freigegeben, vorgemerkt, in Prüfung, in Anwendung, AwaitingExternalApply, erfolgreich angewendet, teilweise angewendet, fehlgeschlagen, konfliktbehaftet und verworfen unterscheiden.
9. Die Architekturdokumentation MUSS festlegen, ob je DMS-Instanz ein gemeinsames oder mehrere parallele Change_Sets geführt werden, und wie Konflikte zwischen Change_Sets erkannt werden.
10. WENN ein App_Benutzer eine Operational_Action (zum Beispiel Queue-Nachricht erneut zustellen, Spam- oder Ham-Training auslösen, Diagnose starten) anfordert, MUSS der Service_Layer die Berechtigung gesondert prüfen, eine Bestätigung verlangen und die Aktion direkt ohne Change_Set ausführen.
11. FALLS eine Operational_Action einem Change_Set hinzugefügt werden soll, DANN MUSS der Service_Layer das Hinzufügen abweisen.
12. Die Management_App MUSS die Staging_Area ausschließlich für Änderungen am DMS_Configuration_State verwenden und Änderungen am Management_Application_State (App_Benutzer, Rollen, API-Keys, Sessions, Web_GUI-Präferenzen, Einstellungen und Sicherheitseinstellungen der Management_App) ohne Change_Set direkt als SQLite-Transaktion ausführen und nach Anforderung 26 auditieren; für sicherheitskritische Änderungen davon gelten Berechtigungsprüfung und zusätzliche Bestätigung nach Anforderung 23, Kriterien 10 und 11.
13. Die Management_App MUSS für ein Change_Set, dessen Änderungen ausschließlich die Apply_Klasse Container_Recreate haben und für das kein Deployment-Mechanismus nach Anforderung 45, Kriterium 8 freigegeben ist, nach Erzeugung des Deployment_Export den Status AwaitingExternalApply führen.
14. Die Management_App MUSS für ein Change_Set im Status AwaitingExternalApply ausschließlich folgende Übergänge zulassen: erfolgreiche Verifikation nach Anforderung 45, Kriterium 11 → erfolgreich angewendet; Verifikation mit Abweichung → teilweise angewendet oder fehlgeschlagen, bei Änderung der Ausgangsrevision konfliktbehaftet; Verwerfen durch einen App_Benutzer mit der Berechtigung „Change_Set anwenden“ → verworfen.
15. WENN während des Status AwaitingExternalApply eine Drift außerhalb der exportierten Änderungen erkannt wird oder die konfigurierbare Wartezeit überschritten ist, MUSS die Management_App den Zustand im Change_Set und in der Web_GUI anzeigen und den manuellen Abgleich nach Anforderung 44 anbieten, ohne den Status automatisch zu ändern.
16. Der Status AwaitingExternalApply MUSS als nicht erfolgreich angewendet gelten, und die Management_App MUSS für ein Change_Set in diesem Status keine neue Revision des Desired_State anlegen.
17. The GUI MUST distinguish setup required, DMS not started, configuration generated, activation pending, activation failed and verified operational. Generating start files is not a successful apply.

### Requirement 43: Apply Engine

**User Story:** Als Administrator möchte ich, dass vorgemerkte Änderungen nachvollziehbar, konfliktgeprüft und verifiziert angewendet werden, damit Teilfehler erkannt und beherrschbar bleiben.

#### Acceptance Criteria

1. Die Apply_Engine MUSS jeden Apply in den Phasen Load (Change_Set und Ausgangsrevision laden), Refresh (Actual_State neu ermitteln), Conflict Detection, Preflight_Validation, Plan, Review, Execute, Verify, Journal und Finalize in dieser Reihenfolge ausführen.
2. FALLS sich die für das Change_Set relevante produktive Konfiguration seit der Ausgangsrevision geändert hat, DANN MUSS die Apply_Engine den Apply mit dem Status konfliktbehaftet anhalten, die Abweichungen ausweisen und erst nach Prüfung, Anpassung und erneuter Bestätigung durch einen berechtigten App_Benutzer auf der neuen Ausgangsrevision fortsetzen.
3. Die Preflight_Validation MUSS Eingaben, Berechtigungen, Capabilities der erkannten DMS-Version, Abhängigkeiten und Apply_Klassen prüfen, bevor eine Änderung an DMS ausgeführt wird.
4. FALLS eine Änderung in der erkannten DMS-Version nicht unterstützt ist oder die Apply_Klasse Unsupported hat, DANN MUSS die Preflight_Validation das Change_Set vor der Ausführung abweisen.
5. Die Apply_Engine MUSS ausschließlich im DMS_Adapter_Contract freigegebene Operationen anfordern. Versionsspezifische Zuordnungen liegen nach Anforderung 39 im Adapter; unbekannte DMS-Parameter MÜSSEN vor einer Nebenwirkung abgewiesen werden.
6. WENN der Ausführungsplan erstellt ist, MUSS die Apply_Engine den vollständigen Ausführungsplan mit Reihenfolge, Apply_Klassen, betroffenen Diensten, nötigen Reloads und Neuerstellungen zur Bestätigung vorlegen und erst nach ausdrücklicher Bestätigung ausführen.
7. FÜR ALLE Change_Sets MUSS die Apply_Engine aus gleichem Change_Set und gleichem Actual_State denselben Ausführungsplan mit derselben Reihenfolge erzeugen (Determinismus).
8. SOLANGE ein Apply gegen eine DMS-Instanz läuft, MUSS die Apply_Engine weitere Applies gegen dieselbe DMS-Instanz abweisen oder serialisieren, sodass höchstens ein Apply gleichzeitig ausgeführt wird.
9. FALLS die Management_App während eines Apply beendet wird, DANN MUSS die Apply_Engine beim nächsten Start den Apply als unterbrochen kennzeichnen, die Apply-Sperre lösen und den Actual_State neu ermitteln.
10. WENN die Execute-Phase beginnt, MUSS die Apply_Engine zuvor einen Konfigurations_Snapshot der betroffenen Konfiguration erstellt haben.
11. WENN die Execute-Phase abgeschlossen ist, MUSS die Apply_Engine jede Änderung gegen den Actual_State und, soweit beobachtbar, Running_Configuration und Operational_State verifizieren und das Ergebnis je Operation festhalten.
12. Die Apply_Engine MUSS jeden Schritt mit Zeitpunkt, Operation, Ergebnis und bereinigter Fehlermeldung in einem nur anhängend beschreibbaren Execution_Journal ohne Geheimnisse festhalten.
13. WENN alle Änderungen eines Apply erfolgreich verifiziert sind, MUSS die Apply_Engine einen neuen Desired_State_Snapshot nach Anforderung 41, Kriterium 10 anlegen und das Change_Set als erfolgreich angewendet abschließen; für ein Change_Set im Status AwaitingExternalApply gilt dies erst nach nachgewiesener externer Anwendung und erfolgreicher Verifikation nach Anforderung 45, Kriterium 11.
14. FALLS mindestens eine Änderung fehlschlägt oder nicht verifiziert werden kann, DANN MUSS die Apply_Engine den Actual_State neu ermitteln, teilweise Ausführung erkennen, den Apply als teilweise angewendet oder fehlgeschlagen kennzeichnen, den letzten vollständig freigegebenen Desired_State_Snapshot unverändert lassen und den erreichten Zustand mit dem Angebot eines manuellen Abgleichs nach Anforderung 44 ausweisen.
15. WENN ein Apply als teilweise angewendet oder fehlgeschlagen gekennzeichnet ist, MUSS die Apply_Engine eine erneute Ausführung oder eine Reconciliation ausschließlich nach erneutem Durchlauf der Phasen nach Kriterium 1 ab Refresh und ausdrücklicher Bestätigung eines berechtigten App_Benutzers ausführen, ohne automatische Wiederholung.
16. FALLS ein Change_Set Änderungen der Apply_Klasse Container_Recreate zusammen mit Änderungen einer anderen Apply_Klasse enthält, DANN MUSS die Preflight_Validation das Change_Set vor der Ausführung abweisen, die beteiligten Apply_Klassen benennen und die Aufteilung in ein Change_Set ausschließlich mit Container_Recreate-Änderungen und ein Change_Set mit den übrigen Änderungen anbieten.
17. Die Architekturdokumentation MUSS ausweisen, dass ein Apply kein Transactional_Apply ist und kein garantiertes Rollback bietet, und für jede Freigegebene_Operation Idempotenz, verfügbare Compensating_Actions und eine Recovery-Anleitung bei irreversiblen Fehlern dokumentieren.
18. Die Apply_Engine MUSS eine Compensating_Action ausschließlich ausführen, wenn der DMS_Adapter_Contract sie als sicher kennzeichnet und ein berechtigter App_Benutzer sie bestätigt.
19. WENN ein berechtigter App_Benutzer die erneute Verifikation eines Apply anfordert, MUSS die Apply_Engine die Verify-Phase ohne erneute Ausführung wiederholen.
20. Die Architekturdokumentation MUSS für vorgemerkte Passwortänderungen ein Verfahren festlegen, bei dem das Change_Set ausschließlich den Ziel-Hash nach dem im DMS_Adapter_Contract festgelegten Hashverfahren enthält oder das Passwort beim Apply erneut eingegeben wird, und die Management_App MUSS dieses Verfahren anwenden.
21. Die Apply-Bestätigung MUSS an eine unveränderliche Change_Set-Version, den konkreten Plan und die geprüfte Ausgangsrevision gebunden sein. Unmittelbar vor Execute MUSS die Apply_Engine unter der Apply-Sperre Zustand, Adapter-Version, Capabilities und Berechtigungen erneut prüfen; jede relevante Änderung MUSS die Freigabe verwerfen und einen neuen Review verlangen.
22. Die Apply_Engine MUSS vor jeder externen Nebenwirkung einen dauerhaften Journal-Eintrag mit geplanter Operation schreiben und danach Ergebnis und Verifikation ergänzen. Kann der vorbereitende Audit- oder Journal-Eintrag nicht persistiert werden, MUSS die Nebenwirkung unterbleiben; ein nachträglicher Protokollfehler MUSS als unterbrochener, neu abzugleichender Apply behandelt werden.
23. Initial activation MUST use the existing apply and verification path where a desired snapshot exists, without a second engine. Initial provisioning without a snapshot requires authorization, renewed authentication, audit, preservation of prior state and verification; success requires demonstrated application.

### Requirement 44: Drift Detection und manuelle Reconciliation

**User Story:** Als Administrator möchte ich Abweichungen zwischen Soll- und Ist-Zustand erkennen und selbst entscheiden, wie sie aufgelöst werden, damit externe Eingriffe weder still überschrieben noch übersehen werden.

#### Acceptance Criteria

1. Die Management_App MUSS Configuration_Drift und Operational_Drift getrennt erkennen und ausweisen.
2. WENN ein Dienst im Desired_State aktiviert ist und der Operational_State den Dienst als nicht betriebsbereit ausweist, MUSS die Management_App eine Operational_Drift melden, unabhängig davon, ob die zugehörige Umgebungsvariable gesetzt ist.
3. WENN der Abgleich eine Abweichung erkennt, MUSS die Management_App die Abweichung mit Desired-Wert, Actual-Wert, Zeitpunkt der letzten erfolgreichen Prüfung und, soweit bekannt, Ursache melden.
4. Die Management_App MUSS Abweichungen im Hintergrund ausschließlich erkennen und melden und Konfiguration nur nach ausdrücklicher Freigabe durch einen berechtigten App_Benutzer zurücksetzen, Dienste aktivieren oder den DMS_Container neu erstellen.
5. Die Management_App MUSS externe Eingriffe (manuelle Dateiänderung, Änderung der Deployment_Konfiguration, externe Neuerstellung des DMS_Container, Änderungen von Konten oder Aliasen durch andere Verwaltungsprozesse) als Drift erkennen und ohne Freigabe unverändert lassen.
6. WENN eine Drift gemeldet wird, MUSS die Management_App die Reconciliation-Optionen Restore_Desired_State, Adopt_Actual_State und Keep_Drift anbieten.
7. WENN Restore_Desired_State gewählt wird, MUSS der Service_Layer ein Change_Set mit den zur Wiederherstellung nötigen Änderungen erzeugen, das den regulären Apply nach Anforderung 43 durchläuft.
8. WENN Adopt_Actual_State gewählt wird, MUSS die Management_App den Actual_State erst nach Anzeige der Übernahme und ausdrücklicher Bestätigung als neuen Desired_State_Snapshot nach Anforderung 41, Kriterium 10 übernehmen.
9. WENN Keep_Drift gewählt wird, MUSS die Management_App die Abweichung mit Begründung und handelndem App_Benutzer als bekannte Abweichung führen und weiter anzeigen.
10. Die Management_App MUSS den Abgleich beim Start, in einem konfigurierbaren Intervall, beim Öffnen betroffener Ansichten, sofern das letzte Ergebnis älter als ein konfigurierbares Mindestalter ist, unmittelbar vor und nach jedem Apply sowie nach erkannten Neustarts oder Versionswechseln des DMS_Container ausführen.
11. Die Management_App MUSS je DMS-Instanz höchstens einen Abgleich gleichzeitig ausführen.
12. FALLS ein Zustand nicht sicher ermittelt werden kann, DANN MUSS die Management_App den Zustand als Unknown oder Not_Observable ausweisen, statt einen vermuteten Default anzunehmen.

### Requirement 45: Runtime- und Deployment-Konfigurationsmanagement

> **Entscheidung ADR-001 (Projektverantwortlicher, 2026-11-28, Gate-Paket M2b):** 45.6: Die Version stammt aus der Betreiberdeklaration im Deployment-Export (siehe 13.1), nicht aus einer Laufzeit-Schnittstelle von DMS.

**User Story:** Als Betreiber möchte ich wissen, wie und wann eine Einstellung wirksam wird, damit Änderungen an Umgebung und Deployment kontrolliert und ohne unkontrollierte Containerprivilegien erfolgen.

#### Acceptance Criteria

1. Die Settings_Registry MUSS jede Einstellung und der DMS_Adapter_Contract MUSS jede Freigegebene_Operation je unterstützter DMS-Version genau einer Apply_Klasse zuordnen: Runtime_Change, Service_Reload, Container_Recreate, Operational_Action oder Unsupported.
2. Die Apply_Engine MUSS Runtime_Change und Service_Reload ausschließlich über die im DMS_Adapter_Contract dokumentierten unterstützten Mechanismen ausführen.
3. WENN ein Change_Set eine Einstellung der Apply_Klasse Container_Recreate enthält (zum Beispiel `spam.greylisting.enabled = true`, für DMS 17 `RSPAMD_GREYLISTING=1`), MUSS der Ausführungsplan die kontrollierte Neuerstellung des DMS_Container mit erwarteter Unterbrechung der Maildienste ausweisen.
4. Die Management_App MUSS eine geänderte Umgebungsvariable erst dann als aktiv ausweisen, wenn die Running_Configuration des neu erstellten DMS_Container den Wert bestätigt.
5. Die Management_App MUSS für jede Deployment-Einstellung getrennt ausweisen, ob der Wert in der Deployment_Konfiguration festgelegt, im gestarteten DMS_Container gesetzt und vom betroffenen Dienst tatsächlich übernommen ist.
6. Die Management_App MUSS ausschließlich die Startkonfiguration des DMS_Container als gesetzte Umgebung werten und in interaktiven Container-Sitzungen gesetzte Umgebungsvariablen unberücksichtigt lassen.
7. Die Architekturdokumentation MUSS ermitteln, ob innerhalb der Zwei-Container-Architektur ein eng begrenzter Deployment-Mechanismus für Container_Recreate möglich ist, der ausschließlich erlaubte Operationen mit validierten Eingaben, Authentifizierung und Autorisierung, dokumentierten Sicherheitsgrenzen und kontrollierter Fehlerbehandlung ausführt.
8. WO ein Deployment-Mechanismus nach Kriterium 7 nachgewiesen und vom Projektverantwortlichen freigegeben ist, MUSS die Apply_Engine Container_Recreate ausschließlich über diesen Mechanismus ausführen.
9. FALLS kein Deployment-Mechanismus nach Kriterium 7 nachgewiesen und freigegeben ist, DANN MUSS die Management_App für Änderungen der Apply_Klasse Container_Recreate einen validierten Deployment_Export (Compose- und Env-Dateien) mit Anleitung zur Sicherung vor der Anwendung und zum Rückweg erzeugen, den der Betreiber kontrolliert anwendet.
10. Der Deployment_Export MUSS gegen das Schema der Deployment_Konfiguration validiert sein und ausschließlich Einstellungen aus der Settings_Registry ändern.
11. WENN der Betreiber einen Deployment_Export angewendet hat, MUSS die Management_App beim nächsten Abgleich prüfen, ob die Running_Configuration dem exportierten Stand entspricht, und das Change_Set aus dem Status AwaitingExternalApply erst nach dieser nachgewiesenen externen Anwendung und erfolgreicher Verifikation als erfolgreich angewendet kennzeichnen; bis dahin gilt die Erzeugung des Deployment_Export nicht als erfolgreicher Apply, und die Übergänge regelt Anforderung 42, Kriterien 13 bis 16.
12. Die Management_App MUSS jede Apply_Klasse ohne vollständigen Docker-Socket, ohne privilegierten Container-Modus und ohne zusätzliche Linux-Capabilities außerhalb der nach Anforderung 34 begründeten umsetzen, auch wenn dadurch kein vollautomatisches Apply möglich ist.
13. Container recreate changes remain externally applied (`AwaitingExternalApply`) unless an approved deployment mechanism exists.

### Requirement 46: Vollständiges Backup und Recovery

**User Story:** Als Betreiber möchte ich Verwaltungsdaten und Mailserver-Daten getrennt und vollständig sichern und wiederherstellen, damit nach Fehlern, Updates oder fehlgeschlagenen Applies kein Datenverlust entsteht.

#### Acceptance Criteria

1. Der Backup_Service MUSS Management_Backup und DMS_Backup als getrennte Ebenen mit getrennter Auslösung, getrennter Prüfsumme und getrennter Wiederherstellung führen.
2. Das Management_Backup MUSS die SQLite-Datenbank mit App_Benutzern, Rollen, API-Key-Hashes, Einstellungen, Change_Sets, Desired_State_Snapshots, Konfigurations_Snapshots, Apply-Historie, Execution_Journals, Audit_Log und den zur Wiederherstellung nötigen Metadaten umfassen.
3. Der vollständige DMS-Wiederherstellungsumfang MUSS Maildaten, DMS-Konfiguration, Postfach- und Aliasdaten, DKIM-Schlüssel, persistente Sieve-Filter, Rspamd-Lerndaten im Valkey- oder Redis-Backend, mail-state und weitere versionsabhängig nötige Daten umfassen. Die Architekturdokumentation MUSS den Umfang aus der offiziellen DMS-Dokumentation und dem Compose_Stack ableiten. Der von der App selbst gesicherte Teil ist davon getrennt auszuweisen.
4. Der Backup_Service MUSS Sicherungen konsistent erstellen, und die Architekturdokumentation MUSS das Konsistenzverfahren je gesicherter Datenart (zum Beispiel SQLite-Online-Backup, Sicherung bei angehaltenen Diensten, Snapshot des Volumes) dokumentieren.
5. FALLS der Management_Container für eine Datenart des DMS_Backup keinen zulässigen Zugriff nach Anforderung 12 hat, DANN MUSS die Management_App diese Datenart als nicht gesichert ausweisen, und die Architekturdokumentation MUSS ein vom Betreiber auszuführendes Sicherungsverfahren beschreiben.
6. Der Backup_Service MUSS in jeder Sicherung DMS-Version, Version der Management_App und Schema-Version speichern und bei der Wiederherstellung Versionsübergänge nach DMS-Dokumentation prüfen (zum Beispiel den Übergang der Rspamd-Lerndaten von Redis zu Valkey). Vor 1.0 MUSS die Wiederherstellung der Management-Datenbank vor jeder Änderung an der Live-Datenbank einen genauen Abgleich mit dem aktuellen Schema (Schema-Fingerabdruck) verlangen und inkompatible Sicherungen abweisen; es gibt keine Migration (Anforderung 41.3).
7. WENN eine Wiederherstellung ausgeführt wird, MUSS der Backup_Service ein Restore-Protokoll mit Ebene, Sicherung, Prüfergebnissen, wiederhergestellten Bestandteilen und Ergebnis erstellen.
8. WENN ein Apply mit Container_Recreate bestätigt wird, MUSS die Apply_Engine vor der Execute-Phase ein Management_Backup erstellen und den Zeitpunkt des letzten verifizierten DMS_Backup im Ausführungsplan ausweisen.
9. FALLS vor einem Apply mit Container_Recreate oder einem DMS-Update kein verifiziertes DMS_Backup vorliegt oder die vollständige Wiederherstellungsabdeckung nach Kriterium 13 nicht nachgewiesen ist, DANN MUSS die Review-Ansicht den Vorgang mit den fehlenden Bestandteilen als risikobehaftet kennzeichnen und eine gesonderte Bestätigung verlangen.
10. Die Management_App MUSS ein Management_Backup in Web_GUI, Management_API und Dokumentation ausschließlich als Sicherung der Verwaltungsdaten bezeichnen.
11. Die CI_Pipeline MUSS Wiederherstellungstests für Management_Backup und DMS_Backup getrennt ausführen.
12. Sicherungen mit Geheimnissen MÜSSEN authentifiziert verschlüsselt sein. Das Backup-Konzept MUSS Schlüsselbereitstellung, getrennte Schlüsselaufbewahrung und Wiederherstellung einschließlich Schlüsselverlust beschreiben; ohne verfügbaren Schlüssel MUSS eine entsprechende Sicherung ohne Klartext-Fallback fehlschlagen.
13. Web_GUI, Management_API und Dokumentation MÜSSEN zwei unabhängige Status ausweisen: den tatsächlich von der App gesicherten Umfang und die vollständige Wiederherstellungsabdeckung. Letztere darf nur als vollständig gelten, wenn alle Datenarten aus Kriterium 3 durch App-Sicherung oder dokumentierte, erfolgreich getestete Betreiberverfahren abgedeckt sind. Fehlende oder nicht getestete Bestandteile MÜSSEN zu „teilweise“ beziehungsweise „nicht verifiziert“ führen; eine Teilsicherung darf niemals vollständige Wiederherstellbarkeit behaupten.

### Requirement 47: Technischer Integrationsnachweis als Architektur-Gate

> **Entscheidung ADR-001 (Projektverantwortlicher, 2026-11-28, Gate-Paket M2b):** 47.2: Der Gate-Nachweis führt Version (Deklaration plus Proben), Rechtebegrenzung (M2b), atomare Ersetzung und Schreibkoordination (Sperre, Ledger, Compare-and-swap) sowie die Adressgrenze (Alternative E) für DMS 17.0.0 aus. Eine leere Domain ist nicht darstellbar und begrenzt nur diese Funktion (47.12), nicht das Gate.

**User Story:** Als Architekt möchte ich vor der vollständigen Implementierung nachweisen, dass die zentralen DMS-Operationen sicher aus dem Management_Container erreichbar sind, damit API und GUI keine Funktionen ohne technische Grundlage versprechen.

#### Acceptance Criteria

1. Das Projekt MUSS vor der vollständigen Implementierung von Management_API und Web_GUI einen ausführbaren Integrations-Prototyp erstellen, der ausschließlich das offizielle, unveränderte DMS-Image und die vorläufige Container-Architektur nach Anforderung 4 verwendet.
2. Der Integrations-Prototyp MUSS die Operationen (1) DMS-Version sicher erkennen, (2) aktive Dienste und Capabilities ermitteln, (3) Postfach anlegen, (4) Passwort ändern, (5) Alias verwalten, (6) Quota verwalten, (7) Rspamd-Status und Statistiken lesen, (8) dokumentierte Konfigurationsänderung anwenden, (9) tatsächlichen Zustand zurücklesen und (10) externe Konfigurationsänderung erkennen prüfen und den Logzugriff klären, wobei DMS Docker-Logs als Diagnoseweg dokumentiert.
3. Die Architekturdokumentation MUSS je Operation Schnittstelle, Nachweis der Unterstützung, benötigte Berechtigungen, Sicherheitsgrenzen, Apply-Verhalten, kompatible DMS-Versionen und Einschränkungen dokumentieren.
4. Die Architekturdokumentation MUSS die Erreichbarkeit jeder Backend_Schnittstelle aus dem Management_Container nachweisen und die bloße Existenz eines Befehls (zum Beispiel `setup`) im DMS_Container nicht als Nachweis werten.
5. Die Architekturdokumentation MUSS das Gate ausschließlich dann als bestanden ausweisen, wenn die zentralen Operationen 1 bis 6 und 8 bis 10 unter Einhaltung der Anforderungen 3, 4, 11, 12 und 45 realisierbar sind; Operation 7 (Rspamd-Status und Statistiken) und der Logzugriff sind nicht zentral und blockieren das initiale Gate nicht.
6. FALLS eine zentrale Operation nicht unter Einhaltung der Anforderungen nach Kriterium 5 realisierbar ist, DANN MUSS die Architekturdokumentation das Gate als nicht bestanden ausweisen und Alternativen mit Restrisiko zur Entscheidung durch den Projektverantwortlichen vorlegen.
7. FALLS eine nicht zentrale Operation, der Logzugriff oder eine Funktion der Anforderungen 15 bis 22 nicht realisierbar ist, DANN MUSS die Architekturdokumentation die Funktion als Einschränkung ausweisen, und die Management_App MUSS die Funktion als nicht unterstützt mit Begründung anzeigen.
8. Die Management_App MUSS jede Funktion ohne nachgewiesenen Integrationsweg in Web_GUI und Management_API als simuliert oder nicht unterstützt kennzeichnen, statt den fehlenden Mechanismus durch eine simulierte Implementierung zu verdecken.
9. Der Integrations-Prototyp MUSS mit einem dokumentierten Befehl reproduzierbar gegen jede zu unterstützende DMS-Version ausführbar sein.
10. FALLS eine Integration im Integrationsnachweis fehlschlägt oder nicht nachgewiesen ist, DANN MUSS die Architekturdokumentation die Integration mit Ursache, resultierender Einschränkung und Nachweisstatus dokumentieren.
11. Die Management_App und die Roadmap MÜSSEN aus einem bestandenen Gate keine Freigabe für das MVP für eine Funktion ableiten, deren Integration nach Kriterium 10 fehlgeschlagen oder nicht nachgewiesen ist.
12. Die Gate-Auswertung MUSS nach dem Integrations-Prototyp und vor jeder realen DMS-Anbindung erfolgen. Die Gate-unabhängige Basis darf mit Simulation, temporären Verzeichnissen und netzseitigen Proben umgesetzt werden; dies weist keine reale DMS-Funktion frei. Rechtebegrenzung und Datei-Ersetzung nach Anforderung 12 bleiben blockierende Sicherheitskriterien. Aliasvarianten, Domain-Lebenszyklus und Rücklesbarkeit von Deployment-Einstellungen MÜSSEN getrennte Nachweise und Capability-Status erhalten; fehlende Nachweise MÜSSEN die jeweilige reale Funktion sperren, auch bei bestandenem zentralem Gate.

### Requirement 48: Contract-, State-, Apply- und Recovery-Tests

**User Story:** Als Entwickler möchte ich das Zustands- und Apply-Modell automatisiert prüfen, damit Staging, Drift-Erkennung und Wiederherstellung verlässlich funktionieren.

#### Acceptance Criteria

1. Die Teststrategie MUSS Contract-Tests enthalten, die prüfen, dass der Public_API_Contract ohne DMS-Parameternamen auskommt, die Adapter-Zuordnungen und Rückübersetzungen korrekt sind, nicht unterstützte Operationen abgewiesen werden und jede DMS-Version der richtigen DMS_Adapter-Implementierung zugeordnet wird.
2. Die Teststrategie MUSS State-Tests enthalten, die prüfen, dass Desired_State, Actual_State und Candidate_State getrennt bleiben, eine externe Änderung eine Drift erzeugt, ein Unknown-Zustand Unknown bleibt, Adopt_Actual_State erst nach Bestätigung wirkt und Restore_Desired_State einen regulären Apply auslöst.
3. Die Teststrategie MUSS Staging-Tests enthalten, die prüfen, dass eine vorgemerkte Änderung DMS nicht verändert, Change_Sets einen Neustart überdauern, Verwerfen DMS nicht verändert, der Configuration_Diff korrekt ist und eine veraltete Ausgangsrevision einen Konflikt ergibt.
4. Die Teststrategie MUSS Apply-Tests enthalten, die Preflight_Validation, Abweisung nicht unterstützter Änderungen, Determinismus des Ausführungsplans, Schutz gegen parallele Applies, Erkennung teilweiser Ausführung, Verifikation und Execution_Journal prüfen.
5. Die Teststrategie MUSS Deployment-Tests enthalten, die prüfen, dass Runtime_Change ausschließlich über unterstützte Mechanismen erfolgt, geänderte Umgebungsvariablen nicht als sofort aktiv ausgewiesen werden, Container_Recreate im Ausführungsplan korrekt ausgewiesen wird und ohne freigegebenen Deployment-Mechanismus ein Deployment_Export statt eines Workarounds erzeugt wird.
6. Die Teststrategie MUSS Recovery-Tests enthalten, die Management_Backup, DMS_Backup, Wiederherstellung aus Konfigurations_Snapshots, Konsistenz und Prüfsummen sowie die Wiederherstellung nach einem fehlgeschlagenen Apply prüfen.
7. FÜR ALLE gültigen Change_Sets MUSS das Verwerfen den DMS_Configuration_State des simulierten DMS_Adapter unverändert lassen (Property-basierter Test).
8. Die Teststrategie MUSS jeden Test der Kriterien 1 bis 6 und 9 bis 12 der Testebene Unit, Property-basiert, Contract, Integration oder Browser nach Anforderung 35 zuordnen.
9. Die Teststrategie MUSS Lebenszyklus-Tests für AwaitingExternalApply enthalten, die prüfen, dass die Erzeugung eines Deployment_Export keinen Desired_State_Snapshot anlegt, jeder Übergang nach Anforderung 42, Kriterium 14 zum definierten Folgestatus führt, kein anderer Übergang möglich ist, Drift oder Zeitüberschreitung nach Anforderung 42, Kriterium 15 angezeigt wird, ohne den Status zu ändern, und ein neuer Desired_State_Snapshot erst nach erfolgreicher Verifikation nach Anforderung 45, Kriterium 11 entsteht.
10. FÜR ALLE Change_Sets, die Änderungen der Apply_Klasse Container_Recreate mit Änderungen mindestens einer anderen Apply_Klasse mischen, MUSS die Preflight_Validation das Change_Set abweisen und den DMS_Configuration_State des simulierten DMS_Adapter unverändert lassen, und FÜR ALLE Change_Sets mit nur einer Apply_Klasse MUSS diese Abweisung ausbleiben (Property-basierter Test zu Anforderung 43, Kriterium 16).
11. Die Teststrategie MUSS State-Tests für Initialübernahme, Adopt und Apply enthalten, die korrekte Snapshot-Herkunft, Freigabe und Unveränderlichkeit prüfen. Genau ein Snapshot MUSS je erfolgreichem Apply entstehen; teilweise oder fehlgeschlagene Applies MÜSSEN den letzten Snapshot unverändert lassen. Initialübernahme und Adopt dürfen DMS nicht verändern.
12. Die Teststrategie MUSS Auth-Tests enthalten, die prüfen, dass sicherheitskritische Änderungen nach Anforderung 23, Kriterium 10 ohne erfolgreiche erneute Authentifizierung ohne Wirkung abgewiesen und auditiert werden.
13. FÜR ALLE Folgen von Zählerständen einschließlich Zählerrücksetzungen MUSS die Delta-Berechnung nach Anforderung 51 ausschließlich nicht negative Deltas liefern und jede Zählerrücksetzung als Messlücke kennzeichnen (Property-basierter Test).
14. FÜR ALLE gespeicherten Dashboard_Layouts mit unbekannten Dashboard_Kacheln oder ungültigen Positionen MUSS die Web_GUI fehlerfrei das Standard_Layout darstellen (Property-basierter Test zu Anforderung 50, Kriterium 9).

### Requirement 49: GUI-Workflows für Staging, Drift und Apply

**User Story:** Als Administrator möchte ich vorgemerkte Änderungen, Abweichungen und den Apply-Fortschritt jederzeit sehen, damit ich Entscheidungen auf vollständiger Information treffe.

#### Acceptance Criteria

1. Die Web_GUI MUSS auf jeder Seite in der Topbar einen Pending-Changes-Indikator mit der Anzahl vorgemerkter Änderungen anzeigen, der zur Ansicht Changes führt und nach Vormerken, Entfernen, Apply oder Verwerfen über Server-Sent Events nach Anforderung 22 aktualisiert wird.
2. Die Web_GUI MUSS in der Ansicht Changes die vorgemerkten Änderungen je fachlicher Operation mit Titel, bisherigem und neuem Wert (Configuration_Diff) und Hinweisen auf Abhängigkeiten oder Konflikte anzeigen. Der Ersteller MUSS einzelne Operationen entfernen oder bearbeiten und das ganze Change_Set nach Bestätigung verwerfen können; Change_Sets anderer App_Benutzer MÜSSEN getrennt und ohne Bearbeitungsaktionen angezeigt werden. Welche Einträge eine fachliche Operation bilden, MUSS serverseitig bestimmt werden.
3. WENN „Review and apply“ gewählt wird, MUSS die Web_GUI in der Ansicht Changes die Preflight_Validation ausführen und deren Ergebnis anzeigen: bei Erfolg den Ausführungsplan mit Anzahl der Änderungen, betroffenen DMS-Komponenten, erwarteter Unterbrechung, nötiger Neuerstellung des Containers, Management_Backup sowie in den technischen Details Basisrevision, Inhalts-Digest, Apply_Klassen und Planschritten; bei Abweisung die Befunde ohne Apply-Aktion.
4. Die Web_GUI MUSS in der Ansicht Changes im Abschnitt Ergebnisse den Fortschritt eines laufenden Apply, das Ergebnis je Änderung als Statusbadge mit Text, Teilfehler, Verifikationsergebnis und die nächste Recovery-Aktion („Check again“ für eine erneute, rein lesende Verifikation, „Update to the latest state“ für ein Change_Set im Status Conflicted) sowie eine Historie abgeschlossener Change_Sets anzeigen und sich über Server-Sent Events aktualisieren.
5. Die Web_GUI MUSS im Service Management jeden Dienst als Aktiviert, Deaktiviert, fehlerhaft, nicht unterstützt oder Unknown kennzeichnen.
6. Die Web_GUI MUSS simulierte Funktionen, nicht unterstützte Capabilities und Zustände Unknown oder Not_Observable in jeder Ansicht durch Statusbadge mit Text kennzeichnen.
7. WENN ein Apply die Bestätigung eines berechtigten App_Benutzers erfordert, MUSS die Web_GUI die Bestätigung erst nach Anzeige des vollständigen Ausführungsplans anbieten; die Bestätigung MUSS an Inhalts-Digest, Basisrevision und Plan gebunden sein und bei jeder Änderung daran ungültig werden.
8. SOLANGE ein Change_Set den Status AwaitingExternalApply hat, MUSS die Web_GUI im Abschnitt Ergebnisse der Ansicht Changes den Status mit Text, den Deployment_Export, den Hinweis, dass die Änderung noch nicht wirksam ist, das Verifikationsergebnis des letzten Abgleichs sowie nach Anforderung 42, Kriterium 15 erkannte Drift oder Zeitüberschreitung mit Angebot des manuellen Abgleichs anzeigen.
9. WENN die Preflight_Validation ein Change_Set nach Anforderung 43, Kriterium 16 abweist, MUSS die Web_GUI in der Ansicht Changes die beteiligten Apply_Klassen und die Aktion „Apply in two steps“ zur Aufteilung des Change_Set anzeigen; die Teile MÜSSEN als nummerierte Schritte nacheinander mit je eigener Bestätigung angewendet werden.
10. Die Web_GUI MUSS in der Ansicht Changes im Abschnitt Abweichungen je Abweichung Desired-Wert, Actual-Wert, Zeitpunkt der letzten Prüfung, bekannte Ursache und die Optionen Restore_Desired_State (merkt die Wiederherstellung im eigenen Change_Set vor), Keep_Drift (mit Begründung) und Adopt_Actual_State (übernimmt nach Bestätigung die angezeigten Actual-Werte, gebunden an deren Digest) anzeigen, ohne Werte kommentarlos zu ersetzen. Unvollständige Prüfungen MÜSSEN als unvollständig gekennzeichnet werden.
11. SOLANGE kein Ausgangszustand nach Anforderung 44 gespeichert ist, MUSS die Web_GUI in der Ansicht Changes das Vormerken erlauben, das Apply jedoch sperren und eine Vorschau der gelesenen Einstellungen mit der Aktion zum Speichern des Ausgangszustands anzeigen; ungelesene Werte MÜSSEN Unknown bleiben, und nur ein App_Benutzer mit Berechtigung für Reconciliation-Entscheidungen darf speichern; die Ansicht MUSS den konkreten Grund nennen, warum die automatische Übernahme nach dem Onboarding nicht erfolgte.
12. WENN „Review and apply“ gewählt wird und der Plan nach Kriterium 7 keine Entscheidung verlangt, MUSS die Web_GUI den geprüften Plan mit derselben Bindung an Inhalts-Digest, Basisrevision und Plan-ID in derselben Anfrage anwenden und DARF KEINE zweite Apply-Schaltfläche anbieten; als Plan ohne Entscheidung gilt ein Plan, dessen Operationen nur Postfächer anlegen, Aliasse setzen, Passwörter setzen oder Quota-Ziele setzen und der weder Löschung, Unterbrechung, Container_Recreate, ein vorheriges Management_Backup noch eine Risikobestätigung enthält. Jeder andere Plan MUSS den vollständigen Plan mit genau einer Apply-Schaltfläche zur ausdrücklichen Bestätigung zeigen, und die Schaltfläche „Review and apply“ DARF währenddessen nicht sichtbar sein.

### Requirement 50: Dashboard-Kacheln und Dashboard-Layout

**User Story:** Als Administrator möchte ich ein Dashboard aus kompakten Kacheln, das ich anordnen kann und das Kennzahlen ohne unnötige Diagramme zeigt, damit ich den Zustand des Mailservers auf einen Blick erfasse.

#### Acceptance Criteria

1. Die Web_GUI MUSS im Standard_Layout der Dashboard-Ansicht nach Anforderung 32, Kriterium 1 mindestens folgende Dashboard_Kacheln bereitstellen: „Postfächer“ (Anzahl der Postfächer mit Anzahl der Domains), „Mail Queue“ (Anzahl wartender Nachrichten), „Spamquote“ (Anteil der als Spam eingestuften Nachrichten der letzten 24 Stunden), „DMS Status“ (Gesamtzustand wie Healthy oder degraded mit Postfix, Dovecot, Rspamd und weiteren aktivierten Diensten), „Mailverkehr – letzte 24 Stunden“ (Diagramm_Kachel mit eingehendem und ausgehendem Verkehr), „Pending Changes“ (Anzahl vorgemerkter Änderungen mit dem Hinweis „warten auf Prüfung und Apply“ und Verweis auf die Ansicht Changes) und „Configuration Drift“ (keine oder erkannte Drift mit Verweis auf den Abschnitt Abweichungen der Ansicht Changes).
2. Die Web_GUI MUSS die Dashboard_Kacheln „Postfächer“, „Mail Queue“, „Spamquote“, „DMS Status“, „Pending Changes“ und „Configuration Drift“ als Kennzahl_Kachel nach Anforderung 6, Kriterium 8 darstellen.
3. Die Web_GUI MUSS Kennzahl_Kacheln per HTMX ausschließlich durch Server-Sent Events nach Anforderung 22, Kriterien 3 bis 5 aktualisieren.
4. WENN neue Daten für eine Diagramm_Kachel vorliegen, MUSS die Web_GUI die bestehende Chart.js-Instanz mit JSON-Daten aus der Management_API aktualisieren (zum Beispiel per `chart.update()`), ohne Canvas oder Diagramm_Kachel per HTMX neu zu rendern oder zu ersetzen.
5. Die Web_GUI MUSS Aktualisierungen von Diagramm_Kacheln ohne automatisches Polling, mit derselben Pause bei nicht sichtbarem Browser-Tab und demselben Wiederverbindungsverhalten wie nach Anforderung 22, Kriterien 3 bis 5 ausführen.
6. SOLANGE GridStack.js nicht eingebunden ist, MUSS die Web_GUI die Dashboard-Ansicht vollständig bedienbar im Standard_Layout darstellen.
7. WO das Dashboard frei anordenbare Kacheln nach Anforderung 6, Kriterium 4 anbietet, MUSS die Web_GUI das Verschieben und das Ändern der Größe von Dashboard_Kacheln ausschließlich durch Ziehen und Größenändern mit dem Zeiger im Bearbeitungsmodus (GridStack.js) und das Ausblenden und Einblenden von Dashboard_Kacheln im Dialog „Edit widgets“ ermöglichen und das Dashboard_Layout je App_Benutzer als Web_GUI-Präferenz direkt als SQLite-Transaktion ohne Change_Set nach Anforderung 42, Kriterium 12 speichern.
8. WO das Dashboard frei anordenbare Kacheln anbietet, MUSS die Web_GUI eine Aktion bereitstellen, die das Dashboard_Layout des App_Benutzers auf das Standard_Layout zurücksetzt.
9. FALLS ein gespeichertes Dashboard_Layout unbekannte Dashboard_Kacheln oder ungültige Positionen oder Größen enthält, DANN MUSS die Web_GUI ohne Fehlermeldung an den App_Benutzer das Standard_Layout darstellen.
10. WO das Dashboard frei anordenbare Kacheln anbietet, MUSS der Dialog „Edit widgets“ ausschließlich die Aktionen „Add“ und „Remove“ je Kachel und „Close“ enthalten und das Ausblenden und Einblenden per Tastatur bedienbar machen (Anforderung 31, Kriterien 6 und 7). Die Web_GUI DARF KEINE Bedienelemente für Breite, Höhe oder Verschieben per Tastatur anbieten; Größe und Position ändern sich ausschließlich durch Ziehen und Größenändern im Bearbeitungsmodus. Entscheidung des Auftraggebers (2026-12-03), bewusst akzeptierte und bekannte Abweichung: Das Verschieben und das Ändern der Größe von Dashboard_Kacheln erfüllen WCAG 2.2 SC 2.5.7 „Dragging Movements“ (Stufe AA, Alternative mit einem einzelnen Zeiger ohne Ziehen) nicht und, für Größenänderung und Verschieben, auch SC 2.1.1 „Keyboard“ (Stufe A) nicht. Für diese Funktion wird keine vollständige WCAG-Konformität behauptet; das Ausblenden und Einblenden bleibt per Tastatur bedienbar.
11. SOLANGE der Prototyp Dashboard_Kacheln mit Demodaten füllt, MUSS die Web_GUI diese Dashboard_Kacheln mit der Simulationsmarkierung nach Anforderung 33, Kriterium 4 kennzeichnen.
12. FALLS für den Inhalt einer Dashboard_Kachel kein Integrationsweg nach Anforderung 47 nachgewiesen ist, DANN MUSS die Web_GUI die Dashboard_Kachel als „nicht verfügbar“ oder mit Simulationsmarkierung kennzeichnen, statt Werte anzuzeigen, die nicht aus einer nachgewiesenen Backend_Schnittstelle stammen.
13. Die Management_App MUSS Chart.js, GridStack.js und alle weiteren Dateien der Dashboard-Ansicht nach Anforderung 6, Kriterium 5 selbst ausliefern.
14. Dashboard_Kacheln, Anordnungsdialog und Statusanzeigen MÜSSEN das gemeinsame Stalwart-orientierte Designsystem verwenden. Chart.js bestimmt die Diagrammtechnik; GridStack.js bleibt die optionale Anordnungstechnik, ohne eine abweichende visuelle Gestaltung einzuführen.

### Requirement 51: Zeitreihen für Dashboard-Diagramme

**User Story:** Als Betreiber möchte ich Mailverkehr und Spamquote über die letzten 24 Stunden sehen, obwohl DMS und Rspamd überwiegend Zähler seit Dienststart liefern, damit ich Trends erkenne, ohne dass falsche oder erfundene Werte angezeigt werden.

#### Acceptance Criteria

1. WO eine Backend_Schnittstelle für eine Kennzahl einer Diagramm_Kachel oder der Dashboard_Kachel „Spamquote“ nach Anforderung 47 nachgewiesen ist, MUSS die Management_App die Kennzahl in einem konfigurierbaren Intervall periodisch abfragen und als Zeitreihe im Persistence_Layer speichern.
2. Der Persistence_Layer MUSS Zeitreihen mit einer konfigurierbaren Aufbewahrungsdauer speichern und Messwerte, die älter als die Aufbewahrungsdauer sind, entfernen.
3. Die Management_App MUSS aus kumulativen Zählerständen Deltas je Messintervall berechnen.
4. FALLS ein Zählerstand kleiner als der vorherige Zählerstand derselben Zeitreihe ist, DANN MUSS die Management_App den Vorgang als Zählerrücksetzung behandeln, für das betroffene Messintervall kein negatives Delta speichern und das Messintervall als Messlücke kennzeichnen.
5. FALLS eine periodische Abfrage fehlschlägt oder ausbleibt, DANN MUSS die Management_App das betroffene Messintervall als Messlücke speichern.
6. Die Web_GUI MUSS Messlücken in Diagramm_Kacheln als Lücke darstellen und Messlücken weder als Nullwert noch als interpolierten Wert anzeigen.
7. Die Management_App MUSS in Zeitreihen ausschließlich aggregierte Zählwerte und Zeitstempel speichern, ohne Nachrichteninhalte, Betreffzeilen, Absender- oder Empfängeradressen und weitere personenbezogene Daten.
8. SOLANGE die Rspamd-Statistiken (Operation 7 nach Anforderung 47, Kriterium 2) oder der Logzugriff für eine Kennzahl nicht nach Anforderung 47 nachgewiesen sind, MUSS die Web_GUI die abhängigen Dashboard_Kacheln „Spamquote“ und „Mailverkehr – letzte 24 Stunden“ nach Anforderung 50, Kriterium 12 als „nicht verfügbar“ oder mit Simulationsmarkierung kennzeichnen.
9. Die Management_API MUSS Zeitreihen je Kennzahl und Zeitraum als JSON mit Zeitstempel, Wert und Kennzeichnung von Messlücken liefern.
10. Die Architekturdokumentation MUSS je Kennzahl einer Zeitreihe Backend_Schnittstelle, Zählerart (kumulativ oder momentan), Abfrageintervall, Aufbewahrungsdauer und Nachweisstatus nach Anforderung 47 angeben.
11. Die Aggregation MUSS einen Bucket mit mindestens einem fehlenden Messintervall für die Diagrammdarstellung als `null` und Messlücke liefern; eine Teilsumme darf nur als ausdrücklich unvollständige Zusatzinformation ausgegeben werden. Eine Spamquote MUSS Zähler und Nenner aus denselben gültigen Intervallen verwenden und ihre Datenabdeckung ausweisen.
12. Diagrammfarben, Typografie, Beschriftungen, Tooltips und Light-/Dark-Mode MÜSSEN zum Stalwart-orientierten Designsystem passen und die Anforderungen an Kontrast, Tastaturbedienung und erkennbare Messlücken erhalten.

### Requirement 52: Automated DMS first start

**User story:** An operator starts the stack with `docker compose up -d`, enters the mail identity and TLS settings in the wizard, and obtains a technically verified mail server without another host command.

#### Acceptance criteria

1. Initial provisioning MUST remain distinct from ongoing DMS management and MUST NOT implicitly adopt a desired-state baseline; initial adoption follows Requirement 41.14.
2. The Compose stack MUST have one one-shot job, `dms-prepare`, without a profile. It prepares directories, keys and managed links without hostname, domain or DMS; a failure MUST NOT be hidden or prevent the manager from reporting its state. No second job is permitted.
3. Preparation MUST run outside the official, unmodified DMS image using the management image. The DMS container MUST NOT run a management process or script, and its entrypoint and command MUST NOT be overridden.
4. Architecture documentation MUST explain the one-shot preparation job and the manager's controlled write access to managed files, while the DMS configuration root mounted by the manager remains read-only and executable hooks remain protected.
5. The preparation job MUST have no network, published ports or Docker socket, MUST use `cap_drop: ALL`, `no-new-privileges` and a read-only root filesystem, and MUST receive only `CAP_CHOWN` where ownership preparation requires it. Its mounts and root execution MUST be limited to preparation needs.
6. The manager MUST NOT gain write access to the DMS configuration root or executable hooks through provisioning. Secrets MUST use separate mounts and DMS TLS files MUST be exposed only as required by the chosen TLS mode.
7. Hostname, mail domain, postmaster and TLS mode MUST be entered only in the wizard. Hostname MUST be a valid lowercase FQDN; placeholder domains (`example.com`, `example.net`, `example.org` and subdomains) and `localhost` MUST be rejected. The domain MUST be explicit, not derived from hostname. TLS mode MUST be `self-signed`, `existing` or `external`; invalid or missing input MUST fail clearly without changes.
8. Before writing initial configuration the manager MUST distinguish an empty installation, an initialized installation, existing data, interrupted setup, inconsistent or unsafe targets, and invalid input or permissions. A missing marker alone MUST NOT establish that an installation is empty; unknown existing data MUST NOT be treated as fresh.
9. On an empty installation the manager MUST create exactly the postmaster account for the selected domain in the validated DMS 17 `postfix-accounts.cf` format. It MUST NOT create placeholder accounts, seed hashes, relay permissions or demo data.
10. The postmaster password is supplied through the wizard. DMS MUST receive only a salted SHA512-CRYPT hash using the project hasher and account format; plaintext MUST NOT appear in `postfix-accounts.cf`.
11. `POSTMASTER_ADDRESS`, `SSL_TYPE`, `SSL_CERT_PATH` and `SSL_KEY_PATH` MUST come from the same wizard inputs and versioned adapter start set; silent fallback to unencrypted connections is forbidden. Hostname, wizard FQDN, certificate SAN and `OVERRIDE_HOSTNAME` MUST be consistent.
12. Generated configuration MUST be validated before activation, including account format and hash, certificate and key matching, SAN, validity and TLS handshake. The manager MUST write safely and atomically, verify the resulting state and report incomplete installation rather than claim success.
13. The wizard-supplied initial password MUST be handled as a secret and MUST NOT appear in logs, audit, SQLite, contract exports, DMS configuration backups, management backups or Compose YAML. The obsolete host-side credential retrieval and acknowledgement mechanism is replaced by the password entry in the wizard; restarts MUST NOT generate or reset credentials.
14. In `self-signed` mode the manager MUST create a certificate and private key with EC P-256, hostname SAN, 365-day validity and organisation `NOT publicly trusted`. The private key MUST be protected with mode `0600`; certificate and key MUST NOT be regenerated on restart or exposed in logs, SQLite or public directories. The GUI and documentation MUST identify it as not publicly trusted or production-ready.
15. In `existing` mode a valid existing certificate and key MUST be used without overwriting them. A damaged, mismatched or SAN-less pair MUST fail without changes.
16. In `external` mode the manager MUST NOT create or modify externally managed TLS files. Documentation MUST distinguish the operator's domain-control prerequisites, including public DNS and accessible port 80 or DNS-01 credentials, and MUST NOT promise public trust without domain control.
17. Documentation MUST distinguish test and production TLS trust: self-signed is for local testing, while production requires an existing publicly trusted certificate or an external mechanism. Expired and soon-to-expire certificates MUST be reported at startup.
18. Repeated preparation and DMS or manager restarts MUST be idempotent: existing files, certificates, hashes and credentials remain byte-identical. An incompatible requested hostname, domain or TLS mode MUST be reported without silently replacing existing material.
19. Interrupted initial configuration MUST be recoverable without silently replacing conflicting files or credentials. Inconsistent staged or target files MUST stop recovery before modification with a recovery hint; temporary artifacts may be discarded only when no installation was committed. This replaces the former bootstrap marker protocol.
20. Existing mailboxes, hashes, certificates, mail data, aliases and configuration files MUST NEVER be automatically overwritten or deleted. Existing unknown data MUST be identified without writing to it.
21. `dms-prepare` completes before the manager uses its prepared resources; the manager does not wait for a healthy DMS. After the wizard writes start files, DMS reads them on its next restart. No profile or additional host command is required. Preparation failures MUST provide actionable input, state or permission errors, with exit codes 2 for input, 3 for state or consistency and 4 for storage or permissions.
22. Provisioning is not approval for regular apply operations or implicit adoption: it MUST NOT create a desired-state snapshot or change the integration-gate result. The administrator explicitly confirms initial adoption after observing the running DMS; DMS writes remain blocked until the applicable adoption and gate requirements are satisfied.
23. The GUI MUST distinguish setup required, DMS not started, configuration generated, activation pending, activation failed, verified operational, and initial-adoption states. Operational status requires verification of the running DMS; a Docker health check alone is insufficient and unobservable values MUST remain unknown. Unknown checks or untrusted TLS MUST NOT establish production readiness.
24. Unit tests with temporary directories MUST cover validation, hash and plaintext hygiene, certificates and handshake, idempotency, existing-data protection, interruption and recovery, and failure cases. The reproducible first-start gate `tools/integration-gate/first-start/run.sh` MUST use the pinned official DMS image and test TLS, positive and negative SMTP and IMAP authentication, postmaster, restart and recovery. Compose policy tests MUST cover startup dependencies, mount rights, no Docker socket and manager security boundaries; tests MUST NOT alter production volumes.
25. `docs/first-start.md` MUST describe wizard inputs and credential handling, TLS modes, transition to publicly trusted certificates, restart and recovery consistently with the specification, Compose and tests.
26. `python -m app.provisioning prepare` MUST create the manager data, backup and managed directories, safely establish their required ownership and permissions (uid/gid 10001, mode 0700, or 0750 for the managed directory), and prepare managed links without following symlinks or taking ownership of unrelated data. Only regular, singly linked direct child files may be considered for ownership correction; subdirectories and foreign data remain untouched. It MUST be idempotent and fail with an actionable hint on unsafe paths or insufficient rights. Only the short-lived job may have `CAP_CHOWN`; the manager MUST NOT gain that capability or a privileged entrypoint.
27. The manager MUST provision the Dovecot quota master account using the DMS format and a salted SHA512-CRYPT hash. Its random plaintext credential MUST have at least 192 bits of entropy and be stored only in separate manager secret storage with mode `0640` or stricter; the manager's secret mount is read-only. For self-signed TLS the public certificate MUST be made available as a trust anchor. Existing credentials MUST NOT be silently replaced and an unavailable account MUST be reported honestly.
28. After the wizard, activation MUST proceed through the manager's validated write and DMS restart path without a host activation command, Compose profile or second job. Missing, invalid or unsafe start values MUST fail closed; no obsolete activation command is supported.
29. The manager MUST use the versioned adapter start set and `app/services/dms_start_writer.py` to atomically write one validated, non-secret bare value without newline per file under `docker/mailserver/managed/start/`. Symlinks, non-regular files, foreign-writable targets and invalid values MUST be rejected. Compose MUST use fixed `<NAME>__FILE` pointers equal to `value_file_pointers()` and MUST NOT carry operator-maintained DMS functional settings.
30. Session and backup keys MUST be generated securely for a new installation, kept outside SQLite, the repository, management backups and image layers, and never silently overwritten. Existing keys MUST be accepted only with mode `0400`, `0600` or `0440` and an owner of the manager identity or root, and MUST never be overwritten, rotated, `chmod`-ed or `chown`-ed automatically; any other mode (for example `0644`), a foreign owner, or an unreadable or invalid key MUST stop startup with the path and a recovery hint. The wizard MUST provide recovery-key or recovery-package export with explicit confirmation.
31. The manager MUST remain reachable without a configured domain or healthy DMS, and the GUI MUST report unknown or restarting states honestly. The wizard is offered only when installation state justifies it and only one session is active. Former `dms.env`, `dms-bootstrap`, the `dms` profile, `tools/activate-dms.sh` and volume migration paths are unsupported; the application MUST NOT detect, read, convert, delete or provide recovery for those former artifacts.
