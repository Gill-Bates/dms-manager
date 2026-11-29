# Ergebnisindex

Stand: 2026-11-28. Anforderung 38. Prototyp-Abnahme und spätere MVP-Freigabe sind getrennt: Der Prototyp läuft auf dem simulierten Adapter, die MVP-Freigabe verlangt das bestandene Gate.

| Ergebnis | Ablageort | Nachweisstatus |
|---|---|---|
| Technische Bestandsaufnahme | [Bestandsaufnahme](../inventory.md) | erstellt; kein Integrationsnachweis |
| Integrationsnachweis | `.agents/contracts/integration/gate-result-17.0.0.json` | Gate bestanden mit Einschränkung (17.0.0, M2b) |
| Container-Architektur | [Architektur](architecture.md), [ADR-001](adr-001.md), `docker/` | Tests unter `tests/deploy/`; Image-Build offen (Task 16) |
| Public_API_Contract | `.agents/contracts/public-api/openapi-v1.json` | `tools/check_contracts.py`, `tests/contracts/` |
| Adapterkonzept | `.agents/contracts/dms-adapter/` | `tests/adapters/` |
| Zustandsmodell, Change_Set-Lebenszyklus | [Architektur](architecture.md) | `tests/services/`, `tests/apply/` |
| Settings_Registry | `.agents/contracts/settings/settings-schema.json` | `tests/test_settings_registry.py` |
| Kompatibilitätsmatrix | `.agents/contracts/integration/capability-matrix.json` | `tests/adapters/test_capability_matrix.py` |
| GUI-Designsystem | `app/static/css/tokens.css`, `app/static/css/components.css` | `tests/layout/`, Playwright |
| Interaktiver Prototyp | [Prototyp](../prototype.md) | `tests/web/` |
| Sicherheitskonzept | [Architektur](architecture.md), [Reverse Proxy](../reverse-proxy.md) | `tests/auth/`, `tests/middleware/` |
| Backup- und Recovery-Konzept, Update | [Sicherung](../features/backup-restore.md) | `tests/backup/`, `tests/api/` |
| Lizenzen | [Lizenzen](../licenses.md) | `tools/list_licenses.py` |
| Roadmap und Risiken | [Roadmap](roadmap.md) | erstellt |
| Test- und CI-Strategie | `.github/workflows/`, `AGENTS.md` | CI-Läufe; Docker-Build und `actionlint` offen |

## Testmatrix Anforderungen 39 bis 49

| Anforderung | Gegenstand | Tests | Status |
|---|---|---|---|
| 39 | Contract-First-API, Adapter-Abstraktion | `tests/contracts/`, `tests/adapters/` | Tests vorhanden |
| 40 | Dienstkonfiguration, Funktionsprofile | `tests/test_settings_registry.py` | Tests vorhanden |
| 41 | Zustandsmodell, zwei Datenebenen | `tests/db/`, `tests/services/` | Tests vorhanden |
| 42 | Staged Configuration Management | `tests/services/test_staging.py`, `tests/web/test_changes.py` | Tests vorhanden |
| 43 | Apply Engine | `tests/apply/` | Tests vorhanden |
| 44 | Drift Detection | `tests/services/test_drift.py` | Tests vorhanden |
| 45 | Runtime- und Deployment-Konfiguration | `tests/config/`, `tests/apply/test_deployment_export.py` | Tests vorhanden |
| 46 | Backup und Recovery | `tests/backup/`, `tests/api/test_api_v1.py` | Tests vorhanden; 14.8 verschlüsselte Snapshots teilweise |
| 47 | Integrationsnachweis | `tests/integration_gate/`, `tools/integration-gate/` | Gate bestanden mit Einschränkung (17.0.0) |
| 48 | Contract-, State-, Apply- und Recovery-Tests | `tests/contracts/`, `tests/apply/`, `tests/tools/` | Tests vorhanden |
| 49 | GUI-Workflows | `tests/web/`, `tests/layout/` | Tests vorhanden; Browser-Läufe Chromium |

