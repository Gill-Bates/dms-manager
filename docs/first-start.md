# Erster Start mit Verwaltungsdatenbank

`python -m app` lädt GUI und API mit einer Datenbank unter `<Projektwurzel>/data/sqlite/dms-manager.sqlite`
und Sicherungen unter `<Projektwurzel>/data/backups`; das Verzeichnis `data/` wird beim Start angelegt.
`DMS_MANAGER_DATA_DIR` verlegt es, `DMS_MANAGER_DATABASE` und `DMS_MANAGER_BACKUP_DIR` überschreiben die
einzelnen Pfade. Für eine Vorschau ohne persistente Datenbank gibt es den
[Prototyp mit Demodaten](prototype.md).

## Speicherorte im Container

Das Image legt die Datenbank unter `/var/lib/dms-manager/manager.sqlite` und Sicherungen unter
`/var/backups/dms-manager` ab; im Compose-Stack ist dafür keine Variable zu setzen. Den Speicherort auf dem
Host bestimmen allein die Volume-Zuordnungen auf `/var/lib/dms-manager` und `/var/backups/dms-manager`.
Im Compose-Stack legt der einmalige Dienst `dms-bootstrap` diese Verzeichnisse selbst an und übergibt sie an
uid/gid `10001` (Modus `0700`); `mkdir` und `chown` von Hand entfallen, auch bei Bind-Mounts. Ohne Compose
(eigenes `docker run`) bereitet derselbe Befehl die Verzeichnisse vor:
`docker run --rm --user 0:0 --cap-drop ALL --cap-add CHOWN <Mounts> dms-manager:0.1.0 python -m app.provisioning prepare`.

Das verwaltete DMS-Verzeichnis (Modell M2b, [ADR-001](development/adr-001.md)) bindet der Stack aus
`DMS_MANAGER_MANAGED_HOST_DIR` ein, Standard `/srv/dms-manager/managed`. Der Manager schreibt dort, DMS liest
nur. Besitzer (`10001`) und Modus (`0750`) setzt `dms-bootstrap`. Compose kann `nosymfollow` nicht setzen und
legt den Bind-Quellpfad nicht an; das Verzeichnis muss deshalb vor dem Start ein eigener Mountpunkt mit dieser
Option sein, sonst folgt DMS dort abgelegten symbolischen Links. Das ist eine einmalige Betriebsvoraussetzung:

```bash
sudo install -d -m 0750 /srv/dms-manager/managed
sudo mount --bind /srv/dms-manager/managed /srv/dms-manager/managed
sudo mount -o remount,bind,nosymfollow,nosuid,nodev /srv/dms-manager/managed
findmnt -no OPTIONS /srv/dms-manager/managed   # muss nosymfollow enthalten
```

Damit der Mount einen Neustart übersteht, gehört er als Bind-Eintrag mit diesen Optionen in `/etc/fstab`.
DMS sieht die verwalteten Dateien (`postfix-accounts.cf`, `postfix-virtual.cf`, `postfix-regexp.cf`,
`dovecot-quotas.cf`) über relative Links im Config-Verzeichnis: `<config>/<Datei> -> managed/<Datei>`. Bei einer
frischen Installation legt `dms-bootstrap` Dateien und Links selbst an (siehe unten); eine bestehende Installation
stellt `adopt-managed` einmalig darauf um.

## Lokale Entwicklung

Die folgenden Befehle ergänzen die Host-, Port- und Session-Konfiguration für eine neue lokale
Datenbank. Den Backup-Schlüssel für weitere Starts und Wiederherstellungen aufbewahren und
wiederverwenden; ein neu erzeugter Schlüssel entschlüsselt keine früheren Backups.

```bash
cd /opt/dms-manager
export DMS_MANAGER_BACKUP_KEY="$(uv run --no-sync python -c 'import base64,secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())')"
uv run --no-sync python -m app
```

