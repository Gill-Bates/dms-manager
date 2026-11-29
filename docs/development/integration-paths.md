# Nicht nachgewiesene Integrationswege (Task 22)

Stand: 2026-11-28, DMS 17.0.0, Modell M2b. Grundlage: `.agents/contracts/integration/gate-result-17.0.0.json`. Der Manager hat keinen Docker-Socket, kein `setup`, kein `doveadm`, kein `postqueue` und schreibt nur in das verwaltete Verzeichnis. Die Entscheidungen erweitern diese Grenzen nicht.

| Task | Funktion | Entscheidung | Zustand im Produkt |
|---|---|---|---|
| 22.1 | Rspamd-Controller-API | nachgewiesen (S6b): Statistik | Statistik und Kachel „Spamquote“ verfügbar, sobald das Passwort bereitliegt; Listen, Scores, Filterregeln, Training nicht unterstützt |
| 22.2 | Logzugriff | b: nur mit Betreiberschritt und Anbindung | nicht unterstützt, Kachel „Mailverkehr – letzte 24 Stunden“ nicht verfügbar |
| 22.3 | Mail Queue | c: nicht umsetzbar im Zielbild | nicht unterstützt, Kachel „Mail Queue“ nicht verfügbar |
| 22.4 | Tatsächlicher Quota-Verbrauch | umgesetzt über Master-Account (Freigabe 2026-11-28) | Kachel „Quota-Verbrauch je Postfach“; ohne Master-Account „master account not provisioned“ |
| 22.5 | Container_Recreate | c: kein Mechanismus; Deployment_Export bleibt der v1-Weg | Freigabe des Projektverantwortlichen steht aus |
| 22.6 | DKIM-Erzeugung | b: nur mit Betreiberschritt, nicht nachgewiesen | nicht unterstützt |

## 22.1 Rspamd-Controller-API (b)

Gate-Operation 7 ist „nicht verifiziert“: Der Controller-Port 11334 war geschlossen, weil Rspamd im Gate-Lauf deaktiviert war. Es gibt weder Erreichbarkeit noch Authentifizierung als Nachweis. Die Controller-Anmeldung erlaubt außerdem Schreibzugriff (siehe Capability-Matrix, `spam_statistics`).

Betreiberschritt zum Nachweis:

1. Rspamd mit `GATE_ENABLE_RSPAMD=1` im Gate-Lauf aktivieren und das Gate wiederholen: `tools/run-limited.sh tools/integration-gate/run.sh 17.0.0 > report.json`.
2. Erreichbarkeit, Authentifizierung mit einem nur lesenden Zugang und den Umfang der Anmeldung belegen.
3. Erst danach Aufgaben für Statistik, Listen, Scores, Filterregeln, Training („bereits trainiert“) und die Sampler-Quelle `rspamd` anlegen.

## 22.2 Logzugriff (b)

Nachgewiesen ist nur das lesende Lesen von `mail.log` im geteilten Log-Volume (`/var/log/mail`), und nur vor dem ersten Neustart des DMS-Containers. Nach einem Neustart war `mail.log` nicht mehr lesbar. Die Kategorie `spam` (`rspamd.log`) lieferte keine Zeilen, `clamav.log` und `freshclam.log` sind nicht lesbar. Docker-Logs sind ohne Docker-API nicht realisierbar. Eine erreichbare Datei gibt keine andere Kategorie frei.

Die Dienstschicht ist vorhanden: `DmsViewService.logs` (Filter, Seiten bis 500 Zeilen, Maskierung von Geheimnissen). Es fehlen der Handler `read-logs` im V17-Adapter, ein Log-Volume im Manager und die Sampler-Quelle `log` für `mail.inbound` und `mail.outbound`.

Betreiberschritt vor der Umsetzung:

1. Das Log-Volume des DMS schreibgeschützt in den Manager einhängen.
2. Belegen, dass `mail.log` nach Neustart und nach Rotation lesbar bleibt (Dateirechte `0644` oder eine Gruppe, die der Manager hat). Der Gate-Lauf zeigt das bisher nicht.
3. Kategorien einzeln nachweisen; die Anzeige enthält Adressen und Client-IPs, deshalb bleibt die Maskierung Pflicht.

## 22.3 Mail Queue (c)

`postqueue` und `postsuper` sind ohne Docker-Socket nicht erreichbar, und ein anderer eng begrenzter Kanal ist nicht nachgewiesen. Die Funktion ist im Zielbild nicht umsetzbar. Die Operationen `list-queue` und `delete-queue-entries` bleiben im Vertrag, antworten „nicht unterstützt“, und die Kachel „Mail Queue“ bleibt „nicht verfügbar“.

## 22.4 Tatsächlicher Quota-Verbrauch (umgesetzt)

Ohne Postfachpasswort und ohne `doveadm` ist der Verbrauch nur über einen Dovecot-Master-Account lesbar. Der Projektverantwortliche hat diese Ausweitung am 2026-11-28 freigegeben (Anforderung 12.12, 52.27).

