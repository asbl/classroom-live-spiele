"""Eigene Umgebungskonfiguration des Plugins."""

import pytest

from classroom_live_spiele.config import aus_umgebung

NAMEN = ("OM_SPIELE_FERN_URL", "OM_SPIELE_FERN_CODE", "OM_SPIELE_FERN_ADMIN")


def _leeren(monkeypatch):
    for name in NAMEN:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name + "_FILE", raising=False)


def test_konfiguration_und_basis_urls(monkeypatch):
    _leeren(monkeypatch)
    monkeypatch.setenv("OM_SPIELE_FERN_URL", "http://127.0.0.1:8765/")
    monkeypatch.setenv("OM_SPIELE_FERN_CODE", "1234")
    monkeypatch.setenv("OM_SPIELE_FERN_ADMIN", "a" * 32)
    config = aus_umgebung(("https://classroom.example.org",))
    assert config.konfiguriert
    assert config.spiele_fern_url == "http://127.0.0.1:8765"
    assert config.base_urls == ("https://classroom.example.org",)


@pytest.mark.parametrize("werte,meldung", [
    ({"OM_SPIELE_FERN_CODE": "1234"}, "gemeinsam setzen"),
    (dict(zip(NAMEN, ("http://127.0.0.1:8765", "12345", "a" * 32))), "vierstellig"),
    (dict(zip(NAMEN, ("http://127.0.0.1:8765", "1234", "kurz"))), "mindestens 32"),
    (dict(zip(NAMEN, ("http://example.org", "1234", "a" * 32))), "nur auf Loopback"),
    (dict(zip(NAMEN, ("https://example.org/?x=1", "1234", "a" * 32))), "ist ungültig"),
])
def test_ungueltige_konfiguration(monkeypatch, werte, meldung):
    _leeren(monkeypatch)
    for name, wert in werte.items():
        monkeypatch.setenv(name, wert)
    with pytest.raises(RuntimeError, match=meldung):
        aus_umgebung()


def test_file_secret_gewinnt_wie_im_host(monkeypatch, tmp_path):
    _leeren(monkeypatch)
    secret = tmp_path / "admin"
    secret.write_text("b" * 32, encoding="utf-8")
    monkeypatch.setenv("OM_SPIELE_FERN_URL", "http://127.0.0.1:8765")
    monkeypatch.setenv("OM_SPIELE_FERN_CODE", "1234")
    monkeypatch.setenv("OM_SPIELE_FERN_ADMIN", "kurz")
    monkeypatch.setenv("OM_SPIELE_FERN_ADMIN_FILE", str(secret))
    assert aus_umgebung().spiele_fern_admin == "b" * 32