`DMS_MANAGER_SESSION_KEY` muss weiterhin gesetzt sein. Für den Entwicklungsport kann
`DMS_MANAGER_HOST=127.0.0.1` gesetzt werden; der Standardport ist 8000.

## Initialer Administrator

Bei einer leeren Benutzertabelle legt der Start automatisch `admin` an und zeigt ein zufälliges
Initialpasswort im Startterminal beziehungsweise in den Container-Logs an. Öffne
`http://localhost:8000/`. Die Anwendung leitet
zur GUI und ohne gültige Sitzung zur Anmeldung weiter.

Nach der Anmeldung mit dem Initialpasswort ist zunächst nur der Passwortwechsel zugelassen.
API- und Verwaltungszugriffe bleiben bis zum erfolgreichen Wechsel gesperrt. Anschließend
erneut mit dem neuen Passwort anmelden; Sitzungen mit dem Initialpasswort werden ungültig.
Bereits vorhandene Benutzer werden beim Start weder ersetzt noch zurückgesetzt.

Bis zum Wechsel liegt die wiederauffindbare Initialzugangsdatei
`.bootstrap-admin-credentials` neben der Datenbank, als reguläre Datei mit Modus `0600` für den
Dienstbenutzer. Ein Neustart zeigt sie nur erneut an, wenn sie noch zum aktiven Konto mit
ausstehendem Pflichtwechsel passt. Nach dem Wechsel wird sie entfernt. Sie ist kein Bestandteil
des SQLite-Management-Backups.

Änderungen an Python-Modulen werden bei `python -m app` erst nach einem Neustart geladen.
Für den Betrieb hinter HTTPS ist die [Reverse-Proxy-Konfiguration](reverse-proxy.md) relevant.

## Erststart des Compose-Stacks: automatische DMS-Bereitstellung

`docker compose up -d --build` genügt für den Erststart. Der einmalige Dienst `dms-bootstrap` läuft vor dem
DMS und vor der Management-App und beendet sich nach wenigen Sekunden. Er hat kein Profil und läuft bei jedem
`up`; er ist idempotent und ändert bereits vorbereitete oder bereitgestellte Daten nie. Zuerst führt er
`python -m app.provisioning prepare` aus: Er legt `/var/lib/dms-manager`, `/var/backups/dms-manager` und
`/srv/dms-managed` an, übergibt sie an uid/gid `10001` und setzt den Modus (`0700`, `0750` für das verwaltete
Verzeichnis). Wegen der Berechtigung `CAP_CHOWN`, die nur der Job erhält, müssen Sie nichts von Hand anlegen
oder mit `chown` ändern. Gehören vorhandene Dateien direkt in diesen Verzeichnissen (Datenbank, Sicherungen) einem
anderen Benutzer, korrigiert er auch diese. Symbolische Links, Unterverzeichnisse und mehrfach verlinkte Dateien
rührt er nicht an, und `dms-config`, `dms-tls` und `dms-bootstrap-secrets` bleiben außen vor. Danach
legt er bei einem leeren DMS Postmaster-Postfach, Konten-Datei und TLS-Dateien an. Die vier verwalteten Dateien
entstehen im verwalteten Verzeichnis (`/srv/dms-managed`, die Konten-Datei mit dem Postmaster, die übrigen leer);
im Config-Verzeichnis setzt der Job die relativen Links darauf und legt den Mountpunkt `managed/` an. Erst danach
übergibt er das verwaltete Verzeichnis samt Dateien an uid/gid `10001`. Ist es nicht leer, obwohl das Config-Verzeichnis
leer ist, bricht der Job vor jeder Änderung ab (Exit-Code 3). Nach erfolgreichem Bootstrap starten DMS und
Management-App unabhängig voneinander. Die App wartet nicht auf den DMS-Healthcheck; ihre Oberfläche ist verfügbar,
während DMS noch startet oder vorübergehend nicht erreichbar ist. Solange die Hintergrund-Erkennung die
DMS-Version nicht bestätigt hat, bleiben DMS-Änderungen gesperrt und nicht verfügbare Beobachtungen unbekannt.
Schlägt der Bootstrap fehl, starten DMS und Manager nicht. Der Dienst hat kein Netzwerk, keine Ports und keinen
Docker-Socket und schreibt nur in die genannten
Volumes. Die Management-App bleibt unprivilegiert (`cap_drop: ALL`, kein `gosu`, kein Entrypoint) und bekommt
keine zusätzlichen Rechte. Fehlen ihr dennoch Schreibrechte, endet sie mit einer Logzeile, die Pfad und
uid nennt und auf den Job `dms-bootstrap` verweist.
Nach `credentials --acknowledge` und dem Status `complete` oder `existing` kann das Volume
`dms-bootstrap-secrets` gelöscht werden.

