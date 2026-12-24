"""Probe gegen die installierten Paketmetadaten, nicht gegen ein Monkeypatch."""

from importlib.metadata import entry_points
from importlib.resources import files
from types import SimpleNamespace

from fastapi import FastAPI


def test_entrypoint_routen_menue_logout_und_package_data():
    eintrag = next(ep for ep in entry_points(group="classroom.plugins") if ep.name == "live-spiele")
    app = FastAPI()
    host = SimpleNamespace(menue={}, abmelden=[])
    eintrag.load()(app, host)

    pfade = {getattr(route, "path", "") for route in app.routes}
    assert {"/classroom/spiele", "/classroom/spiele/start", "/live-spiele.css"} <= pfade
    assert host.menue["spiele"] == "/classroom/spiele"
    assert len(host.abmelden) == 1
    assert files("classroom_live_spiele").joinpath("static/live-spiele.css").is_file()
