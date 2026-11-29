# DMS-Versionsdeklaration

Der Manager liest die DMS-Version nicht aus DMS. Der Betreiber deklariert sie, der Manager prüft die Deklaration mit Verhaltensproben (Gate-Operation 1).

## Eingaben

Die Werte kommen aus der Deployment-Eingabe des Betreibers (zum Beispiel `.env` neben `docker-compose.yml`). Es sind keine DMS-Einstellungen, die GUI führt sie nicht.

| Variable | Bedeutung |
| --- | --- |
| `DMS_MANAGER_DMS_VERSION` | deklarierte DMS-Version, zum Beispiel `17.0.0` |
| `DMS_MANAGER_DMS_IMAGE_DIGEST` | Digest des eingesetzten Images, `sha256:<64 Hex-Zeichen>` |
| `DMS_MANAGER_DMS_HOST` | Host für die Proben (Compose-Standard: `mailserver`) |
| `DMS_MANAGER_DMS_MANAGED_DIR` | verwaltetes Verzeichnis (M2b); ohne diesen Wert bleibt der Adapter simuliert |

## Prüfung

- Das Paar aus Version und Digest muss eine geprüfte Kombination sein (`REVIEWED_RELEASES` in `app/adapters/version_declaration.py`, abgeglichen mit `tools/integration-gate/run.sh`).
- IMAP `CAPABILITY` muss `IMAP4rev1` enthalten, SMTP `EHLO` die Merkmale `starttls`, `size` und `8bitmime`. Es werden keine Zugangsdaten gesendet.
- Das Ergebnis gilt wenige Sekunden. Danach wird neu geprüft.

## Sperre und Anzeige

Fehlt die Deklaration, passt das Paar nicht oder widersprechen die Proben, bleibt die Version unbestätigt. Jede schreibende Operation ist gesperrt, Lesen funktioniert weiter. Der Grund steht im Feld `reason` von `/api/v1/system/status` und `/api/v1/compatibility` und damit in der GUI.

## Restrisiko

Die Proben belegen Plausibilität, nicht das Release. Eine falsche Deklaration für ein Image mit gleichem Verhalten wird nicht erkannt. Die Deklaration bindet außerdem nicht an die tatsächlich laufende Container-Identität; die erneute Attestierung nach einem Neustart bleibt offen (Task 1.8, Folgeaktion Operation 1).