### Einmalige Eingaben

Diese Werte setzen Sie einmal, etwa in einer `.env`-Datei neben `docker/docker-compose.yml`:

| Variable | Bedeutung |
|---|---|
| `DMS_HOSTNAME` | FQDN des Mailservers, zum Beispiel `mail.firma.de`. Platzhalter wie `mail.example.com` werden abgewiesen. |
| `DMS_MANAGER_BOOTSTRAP_DOMAIN` | Maildomain des ersten Postfachs `postmaster@<Domain>`. Sie wird nie aus dem Hostnamen abgeleitet. |
| `DMS_MANAGER_BOOTSTRAP_TLS_MODE` | `self-signed` (Vorgabe), `existing` oder `external`. |
| `DMS_SSL_TYPE` | DMS-Wert für `SSL_TYPE`, Vorgabe `manual`. Mit `external` ist `manual` unzulässig (siehe TLS). |
| `DMS_MANAGER_SESSION_KEY`, `DMS_MANAGER_BACKUP_KEY` | Management-Schlüssel wie bisher. |
| `DMS_MANAGER_BOOTSTRAP_MANAGED_DIR` | Pfad des verwalteten Verzeichnisses im Job, Vorgabe `/srv/dms-managed`. |

Der Bootstrap bricht bei fehlenden oder ungültigen Angaben mit einer Meldung ab (Exit-Code 2) und ändert nichts.
Über `DMS_MANAGER_OWNED_DIRS` (durch `:` getrennte absolute Pfade) lässt sich die Liste der vorbereiteten
Verzeichnisse ersetzen; Pfade, die `dms-config`, `dms-tls` oder `dms-bootstrap-secrets` überlappen, werden abgelehnt.

### Zugangsdaten des Postmaster-Postfachs

Das Passwort ist zufällig und unabhängig vom Passwort des Management-Administrators. Im DMS steht nur der
gesalzene SHA512-CRYPT-Hash. Das Klartextpasswort liegt in einer privaten Datei (`0600`) im Volume
`dms-bootstrap-secrets` und taucht in keinem Log auf. Einmal abrufen:

```bash
docker compose run --rm dms-bootstrap python -m app.provisioning credentials
```

Nachdem Sie das Passwort gesichert haben, entfernt dieser Aufruf die Datei:

```bash
docker compose run --rm dms-bootstrap python -m app.provisioning credentials --acknowledge
```

Neustarts erzeugen keine neuen Zugangsdaten und setzen bestehende nicht zurück.

### TLS: Test und Produktion

| Modus | Verwendung | Vertrauen |
|---|---|---|
| `self-signed` | Lokaler Erststart und Tests. Der Bootstrap erzeugt Schlüssel und Zertifikat mit SAN für `DMS_HOSTNAME` (365 Tage). | **Nicht öffentlich vertrauenswürdig.** Mail-Clients melden eine Warnung. Nicht für den Produktivbetrieb. |
| `existing` | Sie legen `fullchain.pem` und `privkey.pem` in das Volume `dms-tls`. Der Bootstrap prüft sie (Schlüsselpaar, SAN, Gültigkeit, Handshake) und überschreibt sie nie. | So vertrauenswürdig wie Ihre Zertifikatskette. |
| `external` | Sie verwalten TLS selbst und setzen dafür `DMS_SSL_TYPE` auf einen DMS-eigenen Typ wie `letsencrypt`. Der Bootstrap erzeugt und prüft keine TLS-Dateien. | Extern. |

