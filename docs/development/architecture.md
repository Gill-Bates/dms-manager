# Architektur und Verträge

Stand: 2026-11-28. Anforderungen 1, 4, 12, 35, 36, 38, 42 und 43. Nachweisstatus je Aussage: Code unter `app/`, Verträge unter `.agents/contracts/`.

## Schichten

| Schicht | Ort | Aufgabe |
|---|---|---|
| Web_GUI | `app/web/`, `app/templates/`, `app/static/` | Server-gerenderte Ansichten, CSRF, CSP |
| Public_API_Contract | `app/api/v1/`, `.agents/contracts/public-api/openapi-v1.json` | `/api/v1`, Fehlercodes, Berechtigungen |
| Service_Layer | `app/services/` | Staging, Drift, Backup, Diagnose, Export/Import |
| Apply_Engine | `app/apply/` | Plan, Preflight, Ausführung, Verifikation, Kompensation |
| DMS_Adapter | `app/adapters/` | Übersetzung logischer Schlüssel in DMS-Operationen |
| Persistenz | `app/db/sqlite/` | SQLite, Migrationen, Repositories |

Die Web_GUI und die API rufen nur den Service_Layer. Der Service_Layer kennt keine DMS-Parameternamen, Dateiformate oder Pfade; diese stehen ausschließlich im versionsspezifischen Adapter (Anforderung 39). Verträge:

- `.agents/contracts/public-api/openapi-v1.json` wird aus der Anwendung erzeugt und von `tools/check_contracts.py` geprüft.
- `.agents/contracts/dms-adapter/*.json` legt je Freigegebene_Operation Parameter, Ergebnis, Fehler, Rolle, Zeitbegrenzung, Apply_Klasse und Mindestversion fest.
- `.agents/contracts/domain-model/canonical-model.json` und `.agents/contracts/settings/settings-schema.json` führen die logischen Schlüssel.
- `.agents/contracts/integration/capability-matrix.json` führt den Nachweisstatus je DMS-Funktion und DMS-Version.

## Zustandsmodell

| Zustand | Bedeutung |
|---|---|
| Desired_State | gewünschte Konfiguration der Verwaltungsdatenbank |
| Actual_State | zuletzt gelesener Zustand des DMS; je Schlüssel bekannt oder `unknown` |
| Candidate_State | Desired_State plus die Änderungen eines Change_Sets |
| Running_Configuration | vom DMS tatsächlich angewendeter Stand, nur über Verifikation belegt |
| Operational_State | Betriebsdaten wie Dienststatus, Queue, Metriken |

Ein Change_Set trägt eine Basisrevision. Weicht die aktuelle Revision ab, meldet die Prüfung einen Konflikt statt still zu überschreiben.

## Change_Set-Lebenszyklus

Statuswerte stehen in `app/services/staging.py` (`TRANSITIONS`):

```text
vorgemerkt  <-> in_pruefung -> in_anwendung
vorgemerkt  -> verworfen
in_anwendung -> erfolgreich | teilweise | fehlgeschlagen | konfliktbehaftet | awaiting_external_apply
awaiting_external_apply -> erfolgreich | teilweise | fehlgeschlagen | konfliktbehaftet | verworfen
konfliktbehaftet -> vorgemerkt
```

Die Übergänge nach `erfolgreich`, `awaiting_external_apply` und `in_anwendung` sind der Apply_Engine vorbehalten; das Staging erlaubt öffentlich nur Bearbeiten und Verwerfen.

## Mehrbenutzer-Change_Sets und Hashverfahren

- Mehrere Benutzer können getrennte Change_Sets vormerken. Die Prüfung berechnet Überschneidungen (`overlapping_key`, `shared_dependency`) und lehnt veraltete Basisrevisionen ab (`stale_base_revision`).
- Die Plan-ID ist ein SHA-256 über den kanonisch serialisierten Plan inklusive `change_set_id` (`app/apply/plan.py`); gleiche Operationsfolgen in verschiedenen Change_Sets haben verschiedene Plan-IDs.
- Der Revisionsnachweis eines Change_Sets ist ein SHA-256 über kanonisches JSON (`app/services/staging.py`).
- Passwörter liegen als PBKDF2-SHA256-Hash (`app/auth/passwords.py`); neue Hashes verlangen mindestens 100 000 Iterationen.

