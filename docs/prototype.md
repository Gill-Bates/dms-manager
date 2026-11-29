# Prototyp mit Demodaten

Der Prototyp ist die bedienbare Oberfläche auf dem simulierten Adapter. Er verbindet sich mit keinem
DMS und hält die Datenbank im Arbeitsspeicher. Dass kein reales DMS angebunden ist, zeigt die obere
Leiste jeder angemeldeten Ansicht zentral als „DMS offline“; einzelne Werte sind nicht markiert. Sitzungen, CSRF-Schutz, Content-Security-Policy, Ratenbegrenzung und Audit-Log sind
dieselben wie im Produktbetrieb. Der Prototyp gibt keine Schreibvorgänge an ein DMS frei.

## Lokaler Start

```bash
DMS_MANAGER_DEMO_PASSWORD='mindestens-12-Zeichen' uv run --no-sync python -m app.prototype
```

Ohne `DMS_MANAGER_DEMO_PASSWORD` erzeugt der Start ein einmaliges Passwort und gibt es auf der
Standardausgabe aus. Die Konten `admin`, `operator` und `viewer` teilen sich dieses Passwort.
Der Server lauscht auf `127.0.0.1:8000`; `DMS_MANAGER_HOST` und `DMS_MANAGER_PORT` ändern das.

## Demodaten

Bei leerer Datenbank legt der Start drei Domains, 50 Postfächer, 20 Aliase und simulierte Zeitreihen
der letzten 24 Stunden mit der Quelle `simulated` an, darunter eine Messlücke. Der erste Ist-Zustand
wird als „Demo-Baseline“ übernommen. Ein Start auf nicht leerer Datenbank ändert nichts.

## Ablauf zum Ausprobieren

1. In einer Verwaltungsansicht eine Änderung vormerken, etwa die Quota eines Postfachs.
2. Unter „Configuration Review“ Änderung, Apply-Klasse und Abhängigkeiten prüfen und den Plan berechnen.
3. Unter „Apply Status“ den vollständigen Plan laden, bestätigen und das Ergebnis je Operation lesen.
4. Unter „Configuration Drift“ Abweichungen ansehen und wiederherstellen, beibehalten oder übernehmen.