`external` zusammen mit `DMS_SSL_TYPE=manual` bricht eine frische Erstbereitstellung vor jeder Änderung ab
(Exit-Code 3): `manual` verlangt Zertifikatsdateien, die `external` nicht anlegt, und der DMS würde in einer
Neustartschleife enden. Wählen Sie `self-signed`, `existing` oder einen anderen `DMS_SSL_TYPE`.

Der Wechsel zu einem öffentlich vertrauenswürdigen Zertifikat ist nicht ohne Vorbereitung automatisch möglich.
Dafür müssen Sie die Domain kontrollieren: öffentliche DNS-Einträge für `DMS_HOSTNAME`, bei HTTP-01 ein
erreichbarer Port 80, bei DNS-01 Zugangsdaten Ihres DNS-Anbieters. Das Zertifikat kann dann eine ACME-Software
Ihrer Wahl in das Volume `dms-tls` schreiben (Modus `existing`), oder Sie nutzen die ACME-Mechanik des DMS
(`external`, siehe die DMS-Dokumentation zu `SSL_TYPE`). Der Bootstrap warnt beim Start, wenn ein Zertifikat
abgelaufen ist oder in 30 Tagen abläuft.

### Quota-Verbrauch: Master-Account
Der Quota-Verbrauch je Postfach kommt über einen Dovecot-Master-Account (Anforderung 12.12). Auf einer frischen
Installation legt der Bootstrap dafür `dovecot-masters.cf` mit dem Eintrag `dms-manager-quota` an (gesalzener
SHA512-CRYPT-Hash) und schreibt das zufällige Klartextpasswort nur in das Volume `manager-secrets`
(`quota-master.json`, Modus `0400`, Besitzer `10001`). Der Manager bindet es schreibgeschützt unter
`/srv/manager-secrets` ein. Im Modus `self-signed` liegt dort auch `imap-ca.pem`, das öffentliche Zertifikat als
Vertrauensanker; geprüft wird gegen `DMS_HOSTNAME`.

Ein Master-Benutzer kann technisch jedes Postfach öffnen. Das ist eine bewusste Ausweitung der Rechte, begrenzt durch:
der Manager meldet sich als `<Postfach>*dms-manager-quota` über IMAP mit implizitem TLS (Port 993) im internen
Management-Netz an und sendet nur `CAPABILITY`, `LOGIN`, `GETQUOTAROOT INBOX` und `LOGOUT` (kein `SELECT`, kein
`FETCH`, keine Maildaten). Es gibt keinen Klartext-Rückfall. Das Passwort steht in keinem Log, Audit, Export, Backup
und in keiner Compose-Datei. Der Manager behält `cap_drop: ALL`. Das Ergebnis wird 60 Sekunden zwischengespeichert.

**Bestehende Installation:** Nichts wird automatisch angelegt oder geändert. Die Kachel meldet
„master account not provisioned“, bis Sie einmal Folgendes ausführen (Passwort mindestens 24 Zeichen):
```bash
PASSWORD="$(openssl rand -base64 33)"
docker compose exec mailserver setup dovecot-master add dms-manager-quota "$PASSWORD"
printf '%s\n' "$PASSWORD" | docker compose run --rm -T dms-bootstrap python -m app.provisioning quota-master --password-stdin
unset PASSWORD
```
Ist das Config-Verzeichnis für DMS schreibgeschützt, tragen Sie die Zeile `dms-manager-quota|{SHA512-CRYPT}<Hash>`
(Hash aus `doveadm pw -s SHA512-CRYPT`) selbst in `dovecot-masters.cf` ein. Nicht geprüft ist, ob DMS die Datei im
laufenden Betrieb übernimmt; im Zweifel `docker compose restart mailserver`. Bei einem eigenen Zertifikat einer privaten
CA legen Sie dessen Zertifikat als `imap-ca.pem` neben `quota-master.json` in `manager-secrets`.

