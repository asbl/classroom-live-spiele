"""Live-Spiele: Beitrittsseite, Raumstart und plugin-eigene Assets."""

from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse

from .broker import _einstellungen, spiele_page, spiele_start

STATIC = Path(__file__).parent / "static"


def _abmelden(antwort) -> None:
    antwort.delete_cookie("fern_admin", path="/spiele", secure=True, httponly=True, samesite="lax")


def register(app, host) -> None:
    # Im Standalone-Classroom gilt die bisherige Prüfung bereits beim Start. Im
    # eingebetteten Altbetrieb wird die Konfiguration spätestens bei der ersten Anfrage gelesen.
    if hasattr(app.state, "settings"):
        _einstellungen(app)
    host.menue["spiele"] = "/classroom/spiele"
    host.abmelden.append(_abmelden)

    @app.get("/classroom/spiele")
    async def _spiele_get(request: Request):
        return spiele_page(request, app, host)

    @app.post("/classroom/spiele/start")
    async def _spiele_start(request: Request):
        return await spiele_start(request, app, host)

    @app.get("/live-spiele.css", include_in_schema=False)
    async def _stil():
        return FileResponse(STATIC / "live-spiele.css", media_type="text/css")
