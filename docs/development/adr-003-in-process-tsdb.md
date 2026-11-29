# ADR-003: Eingebetteter Metrikspeicher statt externer Zeitreihendatenbank

Status: angenommen (Nutzerentscheidung: keine VictoriaMetrics, keine externe TSDB).

## Entscheidung

Langzeitmetriken liegen in einem kleinen, dateibasierten Speicher im Manager-Prozess
(`app/metrics/tsdb.py`): eine JSONL-Datei je Metrik und Stufe, gzip-Archive, `fcntl`-Sperre,
atomares Ersetzen mit `fsync`. Verzeichnis: `tsdb/` neben der SQLite-Datei im Manager-Datenvolume
(Verzeichnis `0700`, Dateien `0600`). `metric_samples` bleibt unverändert im Schema; die Zeilen werden
einmalig übernommen (`app/metrics/takeover.py`), danach schreibt der Sampler nur noch in den Speicher.

## Gründe

- Containerzahl (Anforderung 4.4) bleibt unverändert; kein Exporter, kein Prometheus-Stack.
- Ein Backup-Pfad: der Speicher liegt im Datenvolume und wird mit der Sperre des Speichers gesichert.
- Keine neue Angriffsfläche und kein Netzwerkdienst; Betrieb ohne Internet.
- SQLite-Rollups wurden verworfen: Rohdaten, Aggregate und Retention wären an checksummierte
  Migrationen gebunden, und eine Löschung mit Aggregation wäre in einer Transaktion mit dem
  Verwaltungszustand statt in einer eigenen, wiederholbaren Wartung.

## Aufbewahrung und Auflösung

| Stufe | Inhalt | Aufbewahrung |
| --- | --- | --- |
| `raw` | ein Punkt je 5 Minuten (Delta, Rohzähler, Quelle, Lückengrund) | 30 Tage |
| `1h` | Summe je Stunde, Abdeckung | 366 Tage |
| `1d` | Summe je Tag aus `1h`, Abdeckung | 366 Tage |

Stundenaggregate werden bei neuen Rohdaten neu berechnet (nie mit geringerer Abdeckung überschrieben).
Rohpunkte werden nur gelöscht, wenn der Stundenaggregat der abgelaufenen Stunde dauerhaft geschrieben
(`fsync`, atomar ersetzt) und mindestens so vollständig wie die Rohdaten ist; Prune schreibt die neue
Datei zuerst und entfernt Archive erst danach. Stunden ohne gültigen Punkt bleiben Lücken; Teilabdeckung steht als
`coverage` im Punkt. Größe: ein Rohpunkt hat etwa 70 Byte, also 288 je Tag und Metrik, rund 20 KB
je Tag, 600 KB je 30 Tage; Stunden- und Tagesstufe zusammen etwa 0,7 MB je Metrik und Jahr. Vier
Metriken: unter 5 MB im Jahr, archiviert gzip-komprimiert deutlich weniger.

Abfrage je Zeitraum (höchstens 800 Punkte): 24 h = 5 min (288), 7 d = 15 min (672), 30 d = 1 h (720),
90 d = 6 h aus der Stundenstufe (360), 1 Jahr = 1 Tag aus der Tagesstufe (365). Die Abdeckung eines
Buckets ist der Anteil der erwarteten 5-Minuten-Intervalle mit Wert; ein Bucket mit 1 von 3 Werten
hat 33 %, die API setzt dann `partial`.

## Sperren und Wiederanlauf

Reihenfolge: Thread-Sperre, dann `flock` auf `.lock`. Anfügen, Rotation, Prune, Wiederherstellung und
`snapshot_to` nehmen dieselbe Sperre, ein Snapshot sieht keine halbe Rotation. Temporäre Dateien
(`.part`, `.new`) werden beim Start entfernt (`recover`); da Datendateien nur atomar ersetzt werden und
Leser je Zeitstempel die letzte Zeile nehmen, ist ein Abbruch an jeder Stelle wiederholbar.

## Datenintegrität (Abnahmepunkte 1 bis 6)

- Stundenaggregat: speichert Maske der verbrauchten Minutenfelder und einen Fingerabdruck ihrer Werte. Rohdaten
  werden nur ganze Stunden hinter dem Cutoff gelöscht, und nur wenn Maske, Wert und Fingerabdruck zu den
  vorhandenen Rohpunkten passen (oder die Stunde schon früher gelöscht wurde und das Feld in der Maske steht).
- Verspätete Rohpunkte für eine bereits gelöschte und aggregierte Stunde werden nicht eingerechnet: Prune
  entfernt sie und zählt sie (`MetricStore.rejected_late`, Datei `.rejected-late`, bei einem Absturz höchstens
  überzählt, nicht unterzählt, nicht Teil der Sicherung). Eine Korrektur desselben Zeitstempels einer schon
  gelöschten Stunde gilt als bereits verbrauchter Punkt und ändert das Aggregat nicht.
- Quellen: ein Bucket aus mehreren Quellen wird nicht summiert, sondern als `mixed` gekennzeichnet (Stunden-
  aggregat: Quelle `mixed`). Ein Quellenwechsel setzt im Sampler eine neue Zählerbasis (Lücke, keine Spitze).
- Unvollständiger Bucket: `value` ist `null`, die Teilsumme steht in `partial`, die Abdeckung in `coverage`;
  `complete` ist nur bei voller Abdeckung und einer Quelle wahr (wie `metrics.py` für die 24-h-Stufe).
  Ein gemischter Bucket hat weder `value` noch `partial`.
- Lesen: `query` hält die Speichersperre. Archive heißen nach dem neuesten Zeitstempel darin, der Namensfilter
  überspringt also nur Dateien, die beweisbar vor dem Fenster liegen. Ältere, nach dem letzten Zeilenpunkt
  benannte Archive einmalig löschen oder umbenennen.
- Übernahme `metric_samples`: der Marker `.imported-metric-samples` hält importierte und übersprungene Zeilen;
  `complete` nur ohne übersprungene Zeile, sonst läuft die Übernahme beim nächsten Start erneut und lässt
  vorhandene Punkte unverändert.
- Wiederherstellung: schlägt der Metrikteil fehl, ist das Ergebnis `partial` (Service, API-Feld `result`,
  Meldung in der Oberfläche, Audit-Ergebnis `partial`); die Konfiguration bleibt wiederhergestellt, `tsdb/` bleibt
  unverändert. Die Sicherung vor einer Wiederherstellung enthält die Metriken; die Sicherung vor einer Migration
  nicht, da Migrationen die Metrikdateien nie berühren und der Speicher dann noch nicht angebunden ist.
- Speicher: der Metrikteil wird Datei für Datei kopiert, als TAR auf Platte geschrieben und in Blöcken von
  1 MiB einzeln authentifiziert verschlüsselt (Blockindex und Endekennzeichen im AAD); die entpackte Größe ist
  auf 2 GiB begrenzt. Die Datenbankkopie selbst wird weiterhin im Ganzen gehalten.
- Lesepfade: Sampler, Zeitreihen-API und die Spam-Rate-Kachel lesen und schreiben denselben Speicher
  (`Services.use_metric_store`); ohne echten Adapter gibt es keinen Speicher und nur die 24-Stunden-Zeilen in SQLite.
- Offen: R-09, gespeicherte Historie auch ohne aktuelle Fähigkeit anzeigen, ist eine Produktentscheidung.
