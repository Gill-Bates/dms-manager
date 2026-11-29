# Zeit und Zahlen in der Oberfläche

Die Anwendung arbeitet intern ausschließlich in UTC: gespeicherte Zeitstempel, Logs, API-Antworten und Berechnungen.
Die Oberfläche zeigt Zeitstempel und Zahlen im Format des Browsers an, also mit dessen Sprache (Locale), Zeitzone sowie
Dezimal- und Tausendertrennzeichen. Eine Einstellung dafür gibt es nicht.

## So funktioniert es

- Der Server schreibt Zeitstempel als `<time class="local-time" datetime="2026-01-02T13:04:05Z" data-ts>`. Der Text darin
  ist UTC (`2026-01-02 13:04:05 UTC`) und bleibt stehen, wenn JavaScript fehlt oder der Wert ungültig ist.
- Zahlen stehen als `<span data-number="1234567.5">`. Prozentwerte tragen zusätzlich `data-number-style="percent"`,
  feste Nachkommastellen stehen in `data-fraction`.
- `app/static/js/locale-format.js` formatiert beim Laden und nach jedem HTMX-Austausch mit `Intl.DateTimeFormat` und
  `Intl.NumberFormat` ohne feste Locale. Verarbeitete Knoten tragen `data-init`; der Tooltip eines Zeitstempels zeigt den ISO-Wert in UTC.
- Die Diagramme (`dashboard-charts.js`) nutzen dieselben Funktionen für Achsenbeschriftung, Tooltip und Zahlenwerte.

- Das Quota-Widget (`quota-usage-chart.js`) liest rohe Bytes aus `data-bytes` und zeigt sie in KiB/MiB/GiB mit dem Zahlenformat des Browsers; Balkenbeschriftung, Achse und Tooltip folgen derselben Locale.
In Templates genügen die Filter `local_time` und `local_number(fraction=…, percent=…)` aus `app/web/locale_format.py`.

## Bewusst nicht umgestellt

- Logzeilen unter *Logs* werden unverändert angezeigt; sie stammen aus dem DMS und enthalten dessen Zeitangaben als Text.
- Die Zeitzone der Container (`TZ` in den Compose-Env-Dateien) betrifft nur die Logs des DMS, nicht die Anzeige.
