# DMS Manager

DMS Manager ist eine schlanke Verwaltungsoberfläche mit REST-API für [Docker Mailserver](https://github.com/docker-mailserver/docker-mailserver) (DMS).

!!! info "Entwicklungsstand"

    Die Anwendung ist in Entwicklung. Es gibt noch keine installierbare Version.

## Zielbild

| Schicht | Aufgabe |
|---|---|
| DMS | unverändertes offizielles Upstream-Image |
| Management API | Änderungen an DMS über eine Apply Engine und versionierte DMS-Adapter |
| Web GUI | Verwaltung im Browser |

Management API und Web GUI laufen gemeinsam in einer FastAPI-Anwendung in einem Container, mit SQLite als Datenhaltung.

## Seiten

| Seite | Inhalt |
|---|---|
| [Erster Start](first-start.md) | Verwaltungsdatenbank und automatisches Initialpasswort |
| [Bestandsaufnahme](inventory.md) | analysierte Referenzprojekte und Befunde |
| [Lizenzen und Abhängigkeiten](licenses.md) | Lizenzen, Laufzeitabhängigkeiten, übernommener Code |
| [Reverse Proxy](reverse-proxy.md) | Caddy, vertrauenswürdige Proxies und HTTPS |
| [Prototyp](prototype.md) | Start mit Demodaten auf dem simulierten Adapter |
