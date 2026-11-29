# Roadmap und Risiken

Stand: 2026-11-28. Anforderungen 19.9, 31.10 und 37. Die Reihenfolge folgt `.kiro/specs/dms-management-platform/tasks.md`; nicht Nachgewiesenes bleibt offen.

## Roadmap

| Stufe | Inhalt | Abhängigkeit | Risiko | Abnahmekriterium |
|---|---|---|---|---|
| Prototyp (erledigt) | Oberfläche, API und Apply_Engine auf dem simulierten Adapter | keine | gering | `tools/run-limited.sh uv run --no-sync pytest -n auto`, Playwright und `tools/check_contracts.py` grün |
| Integrationsnachweis (mit Einschränkung bestanden) | Gate gegen DMS 17.0.0 | offizielles Image | hoch | Gate-Ergebnis und Capability_Matrix ohne gesperrte Pflichtoperation |
| MVP | realer Adapter, Verifikation, Drift gegen das DMS (Tasks 19, 20) | Integrationsnachweis | hoch | Integrationstests gegen das Image grün, Schreibsperre aufgehoben |
| DMS_Backup | Sicherung im Umfang des Gate-Ergebnisses (Task 21) | Integrationsnachweis | mittel | Recovery-Test stellt eine Testinstanz her |
| Erweiterungen | Rspamd-Controller, Logzugriff, Queue, Quota-Verbrauch, Container_Recreate, DKIM (Task 22) | je Gate-Ergebnis | mittel | je Funktion `nachgewiesen` in der Capability_Matrix |

GridStack bleibt optional; die Abnahme des Standard-Dashboards hängt nicht davon ab. Aus der visuellen Referenz werden keine zusätzlichen Stalwart-Funktionen abgeleitet.

## Risiken

| Risiko | Wahrscheinlichkeit | Auswirkung | Gegenmaßnahme |
|---|---|---|---|
| DMS-Defekt der Substring-Auflösung (Gate-Operation 9): Adressen mit gemeinsamer Zeichenfolge werden falsch zugeordnet (Quota, SMTP-AUTH) | hoch, bereits beobachtet | hoch | Der Manager sperrt Adresskollisionen im Bestand ([ADR-001](adr-001.md)) |
| DMS-Version zur Laufzeit nur plausibilisiert, nicht ausgelesen | hoch, bereits beobachtet | mittel | Betreiberdeklaration mit Verhaltensproben; eine falsche Deklaration sperrt das Schreiben ([DMS-Versionsdeklaration](version-declaration.md)) |
| Gleichzeitige externe Schreibzugriffe auf DMS-Dateien | mittel | hoch | Sperrdatei, Ledger-Hash und Compare-and-swap erkennen einen Fremdschreiber (Gate-Kriterium Schreibkoordination nachgewiesen) |
| Handler-Zeitüberschreitung bricht die Operation nicht ab | mittel | mittel | Ergebnis gilt als „Ausführungszustand unbestimmt“; neuer Ist-Abgleich, keine automatische Wiederholung |
| Schlüsselverlust der Management-Sicherung | gering | hoch | Schlüssel getrennt von den Sicherungen aufbewahren ([Sicherung](../features/backup-restore.md)) |
| Image-Build benötigt ein Token für das private Repository | hoch | gering | Build nur in CI mit `RELEASE_TOKEN`; offen in Task 16 |

Nicht nachgewiesene DMS-Funktionen stehen als offene Risiken in `.agents/contracts/integration/capability-matrix.json` mit dem Status `nicht verifiziert` oder `nicht realisierbar`.