### Wiederanlauf und bestehende Installationen

| Lage | Verhalten |
|---|---|
| Leere Volumes | Vollständige Erstbereitstellung. |
| Bereits bereitgestellt (Marker `complete`) | Nichts wird geändert; Zertifikat wird nur gelesen und geprüft. |
| DMS-Daten ohne Marker | Gilt als bestehende Installation: nichts wird geschrieben, Exit-Code 0. Sie bringen Ihr eigenes TLS mit. Sind die verwalteten Dateien keine Links ins Verzeichnis `managed/`, warnt der Job und nennt `adopt-managed`. |
| Marker `complete`, Dateien als echte Dateien im Config-Verzeichnis (Bootstrap vor Modell M2b) | Nichts wird geändert; der Job warnt und nennt `adopt-managed`. |
| Abgebrochen (Marker `pending`) | Setzt mit denselben Dateien und demselben Passwort fort. Weicht eine vorhandene Zieldatei ab, bricht der Bootstrap vor jeder Änderung ab (Exit-Code 3) und nennt die Datei. |
| Beschädigter Marker, beschädigtes Zertifikat, fehlende Rechte | Abbruch mit Hinweis (Exit-Code 3 oder 4), keine Änderung. |
| Verzeichnis der Management-App fehlt oder gehört `root` | `prepare` legt es an und übergibt es an `10001`; ein symbolischer Link statt eines Verzeichnisses wird abgelehnt (Exit-Code 4). |

Löschen Sie den Marker `.dms-manager-provisioning.json` nicht, solange DMS-Daten existieren. Den Zustand zeigt
`docker compose run --rm dms-bootstrap python -m app.provisioning status` (`fresh`, `pending`, `complete`, `existing`).
Bei `complete` und `existing` meldet `status` zusätzlich im Log, wenn die verwalteten Dateien nicht als Links ins Verzeichnis `managed/` eingebunden sind.

### Bestehende Installation auf das verwaltete Verzeichnis umstellen
Liegen die verwalteten Dateien als echte Dateien im Config-Verzeichnis, sieht die Management-App sie nicht, und ihre
Änderungen erreichen DMS nicht. Der Bootstrap ändert so eine Installation nie von selbst (`status` und `provision` warnen
nur). Die Umstellung ist ein ausdrücklicher, wiederholbarer Befehl:
```bash
docker compose stop manager
docker compose run --rm --cap-add DAC_OVERRIDE dms-bootstrap python -m app.provisioning adopt-managed
docker compose restart mailserver
docker compose start manager
```
`--cap-add DAC_OVERRIDE` ist nur für diesen Aufruf nötig: Das verwaltete Verzeichnis gehört `10001`, der Job läuft als `root`
mit `CAP_CHOWN` und könnte es sonst nicht beschreiben. Der Befehl prüft zuerst alle vier Dateien und ändert nichts, wenn
ein Eintrag unsicher ist: ein Link auf ein anderes Ziel, ein Link im verwalteten Verzeichnis, eine mehrfach verlinkte Datei,
ein anderer Dateityp oder eine Datei im verwalteten Verzeichnis mit anderem Inhalt (Exit-Code 3). Dann kopiert er jede
vorhandene Datei in `<config>/.dms-manager-adopt-backup/<UTC-Zeitstempel>/` (Modus `0600`), legt sie im verwalteten Verzeichnis
an (Modus `0644`, Besitzer `10001`) und ersetzt sie im Config-Verzeichnis atomar durch den relativen Link. Fehlende Dateien
entstehen leer. Ein zweiter Aufruf ändert nichts und legt kein weiteres Backup an. Das Backup enthält Passwort-Hashes und bleibt
privat; löschen Sie es erst, wenn der Betrieb geprüft ist.

### Zurücksetzen nach einem fehlgeschlagenen frischen Erststart