## Sicherheitsanforderungen und Komponenten

| Thema | Komponente | Test |
|---|---|---|
| Anmeldung, Sperre, Re-Authentifizierung | `app/auth/` | `tests/auth/` |
| Audit-Log | `app/audit/` | `tests/audit/` |
| CSRF, Header, Body-Limit, Ratenbegrenzung | `app/middleware/` | `tests/middleware/` |
| Verschlüsselung der Sicherung | `app/security/crypto.py`, `app/services/backup.py` | `tests/security/`, `tests/backup/` |
| Berechtigungen je Operation | `app/auth/roles.py`, `app/api/v1/` | `tests/api/` |
| Schreibsperre am DMS | `app/adapters/capability_matrix.py` | `tests/adapters/` |

## Status der DMS-Anbindung

Das Gate für DMS 17.0.0 ist mit Einschränkung bestanden (Modell M2b, [ADR-001](adr-001.md)). Die Capability_Matrix setzt `write_access` auf `freigegeben` und `version_detection` auf `bestaetigt`; ohne gültige Versionsdeklaration bleiben schreibende DMS-Operationen gesperrt (Anforderung 13.5). Was nachgewiesen ist, steht je Funktion mit Quelle in `.agents/contracts/integration/capability-matrix.json` und `.agents/contracts/integration/gate-result-17.0.0.json`. Alles nicht Nachgewiesene bleibt dort `nicht verifiziert`. Ohne `DMS_MANAGER_DMS_MANAGED_DIR` läuft der Manager auf dem simulierten Adapter ([Prototyp](../prototype.md), [DMS-Versionsdeklaration](version-declaration.md)).

## Diagramme

Schichten und Aufrufrichtung (Anforderung 38.2):

```mermaid
flowchart TD
    GUI[Web_GUI] --> SVC[Service_Layer]
    API[Public_API_Contract] --> SVC
    SVC --> ENG[Apply_Engine]
    SVC --> DB[(SQLite)]
    ENG --> ADP[DMS_Adapter]
    ENG --> DB
    ADP --> DMS[DMS_Container]
```

Change_Set-Lebenszyklus:

```mermaid
stateDiagram-v2
    [*] --> vorgemerkt
    vorgemerkt --> in_pruefung
    in_pruefung --> vorgemerkt
    vorgemerkt --> verworfen
    in_pruefung --> in_anwendung
    in_anwendung --> erfolgreich
    in_anwendung --> teilweise
    in_anwendung --> fehlgeschlagen
    in_anwendung --> konfliktbehaftet
    in_anwendung --> awaiting_external_apply
    awaiting_external_apply --> erfolgreich
    awaiting_external_apply --> verworfen
    konfliktbehaftet --> vorgemerkt
```

Apply-Ablauf mit externer Anwendung (`DeploymentExport`):

```mermaid
sequenceDiagram
    participant U as Betreiber
    participant E as Apply_Engine
    participant A as DMS_Adapter
    U->>E: Plan laden und bestätigen
    E->>A: Operationen ausführen
    E->>E: Export erzeugen, Status awaiting_external_apply
    U->>A: Export extern anwenden
    U->>E: Verifikation anstoßen
    E->>A: Running_Configuration lesen
    E->>E: Status und Snapshot setzen
```

## Offene Punkte

- Verschlüsselte Konfigurations-Snapshots (Anforderung 14.8) werden nicht wiederhergestellt: Die Apply_Engine hält keinen KeyRing, und nur der Zustands-Snapshot `configuration-state.json` ist wiederherstellbar. Der Punkt ist teilweise umgesetzt.
- Die Architekturentscheidung steht im [ADR-001](adr-001.md).
