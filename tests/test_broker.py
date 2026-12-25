"""Tests für das Hosten von Live-Spielen mit beliebig vielen Gruppen."""

import asyncio
import html
import os
import re
from http.cookies import SimpleCookie
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient

from classroom_core import instances
from classroom_core.config import Settings
from classroom_live_spiele import broker as spiele
from classroom_frontend.admin import create_owner
from classroom_frontend.main import create_app


def _settings():
    return SimpleNamespace(
        spiele_fern_url="http://127.0.0.1:8765",
        spiele_fern_code="1234",
        spiele_fern_admin="geheimes-admin-token",
        base_urls=["https://classroom.example.org", "https://alias.example.org"],
    )


ADMIN_PASSWORT = "Testpasswort-123"
ADMIN_TOKEN = "test-admin-token-1234567890-abcdef"


@pytest.fixture
def classroom_client(tmp_path, monkeypatch):
    """Echte ASGI-Routen mit echtem Lehrkraft-Login; nur der externe Spiele-Dienst ist gemockt."""
    for key in list(os.environ):
        if key.startswith(("OM_", "LTI_")) or key.endswith("_FILE"):
            monkeypatch.delenv(key, raising=False)
    for key in ("CODE_PEPPER", "TEACHER_PASSWORD_HASH", "PUBLISH_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OM_PRODUCT", "classroom")
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CODE_PEPPER", "test-pepper")
    monkeypatch.setenv("TEACHER_PASSWORD_HASH", "test-hash")
    monkeypatch.setenv("PUBLISH_KEY", "test-key")
    settings = Settings.from_env()
    instances.provision(settings, tmp_path / "initial", split=False)
    monkeypatch.setenv("OM_DATA_DIR", str(tmp_path / "initial" / "classroom"))
    monkeypatch.setenv("OM_BASE_URL", "https://testserver")
    monkeypatch.setenv("OM_SPIELE_FERN_URL", "http://127.0.0.1:8765")
    monkeypatch.setenv("OM_SPIELE_FERN_CODE", "1234")
    monkeypatch.setenv("OM_SPIELE_FERN_ADMIN", ADMIN_TOKEN)
    settings = Settings.from_env()
    create_owner(settings, "admin", ADMIN_PASSWORT)
    cookie = SimpleCookie()
    cookie["fern_admin"] = ADMIN_TOKEN
    monkeypatch.setattr(spiele, "_admin_session", lambda current, owner: cookie)
    calls = []

    def reservieren(current, raum, owner, legacy):
        calls.append((raum, owner, legacy))
        nummer = int(raum.rsplit("-g", 1)[1]) if "-g" in raum else 1
        return {"ok": True, "raum": raum, "code": f"{300000 + nummer:06d}", "legacy": legacy}

    monkeypatch.setattr(spiele, "_raum_reservieren", reservieren)
    with TestClient(create_app(), base_url="https://testserver") as client:
        yield client, calls, ADMIN_TOKEN


class _Request:
    def __init__(self, form=None, host="classroom.example.org", user="lehrkraft"):
        self._form = form or {}
        self.url = SimpleNamespace(hostname=host)
        self.user = user

    async def form(self):
        return self._form


class _Host:
    def lehrkraft(self, request):
        return None if request.user else HTMLResponse("Anmeldung erforderlich", status_code=401)

    def benutzer(self, request):
        return request.user

    def seite(self, request, titel, body, status=200):
        return HTMLResponse(body, status_code=status)

    async def launch(self, request, plugin_id, optionen=None):
        raise AssertionError("Im Legacy-Test darf kein Marketplace-Launch erfolgen")