- Weg: `app/adapters/imap_quota.py` meldet sich als `<Postfach>*<Master>` über IMAP mit implizitem TLS (Port 993, Management-Netz) an und sendet nur `CAPABILITY`, `LOGIN`, `GETQUOTAROOT INBOX`, `LOGOUT`. Pro Postfach eine kurze Verbindung nacheinander (IMAP erlaubt kein zweites `LOGIN`), 10 s Zeitgrenze, 60 s Cache. Ein Fehler eines Postfachs lässt es `unknown` und bricht die übrigen nicht ab.
- Rechte: Ein Master-Benutzer kann technisch jedes Postfach öffnen. Der Code liest weder Ordner noch Mails (Befehlsliste per Test abgesichert); das Passwort ist zufällig, steht nur im Volume `manager-secrets` (Manager lesend, `0400`) und in keinem Log, Audit, Export, Backup oder Compose-YAML. Der Manager erhält keine Capability.
- Vertrauen: Zertifikatsprüfung mit Hostnamen `DMS_HOSTNAME`; im Modus `self-signed` ist das öffentliche Zertifikat (`imap-ca.pem`) der Vertrauensanker.
- Bestehende Installationen: unverändert, Meldung „master account not provisioned“ bis zum Betreiberschritt (`docs/first-start.md`, „Quota-Verbrauch: Master-Account“).
- Nachweis: `tests/integration/test_quota_usage_imap.py` gegen das gepinnte DMS-17.0.0-Image auf temporären Volumes (Verbrauch wächst nach Zustellung, Limit gleich Quota-Ziel, falsches Master-Passwort abgelehnt).

## 22.5 Container_Recreate (c)

Es gibt keine DMS-Schnittstelle, die den Container neu erstellt, und kein Signal, das eine Neuerstellung von einem Neustart unterscheidet (Gate: `recreate-mechanism` nicht realisierbar, `external-recreate` nicht verifiziert). Ein Mechanismus braucht außerdem die ausdrückliche Freigabe des Projektverantwortlichen. Bis dahin bleibt der Deployment_Export (Task 8.3) der v1-Weg: Der Betreiber wendet ihn an. Nachgewiesen ist, dass eine so angewendete Einstellung wirkt (Gate `deployment-setting`, `POSTFIX_MESSAGE_SIZE_LIMIT`); jede weitere Einstellung braucht eine eigene Probe.

## 22.6 DKIM-Erzeugung (b)

`setup config dkim` scheitert in M2b schreibgeschützt und ist ohne Socket nicht erreichbar. Das verwaltete Verzeichnis enthält nur die vier Konfigurationsdateien, keine Schlüsseldateien. Der Gate-Lauf hat weder Ablageort noch Format der Schlüssel in DMS 17.0.0 geprüft (`dkim_status` „nicht verifiziert“).

Betreiberschritt zum Nachweis:

1. Den Schlüssel auf dem Host mit dem Werkzeug des DMS erzeugen und den Ablageort in der Version 17.0.0 feststellen.
2. Festlegen, ob der öffentliche Teil für die DNS-Ausgabe aus einer Datei im verwalteten Verzeichnis gelesen werden kann; der private Schlüssel erscheint nie in Ausgaben.
3. Danach Aufgaben für Status, Freigegebene_Operation und DNS-Ausgabe anlegen.

## S6b-Stand (2026-11-28)

- 22.1: Gate-Operation 7 ist nachgewiesen (`GATE_ENABLE_RSPAMD=1`). Der Manager liest `GET /stat` mit dem Controller-Passwort aus der Datei `DMS_MANAGER_RSPAMD_PASSWORD_FILE` (Standard im Compose: `/var/lib/dms-manager/rspamd-controller-password`, vom Betreiber angelegt, nie im Compose). Dasselbe Passwort setzt der Betreiber im DMS in `rspamd/override.d/worker-controller.inc`. `DMS_MANAGER_RSPAMD_HOST` und `DMS_MANAGER_RSPAMD_PORT` überschreiben Host und Port. Die Controller-Anmeldung erlaubt auch Schreibbefehle; der Manager nutzt nur `/stat`.
- 22.2: Das Log-Volume ist im Compose lesend eingehängt und `read-logs` ist umgesetzt. `mail.log` wird nach Neustart und Rotation `root:root 0640` und ist für den Manager nicht lesbar: `log_access` bleibt „nicht verifiziert“, die Kachel „Mailverkehr“ „nicht verfügbar“.
- Passwortprüfung: Nach dem Apply meldet sich der Manager per IMAP-LOGIN (TLS, Port 993, `DMS_MANAGER_IMAP_PORT`, `DMS_MANAGER_IMAP_TLS_HOSTNAME`, `DMS_MANAGER_IMAP_CA_FILE`) mit dem vorgemerkten Passwort an. Der Klartext liegt nur im Speicher (zwölf Stunden, nach der Prüfung verworfen, nach einem Neustart weg) und wird nie gespeichert oder protokolliert. Annahme: erfolgreich; Ablehnung: abweichend; keine Verbindung oder kein Klartext: nicht beobachtbar.
