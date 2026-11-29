# Sicherung, Wiederherstellung und Update

Anforderungen 28, 29 und 46. Es gibt zwei getrennte Ebenen.

## Management_Backup

Die „Sicherung der Verwaltungsdaten“ enthält nur die SQLite-Datenbank der Verwaltung. Maildaten, DMS-Konfiguration, DKIM-Schlüssel, Sieve-Filter und Rspamd-Lerndaten stehen im Manifest als nicht gesichert; die Sicherung gibt sich nie als vollständige Wiederherstellung des Mailservers aus.

- Format: AES-256-GCM, der Kopf (Versionen, Manifest, Schlüssel-ID) ist authentifiziert. Daneben liegt eine Prüfsumme `<datei>.sha256`.
- Konsistenz: SQLite-Online-Backup; die Anwendung muss nicht angehalten werden.
- Schlüssel: `DMS_MANAGER_BACKUP_KEY` oder `DMS_MANAGER_BACKUP_KEY_FILE`, frühere Schlüssel über `DMS_MANAGER_BACKUP_PREVIOUS_KEY_FILES`. Ohne Schlüssel startet die Anwendung nicht; es gibt keine unverschlüsselte Sicherung.
- Ablage: `DMS_MANAGER_BACKUP_DIR` (Standard `backups`). Den Schlüssel getrennt von den Sicherungsdateien aufbewahren, sonst schützt die Verschlüsselung nichts.

### Sicherung erstellen

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" https://dms-manager.example/api/v1/backups
```

Die Antwort nennt Datei, Prüfsumme, Größe und `verified`. Erforderlich ist die Berechtigung für Einstellungen; jeder Versuch steht im Audit-Log (`backup.create`).

### Wiederherstellen

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"file": "management-backup-manual-<zeitstempel>.dmsbak", "confirmed": true}' \
  https://dms-manager.example/api/v1/backups/restore
```

1. Die Datei muss im Sicherungsverzeichnis liegen; Pfade und versteckte Dateien werden als `backup_not_found` abgewiesen.
2. Ohne `confirmed: true` antwortet die API mit `confirmation_required`.
3. Vor dem Ersetzen prüft der Dienst Prüfsumme, Kompatibilität (Schema nicht neuer als die Anwendung), Schlüssel und Datenbankintegrität. Ein Fehler lässt die laufenden Daten unverändert.
4. Danach legt er eine Sicherheitssicherung der aktuellen Daten an (`safety_backup` in der Antwort) und ersetzt den Inhalt.
5. Das Restore-Protokoll mit Prüfergebnissen steht in der Antwort und im Sicherungsverzeichnis; die Aktion steht als `backup.restore` im Audit-Log. Meldet die Antwort `protocol_persisted: false`, war die Wiederherstellung erfolgreich, nur das Protokoll konnte nicht geschrieben werden.
6. Eine ältere Sicherung hat ein älteres Schema; offene Migrationen laufen beim nächsten Start nach einer eigenen Sicherung.

Nach der Wiederherstellung Anmeldung, Benutzer und Einstellungen prüfen; angemeldete Sitzungen können ungültig sein.

## DMS_Backup

Das DMS_Backup (Maildaten, DMS-Konfiguration, DKIM) ist eine eigene Ebene und noch nicht umgesetzt. Es hängt am Gate-Ergebnis (Task 21). Bis dahin gilt nur das Management_Backup, und die Sicherung des Mailservers selbst bleibt Aufgabe des Betreibers.

## Update

1. Eine Sicherung erstellen und den Schlüssel sowie die Datei außerhalb des Hosts ablegen.
2. Neues Image oder Paket bereitstellen und die Anwendung neu starten.
3. Der Start legt vor jeder Migration eine Sicherung `pre-migration` an. Gelingt sie nicht, wird nicht migriert und die Anwendung startet nicht.
4. Die Kompatibilität zur DMS-Version prüft `GET /api/v1/compatibility/check?target_version=<version>`; eine nicht in der Capability_Matrix geführte Version gilt als nicht unterstützt.

Rückweg: Anwendung auf die alte Version zurücksetzen und die Sicherung aus Schritt 1 wiederherstellen. Ein neueres Schema lässt sich von einer älteren Anwendung nicht öffnen; die Wiederherstellung lehnt es ab.

## DMS_Backup

Die „Sicherung der DMS-Konfiguration“ (`app/services/dms_backup.py`) sichert nur die Dateien des verwalteten Volumes, für die das Gate den Zugriff nachgewiesen hat: Postfächer samt Passwort-Hashes, Aliase, Regex-Aliase und Quota-Soll. Sie ist von der Sicherung der Verwaltungsdaten getrennt; `GET /api/v1/backups/coverage` und die Seite System führen beide Umfänge getrennt auf.

- Format: der gesamte Inhalt (auch die Hashes) ist mit AES-256-GCM authentifiziert verschlüsselt, derselbe Schlüsselbund wie beim Management_Backup. Kopf mit Versionen, Manifest, Datei-Prüfsummen und Schlüssel-ID ist authentifiziert; daneben liegt `<datei>.sha256`.
- Konsistenz: die Dateien werden um einen Fingerabdruck herum gelesen; ändert sich das Volume währenddessen, wird erneut gelesen.
- Wiederherstellung: Prüfsumme, Format und DMS-Version (bei unbestätigter oder abweichender Version Abbruch), Entschlüsselung (falscher oder fehlender Schlüssel bricht ab) und Datei-Prüfsummen laufen vor dem ersten Schreiben. Vorher entsteht eine Sicherung des aktuellen Stands. Die Dateien werden über das verwaltete Volume geschrieben; DMS übernimmt sie über seinen Change-Detector.

### Nicht gesichert (Betreiberverfahren)

| Datenart | Verfahren des Betreibers | Getestet |
| --- | --- | --- |
| Maildaten | Volume `dms-mail-data` mit dem Host-Backup-Werkzeug sichern (Stopp oder Snapshot) | nein |
| DKIM-Schlüssel | `rspamd/dkim` in `dms-config` im Host sichern | nein |
| Sieve-Filter | Sieve-Verzeichnisse mit den Maildaten sichern | nein |
| Rspamd-Lerndaten | Statistikdateien in `dms-state` sichern | nein |
| mail-state | Volume `dms-state` sichern | nein |
| Übrige DMS-Konfiguration | Dateien in `dms-config` (TLS, Overrides) im Host sichern | nein |

Solange ein Verfahren keinen Testnachweis hat, steht die Wiederherstellungsabdeckung des Mailservers auf „teilweise“; ein vollständiger Mailserver-Restore wird nie behauptet.