def _start(monkeypatch, form, host="classroom.example.org", user="lehrkraft", codes=None):
    # Dieser Test prüft den Broker ohne installiertes Spiele-Plugin.
    monkeypatch.setattr(spiele, "_spiele_plugin", lambda app: None)
    cookie = SimpleCookie()
    cookie["fern_admin"] = "geheimes-admin-token"
    monkeypatch.setattr(spiele, "_admin_session", lambda settings, owner: cookie)
    einstellungen = _settings()
    app = SimpleNamespace(state=SimpleNamespace(
        settings=einstellungen, live_spiele_settings=einstellungen))
    calls = []
    vergebene_codes = dict(codes or {})

    def reservieren(settings, raum, owner, legacy):
        calls.append((raum, owner, legacy))
        code = vergebene_codes.setdefault(raum, f"{100000 + len(vergebene_codes):06d}")
        return {"ok": True, "raum": raum, "code": code, "legacy": legacy}

    monkeypatch.setattr(spiele, "_raum_reservieren", reservieren)
    response = asyncio.run(spiele.spiele_start(_Request(form, host, user), app, _Host()))
    return response, calls


def _links(body):
    return [html.unescape(url) for url in re.findall(r'href="([^"]+)"', body)]


def test_gruppen_raum_und_pad_link_sind_eindeutig():
    assert spiele._gruppen_raum("klasse", 1) == "klasse-g01"
    assert spiele._gruppen_raum("klasse", 32) == "klasse-g32"
    request = _Request()
    url = spiele._pad_url(request, _settings(), "klasse-g02", "bingo", "654321")
    teile = urlsplit(url)
    assert teile.scheme == "https"
    assert teile.netloc == "classroom.example.org"
    assert teile.path == "/spiele/pad"
    assert parse_qs(teile.query) == {
        "spiel": ["bingo"], "code": ["654321"], "raum": ["klasse-g02"]
    }
    assert "geheimes-admin-token" not in url
    assert "owner=" not in url


def test_pad_link_nur_auf_konfigurierter_domain():
    with pytest.raises(spiele.SpieleFehler):
        spiele._pad_url(_Request(host="angreifer.example"), _settings(), "klasse-g01", "quiz")


def test_start_erzeugt_n_unabhaengige_gruppen_mit_qr(monkeypatch):
    codes = {f"klasse-g{nr:02d}": f"65432{nr}" for nr in (1, 2, 3)}
    response, calls = _start(monkeypatch, {
        "raum": "klasse", "spiel": "bingo", "modus": "gruppen", "gruppen": "3"
    }, codes=codes)
    body = response.body.decode()
    assert response.status_code == 200
    assert body.count('class="qr-code"') == 3
    assert sorted(call[0] for call in calls) == ["klasse-g01", "klasse-g02", "klasse-g03"]
    assert len({call[1] for call in calls}) == 1
    assert all(call[2] is False for call in calls)
    owner = calls[0][1]
    for nr in (1, 2, 3):
        raum = f"klasse-g{nr:02d}"
        code = codes[raum]
        assert raum in body
        assert f"spiel=bingo&amp;code={code}&amp;raum={raum}" in body
        assert f"/spiele/g/bingo?code=1234&amp;raum={raum}&amp;owner={owner}" in body
    assert "geheimes-admin-token" not in body
    assert 'value="1234"' not in body  # kein verstecktes Admin- oder Session-Feld
    for url in _links(body):
        if "/spiele/pad" in url:
            assert "owner=" not in url


def test_gemeinsamer_raum_bleibt_ohne_gruppensuffix_und_legacy_code(monkeypatch):
    response, calls = _start(monkeypatch, {"raum": "klasse", "spiel": "bingo"},
                             codes={"klasse": "654321"})
    body = response.body.decode()
    assert response.status_code == 200
    assert body.count('class="qr-code"') == 1
    assert [(raum, legacy) for raum, _owner, legacy in calls] == [("klasse", True)]
    assert "raum=klasse-g01" not in body
    assert "spiel=bingo&amp;code=654321&amp;raum=klasse" in body
    assert "Der bisherige vierstellige Code" in body
    assert "Turnier-Anzeige öffnen" in body


def test_start_ohne_spiel_und_modus_nutzt_quiz_und_klassenraum(monkeypatch):
    response, calls = _start(monkeypatch, {"raum": "klasse"}, codes={"klasse": "654321"})
    body = response.body.decode()
    assert response.status_code == 200
    assert body.count('class="qr-code"') == 1
    assert [call[0] for call in calls] == ["klasse"]
    assert "/spiele/quiz?code=1234&amp;raum=klasse&amp;owner=" in body
    assert "spiel=quiz&amp;code=654321&amp;raum=klasse" in body


