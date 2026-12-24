# Classroom Live-Spiele

In-Process-Plugin für den Classroom: öffentliche Beitrittsseite, Raumstart mit QR-Codes,
Legacy-Broker und Launch über den generischen Marketplace.

## Installation

Das Wheel zusammen mit `classroom-core==0.5.0` und `classroom-frontend==0.5.0` installieren.
Der Entry Point `live-spiele` aus der Gruppe `classroom.plugins` wird nach der Installation
standardmäßig geladen. Die gepinnte Host-API ist derzeit noch keine unabhängige öffentliche Fassade.

```sh
python -m pip install classroom-live-spiele
# Optional ausdrücklich steuern:
export OM_PLUGINS=live-spiele       # einschalten
export OM_PLUGINS=-live-spiele      # abschalten
```

Der entfernte Spieldienst mit Manifest-ID `lernspiele` liegt im separaten Repository
`spiele-fernsteuerung`. Für den Legacy-Broker gelten weiterhin `OM_SPIELE_FERN_URL`,
`OM_SPIELE_FERN_CODE` und `OM_SPIELE_FERN_ADMIN` (jeweils auch als `*_FILE`).

## Tests

```sh
python -m pytest tests
```

Die Integrationstests benötigen `classroom-frontend` und `classroom-core` aus den jeweils
passenden Host-Ständen. Das Wheel muss vor dem Test installiert sein, damit der echte Entry
Point und die Package-Data geprüft werden.
