# Reverse Proxy

DMS Manager läuft hinter einem vorhandenen Reverse Proxy unter einer eigenen Adresse,
beispielsweise `https://dms.example.org/`, ohne Unterpfad. TLS endet am Proxy; dieser leitet
alle Pfade einschließlich `/api/v1/`, `/ui/`, `/static/` und `/csp-report` an Port 8000 weiter.
Die Weboberfläche befindet sich noch in Entwicklung; die Proxy-Konfiguration gilt auch für
die vorhandene API und deren lokale Dokumentation.

## Caddy

Dieses Beispiel setzt Caddy auf demselben Host wie den auf Loopback veröffentlichten Manager-Port
voraus. `dms.example.org` ist durch den eigenen DNS-Namen zu ersetzen:

```caddyfile
dms.example.org {
    reverse_proxy 127.0.0.1:8000
}
```

Caddy behält bei einem HTTP-Upstream den ursprünglichen `Host` und setzt `X-Forwarded-For`
und `X-Forwarded-Proto`. Der Host muss der öffentlichen Adresse entsprechen, damit die
CSRF-Origin-Prüfung funktioniert. Siehe [Caddy: reverse_proxy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy#headers).

Bei Caddy in einem Container muss das Upstream-Ziel über dessen Netz erreichbar sein;
`127.0.0.1` bezeichnet dort den Caddy-Container. Ein bestehender Proxy kann über ein gemeinsames
Frontend-Netz auf `manager:8000` zugreifen. Am DMS-Container werden keine HTTP-Ports geöffnet.

## Vertrauenswürdige Proxies

Setze `DMS_MANAGER_TRUSTED_PROXIES` auf die IP-Adresse des Proxys, **wie sie beim Manager als
direkter Verbindungspartner ankommt**. Bei Docker-Portweiterleitung kann dies die Adresse des
Bridge-Gateways sein. Der Compose-Stack reicht die Variable an den Manager weiter.

```bash
# Beispieladresse: durch die tatsächliche Peer-IP des Proxys ersetzen.
export DMS_MANAGER_TRUSTED_PROXIES=192.0.2.10
```

Die kommaseparierte Liste akzeptiert IPv4-/IPv6-Adressen und CIDR-Netze. Ohne Eintrag werden
weitergeleitete Header ignoriert; `*` und ungültige Einträge verhindern den Start. Begrenze
die Liste auf den eigenen Proxy und mache den Backend-Port nur für diesen erreichbar.

Nur bei einem vertrauenswürdigen direkten Peer übernimmt die Anwendung `X-Forwarded-Proto`
für HTTPS und das `Secure`-Attribut der Cookies sowie `X-Forwarded-For` für Audit, Login-Sperre
und Rate-Limiting. In einer Proxy-Kette zählt von rechts die erste nicht vertrauenswürdige
Adresse. Der Proxy muss diese Header selbst setzen und darf fremde Werte nicht ungeprüft
als vertrauenswürdig weitergeben.

## Origin-Prüfung hinter TLS

Session-Anfragen, die Daten ändern, benötigen auch hinter dem Proxy einen gültigen
`Origin`-Header und CSRF-Token. Die Anwendung vergleicht den vollständigen Origin, also Schema,
Host und Port, mit dem Schema der Verbindung und dem `Host`-Header. Endet TLS am Proxy, kommt die
Anfrage beim Manager über HTTP an. Ohne passenden Eintrag in `DMS_MANAGER_TRUSTED_PROXIES` bleibt
das Schema `http`, der Browser sendet aber `Origin: https://dms.example.org`: Jede ändernde
Session-Anfrage, auch die Anmeldung, scheitert dann mit HTTP 403 `csrf_failed`.

Bei unverändert weitergereichtem `Host` genügt der Eintrag in `DMS_MANAGER_TRUSTED_PROXIES`.
Lässt sich der Proxy nicht als vertrauenswürdig eintragen oder schreibt er den `Host` um, gibt
`DMS_MANAGER_ALLOWED_ORIGINS` die öffentliche Adresse ausdrücklich frei. Die kommaseparierte Liste
enthält vollständige Origins ohne Pfad; der Compose-Stack reicht die Variable an den Manager weiter:

```bash
export DMS_MANAGER_ALLOWED_ORIGINS=https://dms.example.org
```

`X-Forwarded-Host`, `X-Real-IP` und `Forwarded` werden nicht ausgewertet.

Starte den Server mit `uv run --no-sync python -m app`. Bei einem eigenen Uvicorn-Startbefehl
verwende `--no-proxy-headers`, damit ausschließlich die konfigurierte Middleware über
vertrauenswürdige Header entscheidet.

## Prüfung

Prüfe über die öffentliche HTTPS-Adresse, dass `/health` antwortet, lokale Assets erreichbar
sind und die Anmeldung Cookies mit `Secure`, `HttpOnly` und `SameSite=Strict` setzt.
Zustandsändernde Session-Anfragen ohne Origin oder CSRF-Token müssen HTTP 403 liefern.
Bei aktivierten Live-Updates muss `/ui/events` ohne Antwortpufferung durchgereicht werden.

Die Header-Verarbeitung ist mit ASGI-Tests abgedeckt. Ein lokaler Caddy mit HTTPS wurde mit
Anmeldung, sicheren Session-Cookies, authentifizierter HTML-Seite, lokalen Assets und positiven
sowie negativen CSRF-Anfragen geprüft. Die vollständige GUI-Abnahme steht noch aus.