@pytest.mark.parametrize("form", [
    {"raum": "klasse", "spiel": "bingo", "modus": "gruppen", "gruppen": "0"},
    {"raum": "klasse", "spiel": "bingo", "modus": "gruppen", "gruppen": "33"},
    {"raum": "klasse", "spiel": "bingo", "modus": "gruppen", "gruppen": "abc"},
    {"raum": "klasse", "spiel": "unbekannt", "modus": "gruppen", "gruppen": "2"},
    {"raum": "klasse", "spiel": "bingo", "modus": "unbekannt"},
    {"raum": "x" * 37, "spiel": "bingo", "modus": "gruppen", "gruppen": "2"},
])
def test_start_weist_ungueltige_konfiguration_ab(monkeypatch, form):
    response, calls = _start(monkeypatch, form)
    assert response.status_code == 400
    assert calls == []


def test_start_antwort_enthaelt_keinen_fremden_host(monkeypatch):
    response, calls = _start(monkeypatch, {"raum": "klasse", "spiel": "quiz", "gruppen": "1"},
                             host="angreifer.example")
    assert response.status_code == 500
    assert "angreifer.example" not in response.body.decode()
    assert calls == []


def test_start_ohne_lehrkraft_anmeldung_wird_abgelehnt(monkeypatch):
    response, calls = _start(monkeypatch, {"raum": "klasse", "spiel": "quiz"}, user="")
    assert response.status_code == 401
    assert calls == []


def test_owner_id_ist_stabil_und_trennt_lehrkraefte():
    settings = _settings()
    owner_a = spiele._owner_id(settings, "lehrkraft-a")
    owner_b = spiele._owner_id(settings, "lehrkraft-b")
    assert owner_a == spiele._owner_id(settings, "lehrkraft-a")
    assert owner_a != owner_b
    assert re.fullmatch(r"[0-9a-f]{16}", owner_a)
    assert "lehrkraft-a" not in owner_a


def test_andere_lehrkraft_bekommt_andere_owner_id(monkeypatch):
    _response_a, calls_a = _start(monkeypatch, {"raum": "klasse-a", "spiel": "quiz"},
                                  user="lehrkraft-a")
    _response_b, calls_b = _start(monkeypatch, {"raum": "klasse-b", "spiel": "quiz"},
                                  user="lehrkraft-b")
    assert calls_a[0][1] != calls_b[0][1]


def test_create_app_login_gruppen_post_qr_und_schuelerlink(classroom_client):
    client, calls, admin_token = classroom_client
    assert client.get("/classroom/spiele").status_code == 200
    assert client.get("/live-spiele.css").status_code == 200
    login = client.post("/classroom/login", follow_redirects=False,
                        data={"username": "admin", "password": ADMIN_PASSWORT})
    assert login.status_code == 303
    response = client.post("/classroom/spiele/start", follow_redirects=False,
                           headers={"Origin": "https://testserver"}, data={
                               "raum": "klasse", "spiel": "bingo",
                               "modus": "gruppen", "gruppen": "2",
                           })
    assert response.status_code == 200, response.text
    assert sorted(call[0] for call in calls) == ["klasse-g01", "klasse-g02"]
    assert all(call[2] is False for call in calls)
    assert response.text.count('class="qr-code"') == 2
    assert admin_token not in response.text
    cookies = response.headers.get_list("set-cookie")
    assert any("fern_admin=" in cookie and "HttpOnly" in cookie and "Secure" in cookie
               for cookie in cookies)
    pad_links = [url for url in _links(response.text) if urlsplit(url).path == "/spiele/pad"]
    assert len(pad_links) == 2
    for nr, url in enumerate(pad_links, start=1):
        teile = urlsplit(url)
        query = parse_qs(teile.query)
        assert teile.netloc == "testserver"
        assert query == {
            "spiel": ["bingo"], "code": [f"30000{nr}"], "raum": [f"klasse-g{nr:02d}"]
        }
        assert "owner" not in query and "admin" not in query
    # Der öffentliche Classroom-Einstieg übernimmt Code und Raum aus dem Schülerlink.
    beitritt = client.get("/classroom/spiele?" + urlsplit(pad_links[0]).query)
    assert beitritt.status_code == 200
    assert 'value="300001"' in beitritt.text
    assert 'value="klasse-g01"' in beitritt.text