Nur wenn noch keine DMS-Daten existieren (kein Postfach wurde genutzt, keine Mails liegen vor):

```bash
docker compose down
docker volume rm <projekt>_dms-config <projekt>_dms-tls <projekt>_dms-bootstrap-secrets
```

Danach Eingaben korrigieren und neu starten. Volumes mit DMS-Daten (`dms-data`, `dms-state`)
bleiben unberührt; mit vorhandenen Daten wird nichts gelöscht, sondern aus einem Backup wiederhergestellt.

### Anzeige in der GUI

Die Seite „Configuration Drift“ zeigt oben vier unterscheidbare Zustände. Sie werden nur gelesen; die
Seite wendet nichts an und gibt keine DMS-Schreiboperation frei.

| Zustand | Quelle |
|---|---|
| DMS automatisch vorbereitet | Marker `.dms-manager-provisioning.json` im schreibgeschützten Mount `/srv/dms-config` hat den Zustand `complete`. Zeitangaben erscheinen im Format Ihres Browsers. |
| DMS betriebsbereit | Der letzte Lesevorgang des tatsächlichen DMS-Zustands war vollständig und nicht simuliert. |
| Initialübernahme ausstehend | Es gibt noch keinen bestätigten Snapshot. |
| Initialübernahme bestätigt | Der Snapshot mit Herkunft `bootstrap` ist bestätigt. |

### Verhältnis zur Initialübernahme

Der Bootstrap erzeugt nur die native DMS-Erstkonfiguration vor dem ersten Start. Er gibt keine regulären
Schreiboperationen der Management-App frei und übernimmt nichts in den Desired State. Der Administrator
prüft und bestätigt die Initialübernahme weiterhin selbst; erst danach entsteht der Snapshot mit Herkunft
`bootstrap`. Das Integrations-Gate bleibt davon unberührt.

### Prüfung gegen das offizielle DMS-Image

```bash
tools/run-limited.sh tools/provisioning-integration/run.sh
```

Der Test bereitet temporäre Verzeichnisse vor, startet das offizielle DMS-Image und prüft TLS, IMAP- und
SMTP-Anmeldung mit richtigem und falschem Passwort, `POSTMASTER_ADDRESS` und einen Neustart. Produktive
Volumes bleiben unberührt. Das Zusammenspiel mit dem echten Adapter prüft
`tools/run-limited.sh uv run --no-sync pytest -m dms_integration tests/integration/test_provisioning_dms.py`: frischer
Bootstrap, DMS-Start, IMAP-Anmeldung des Postmasters, Postmaster in der Adapter-Liste, per Adapter angelegtes Postfach in
DMS wirksam, und dasselbe nach `adopt-managed` auf einer Installation mit echten Dateien. Die Tests brauchen `sudo` oder `root`
für den `nosymfollow`-Mount.
### Eigener Entwicklungs-Stack mit Bind-Mounts
`docker/docker-compose-dev.yml` ist nicht versioniert. Für Bind-Mounts wie `./data` und `./backups` ergänzen Sie
den Job und den Manager so; `./data` und `./backups` müssen nicht vorab angelegt werden:
```yaml
services:
  dms-bootstrap:
    # kein "profiles": der Job läuft bei jedem `docker compose up -d`
    cap_drop: [ALL]
    cap_add: [CHOWN] # nur der Job; der Manager bekommt keine Capability
    volumes:
      - ./config:/srv/dms-config
      - ./data:/var/lib/dms-manager
      - ./backups:/var/backups/dms-manager
  manager:
    depends_on:
      dms-bootstrap:
        condition: service_completed_successfully
        required: false
```
Die vorhandenen Einträge des Jobs (Image, Befehl, `user: "0:0"`, `read_only`, `network_mode: none`,
`no-new-privileges`) bleiben. Existiert der Ordner `./data` bereits mit `root` als Besitzer, übergibt der Job ihn
beim nächsten `docker compose up -d` an `10001`.
