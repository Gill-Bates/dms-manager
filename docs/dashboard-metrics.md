# Dashboard-Kennzahlen

## Was gemessen wird

| Panel | Quelle | Nachweis |
| --- | --- | --- |
| Spam geprüft / abgelehnt oder Junk | Rspamd-Controller `/stat` | nachgewiesen |
| Mailaufkommen (`mail.inbound`, `mail.outbound`) | Verbindungen und authentifizierte Einlieferungen aus `mail.log`, nur angehängte Zeilen | Best-Effort, nicht erweitert |
| IMAP-Aktivität (Dovecot OpenMetrics) | nicht angebunden | nicht nachgewiesen, offen bis DMS-17-Integrationsgate |
| Top-Nutzer, Remote-IPs, letzte Nachrichten | keine Quelle | nicht nachgewiesen, nicht umgesetzt |
| Erfolgreich extern zugestellt | keine Quelle | nicht nachgewiesen, nicht umgesetzt |

Das Mailaufkommen zählt, was `mail.log` zeigt: `client=`-Zeilen, keine Zustellung. Vor der ersten
Messung gibt es keine Daten; der Reader setzt beim ersten Aufruf nur die Grundlinie. Ist `mail.log`
nach einem DMS-Neustart nicht lesbar, entsteht eine Lücke, nie eine Null. Rotation und Kürzung werden
über Inode, Kopf-Fingerabdruck und Offset erkannt; der ungelesene Rest der rotierten Datei wird, soweit
lesbar, nachgezählt. Zustand und kumulative Zähler liegen in SQLite (`log_cursor_state`), nur Zahlen.

## Zeiträume und Aufbewahrung

`GET /api/v1/metrics/timeseries?metric=...&range=24h|7d|30d|90d|1y`. Zeitstempel UTC mit `Z`,
Lücken als `null` mit `gap: true`, `coverage` je Punkt. Stufen und Größen: siehe
[ADR-003](development/adr-003-in-process-tsdb.md). Der Speicher ist für echte Adapter aktiv; der
simulierte Adapter bleibt bei den 24-Stunden-Zeilen in SQLite.

## Zeitreihen je Dashboard-Panel
| Panel / Reihe | Metrik | Quelle | Quelle belegt | Zeiträume und Stufe | Teilwerte (`partial`) | Gemischte Quellen (`mixed`) | Fehlende Daten | Echt oder simuliert |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Verkehr, Reihe Eingang | `mail.inbound` | `mail.log` (`client=`-Zeilen), Zähler `inbound` | Best-Effort, nicht belegt | 24 h: 5 min aus `raw`; 7 d: 15 min aus `raw`; 30 d: 1 h aus `raw`; 90 d: 6 h aus `1h`; 1 Jahr: 1 Tag aus `1d` | `value` ist `null`, Teilsumme in `partial`, `coverage` gültig/erwartet; das Diagramm markiert den Punkt (Raute) und nennt die Abdeckung im Tooltip und in der Zusammenfassung | `value` und `partial` sind `null`; das Diagramm zeigt eine Unterbrechung und nennt die Zahl gemischter Punkte in der Zusammenfassung | Lücke (`gap: true`, `value: null`) mit Grund (`missed`, `query_failed`, `counter_reset`); die Linie wird nie überbrückt, nie eine Null | echt nur mit echtem Adapter und `LOG_ACCESS`; sonst simulierte Demodaten (nur 24 h) |
| Verkehr, Reihe Ausgang | `mail.outbound` | `mail.log` (authentifizierte Einlieferungen), Zähler `outbound` | Best-Effort, nicht belegt | wie Eingang | wie Eingang | wie Eingang | wie Eingang | wie Eingang |
| Spam-Rate (Kachel) | `spam.scanned`, `spam.rejected_or_junk` | Rspamd-Controller `/stat`, Zähler `scanned`, `spam` | nachgewiesen | 24 h, `raw` (5 min), direkt aus dem Speicher; Rate nur aus Intervallen, in denen beide Werte gültig sind | nicht verwendet; die Kachel nennt `coverage` gültig/erwartet | Quellenwechsel setzt eine neue Zählerbasis (Lücke), kein Punkt wird über Quellen verrechnet | ohne gültiges Intervall keine Rate, Grund „keine gültigen Intervalle“ | echt mit echtem Adapter und `SPAM_STATISTICS`; sonst simuliert |
| Spam-Reihen über `GET /api/v1/metrics/timeseries` | `spam.scanned`, `spam.rejected_or_junk` | wie Spam-Rate | nachgewiesen | alle fünf Zeiträume wie oben | wie Verkehr | wie Verkehr | wie Verkehr | wie Spam-Rate |
| Postfächer, Warteschlange, DMS-Status, Änderungen, Drift, Kontingent | keine Zeitreihe | Adapter und SQLite | siehe jeweilige Kachel | nicht im Metrikspeicher | nicht zutreffend | nicht zutreffend | Kachelzustand `nicht verfügbar` mit Grund | nicht zutreffend |
Regeln, die für alle Reihen gelten:
- Der Metrikspeicher gehört nur zum echten Adapter. Mit dem simulierten Adapter gibt es kein `tsdb/`, die
  Reihen kommen aus den 24-Stunden-Zeilen in SQLite; jeder andere Zeitraum ergibt `UnsupportedRangeError`.
- Ein Punkt ist `complete`, wenn der Bucket voll abgedeckt ist und aus einer Quelle stammt. Die Obergrenze
  ist 800 Punkte je Antwort; die größte Auflösung (7 d, 672 Punkte) bleibt darunter.
- Das 5-Minuten-Raster ist das der Rohstufe. Ein Bucket mit 1 von 3 Werten hat 33 % Abdeckung und ist `partial`.
- Quelle `mixed` heißt: mehrere Quellen im selben Bucket; sie werden nie summiert.
- Fehlt die aktuelle Fähigkeit (`LOG_ACCESS` oder `SPAM_STATISTICS`) oder die Anbindung, antwortet die API mit
  Zustand `nicht verfügbar`, auch wenn der Speicher ältere Punkte hält. Ob gespeicherte Historie ohne aktuelle
  Quelle angezeigt wird, ist offen (R-09, Produktentscheidung, keine Verhaltensänderung).
## Bewusst keine externe TSDB

Containerzahl, ein Backup-Pfad, keine zusätzliche Angriffsfläche. Es gelangen nur Metriknamen,
Zeitstempel, Zahlen, Lückenkennzeichen und Quelle in den Speicher (Anforderung 51.7).

## Betreiberhinweis

Das Log-Volume muss für den Manager-Benutzer lesbar sein; nach einem DMS-Neustart kann `mail.log`
root-only sein (Gate-Fall log-access). Das ergibt Lücken, keine falschen Werte.