def test_kopfuebung_als_klassenspiel(classroom_client, tmp_path, monkeypatch):
    """Nur veröffentlichte Kopfübungen, Lösungen nur an den Spieledienst und nie an den Browser."""
    import json
    client, _, _ = classroom_client
    ordner = tmp_path / "web/klasse-05"
    (ordner / "tests").mkdir(parents=True)
    test = {"schema": "classroom.test/1", "titel": "Kopfübung <1>", "kompetenzen": [{"id": "plus", "titel": "Plus", "aufgaben": [
        {"typ": "eingabe", "text": "Rechne", "erklaerung": "GEHEIM", "felder": [{"vor": "1 + 1 =", "loesung": 2}]}]}]}
    for name in ("ku", "sd"):
        (ordner / f"tests/{name}.json").write_text(json.dumps(test))
    (ordner / "manifest.json").write_text(json.dumps({"schema": 1, "klasse": "klasse-05", "stunden": [
        {"id": "eins", "titel": "S", "datum": "2026-12-01", "uebungen": [
            {"set": "ku", "titel": "Kopfübung <1>", "art": "Kopfübung", "url": "/klasse-05/tests/ku.json"},
            {"set": "sd", "titel": "Selbsttest", "url": "/klasse-05/tests/sd.json"}]}]}))
    from dataclasses import replace
    client.app.state.settings = replace(client.app.state.settings, webroot=tmp_path / "web")
    gesendet = []

    def reservieren(current, raum, owner, legacy, kopfuebung=None):
        gesendet.append(kopfuebung)
        return {"ok": True, "raum": raum, "code": "300001", "legacy": legacy}
    monkeypatch.setattr(spiele, "_raum_reservieren", reservieren)
    client.post("/classroom/login", data={"username": "admin", "password": ADMIN_PASSWORT})
    seite = client.get("/classroom/spiele").text
    assert "value='klasse-05/ku'>Kopfübung &lt;1&gt;" in seite and "klasse-05/sd" not in seite
    form = {"spiel": "gipfel", "modus": "gemeinsam", "raum": "klasse"}
    for falsch in ("", "klasse-05/sd", "../x", "klasse-05/ku/x"):
        assert client.post("/classroom/spiele/start", data={**form, "kopfuebung": falsch}).status_code == 400
    assert gesendet == []
    antwort = client.post("/classroom/spiele/start", data={**form, "kopfuebung": "klasse-05/ku"})
    assert antwort.status_code == 200 and "/spiele/gipfel?" in antwort.text and "GEHEIM" not in antwort.text
    paket, = gesendet
    assert paket["titel"] == "Kopfübung <1>" and paket["aufgaben"][0]["wertung"]["felder"][0]["loesung"] == ["2"]
    client.post("/classroom/spiele/start", data={**form, "spiel": "bingo"})
    assert gesendet[-1] is None


def test_admin_session_reicht_nie_das_hauptgeheimnis_weiter():
    """Gegen einen echten HTTP-Dienst: zufällige Sitzung ja, Hauptgeheimnis eines alten Dienstes nein."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    empfangen = []

    class Dienst(BaseHTTPRequestHandler):
        cookie = "zufall"

        def do_POST(self):
            empfangen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Set-Cookie", "fern_admin=" + self.cookie)
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Dienst)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        settings = SimpleNamespace(spiele_fern_url=f"http://127.0.0.1:{server.server_port}", spiele_fern_code="1234",
                                   spiele_fern_admin=ADMIN_TOKEN)
        assert spiele._admin_session(settings, "lk-a")["fern_admin"].value == "zufall"
        assert empfangen == [{"owner": "lk-a"}]
        Dienst.cookie = ADMIN_TOKEN
        with pytest.raises(spiele.SpieleFehler):
            spiele._admin_session(settings, "lk-a")
    finally:
        server.shutdown()
