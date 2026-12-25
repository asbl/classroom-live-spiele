"""Live-Spiele im Classroom: öffentlicher Schülerbeitritt und Lehrer-Broker.

Der Broker nutzt die vorhandene Classroom-Session. Das Admin-Token des separaten
Spiele-Dienstes bleibt serverseitig. Der Browser erhält eine zufällige, befristete Sitzung,
die der Dienst an die Räume dieser Lehrkraft bindet.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import http.client
import json
import re
import ssl
from http.cookies import CookieError, SimpleCookie
from urllib.parse import urlencode, urlsplit

from fastapi import Request
from fastapi.responses import HTMLResponse

from classroom_core import plugins
from classroom_core.catalog import classroom_reader
from classroom_core.catalog.schema_v1 import test_pfad
from classroom_core.kompetenztest import TestFehler, lade_test, neuer_seed, spielaufgaben, test_bytes
from classroom_core.totp import qr_svg

from .config import aus_umgebung

STIL = '<link rel="stylesheet" href="/live-spiele.css">'
RAUM_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_]|-){0,39}")
SPIELE = {
    "gipfel": "Gemeinsam zum Gipfel (Kopfübung)",
    "quiz": "Abenteuer: Das verschwundene Licht",
    "bingo": "Zahlen-Bingo",
    "wer-bin-ich": "Wer bin ich?",
    "sortierspiel": "Zahlen-Sortierspiel",
    "memory": "MatheMemory",
    "scoreboard": "Turnier-Anzeige",
}
HOSTING_SPIELE = {key: label for key, label in SPIELE.items() if key != "scoreboard"}
MAX_GRUPPEN = 32  # Fachliche Klassengrenze, bewusst synchron mit Scoreboard und Unterrichtsdoku.


# Der Spieledienst und sein nginx nehmen höchstens 64 KiB je Anfrage an.
MAX_KOPFUEBUNG = 60 * 1024


class SpieleFehler(Exception):
    pass


def _kopfuebungen(settings) -> dict[str, tuple[str, str]]:
    """{Klasse/Name: (Klasse, Titel)} der veröffentlichten Kopfübungen, neueste Stunde zuerst."""
    reader, out = classroom_reader(settings), {}
    for klasse in reader.scopes():
        stunden = (reader.manifest_v1(klasse) or {}).get("stunden") or []
        for stunde in sorted(stunden, key=lambda s: s.get("datum") or "", reverse=True):
            for uebung in stunde.get("uebungen") or []:
                test = test_pfad(urlsplit(uebung.get("url") or "").path, klasse)
                if test and uebung.get("art") == "Kopfübung":
                    titel = uebung.get("titel_alt") or uebung.get("titel") or test[1]
                    out.setdefault(f"{test[0]}/{test[1]}", (klasse, titel))
    return out


def _kopfuebung(settings, auswahl: str) -> dict:
    """Gezogene Aufgaben samt Lösungen, nur für den Spieledienst."""
    if auswahl not in _kopfuebungen(settings):
        raise SpieleFehler("Bitte eine Kopfübung auswählen.")
    data = test_bytes(settings, *auswahl.split("/"))
    try:
        test = lade_test(data) if data is not None else None
    except TestFehler:
        test = None
    aufgaben = spielaufgaben(test, neuer_seed())[:40] if test else []
    if not aufgaben:
        raise SpieleFehler("Diese Kopfübung lässt sich nicht als Klassenspiel öffnen.")
    paket = {"titel": test.titel, "aufgaben": aufgaben}
    if len(json.dumps(paket)) > MAX_KOPFUEBUNG:
        raise SpieleFehler("Diese Kopfübung ist für das Klassenspiel zu umfangreich.")
    return paket


def _kopfuebungswahl(settings) -> str:
    klassen: dict[str, list[str]] = {}
    for wert, (klasse, titel) in _kopfuebungen(settings).items():
        klassen.setdefault(klasse, []).append(f"<option value='{html.escape(wert)}'>{html.escape(titel)}</option>")
    if not klassen:
        return "<p class='hinweis'>Für „Gemeinsam zum Gipfel“ ist noch keine Kopfübung veröffentlicht.</p>"
    gruppen = "".join(f"<optgroup label='Klasse {html.escape(k.removeprefix('klasse-').lstrip('0'))}'>{''.join(o)}</optgroup>"
                      for k, o in sorted(klassen.items()))
    return ("<label>Kopfübung (nur für „Gemeinsam zum Gipfel“)<select name='kopfuebung'>"
            f"<option value=''>Bitte wählen</option>{gruppen}</select></label>")


def _einstellungen(app):
    """Plugin-Konfiguration mit den öffentlichen Basis-URLs des Hosts."""
    if not hasattr(app.state, "live_spiele_settings"):
        settings = getattr(app.state, "settings", None)
        app.state.live_spiele_settings = aus_umgebung(getattr(settings, "base_urls", ()))
    return app.state.live_spiele_settings


def _konfiguriert(settings) -> bool:
    return bool(settings.spiele_fern_url and settings.spiele_fern_code and settings.spiele_fern_admin)


def _optionen(spiele: dict[str, str] = SPIELE, ausgewaehlt: str = "") -> str:
    return "".join(
        f"<option value='{html.escape(key)}'{' selected' if key == ausgewaehlt else ''}>"
        f"{html.escape(label)}</option>"
        for key, label in spiele.items()
    )


def _gruppen_raum(raum: str, nummer: int) -> str:
    return f"{raum}-g{nummer:02d}"


def _fehler(request: Request, app, host, text: str, status: int = 400) -> HTMLResponse:
    body = f"{STIL}<h1>Live-Spiele</h1><p class='fehler'>{html.escape(text)}</p>" \
           "<p><a href='/classroom/spiele'>Zurück zu Live-Spiele</a></p>"
    antwort = host.seite(request, "Live-Spiele", body, status)
    antwort.headers["Cache-Control"] = "no-store"
    return antwort


def _spiele_plugin(app):
    eintrag = plugins.eintrag(app.state.db, "lernspiele")
    return eintrag if eintrag and "launch" in eintrag["capabilities"] else None


def spiele_page(request: Request, app, host) -> HTMLResponse:
    plugin = _spiele_plugin(app)
    pad = html.escape(plugin["join_url"], quote=True) if plugin else "/spiele/pad"
    settings = _einstellungen(app)
    code = str(request.query_params.get("code") or "").strip()
    if not re.fullmatch(r"[0-9]{4,6}", code):
        code = ""
    raum = str(request.query_params.get("raum") or "klasse").strip()
    if not RAUM_RE.fullmatch(raum):
        raum = "klasse"
    vorbelegt = ("<p class=\"hinweis\">Code und Raum sind aus dem QR-Link vorausgefüllt. "
                 "Wähle nur noch Spiel und Pseudonym.</p>") if code else ""
    schueler = f"""{STIL}
<h1>Live-Spiele am Beamer</h1>
<p>Gemeinsam rechnen mit Beamer, Handys und optional einem Bluetooth-Controller — ohne App-Installation.</p>
<h2>Schüler: einem Spiel beitreten</h2>
<p>Den vier- oder sechsstelligen Code und den Raumnamen nennt die Lehrkraft. Wähle dasselbe Spiel wie am Beamer.</p>
<form method="get" action="{pad}">
  <label>Spiel<select name="spiel" required>{_optionen(ausgewaehlt="quiz")}</select></label>
  <label>Beitrittscode<input name="code" value="{html.escape(code)}" inputmode="numeric"
    pattern="[0-9]{{4,6}}" maxlength="6" autocomplete="off" required></label>
  <label>Raum<input name="raum" value="{html.escape(raum)}" pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){{0,39}}"
    maxlength="40" autocomplete="off" required></label>
  <p><button type="submit">Zum Spiel</button></p>
</form>
{vorbelegt}
<p class="hinweis">Im nächsten Schritt wählst du ein Pseudonym. Bitte keinen echten Namen verwenden.</p>
"""
    if not host.benutzer(request):
        lehrkraft = """
<h2>Lehrkraft: einen Raum vorbereiten</h2>
<p><a class="knopf" href="/classroom/login">Zuerst Lehrkraft-Login</a></p>
<p>Danach oben wieder <strong>Live-Spiele</strong> wählen. Hier kannst du dann den Raum vorbereiten
und die Konsole sowie alle Spiele öffnen.</p>
"""
    elif not plugin and not _konfiguriert(settings):
        lehrkraft = """
<h2>Lehrkraft</h2>
<p class="fehler">Die Live-Spiele sind auf diesem Server noch nicht verbunden.
Die Administration muss OM_SPIELE_FERN_URL, OM_SPIELE_FERN_CODE und OM_SPIELE_FERN_ADMIN setzen.</p>
"""
    else:
        lehrkraft = f"""
<h2>Lehrkraft: Spiel und Raummodus vorbereiten</h2>
<form method="post" action="/classroom/spiele/start">
  <label>Spiel<select name="spiel" required>{_optionen(HOSTING_SPIELE, "quiz")}</select></label>
  {_kopfuebungswahl(app.state.settings)}
  <label>Modus<select name="modus" required>
    <option value="gemeinsam">Gemeinsamer Klassenraum (ein Beamer)</option>
    <option value="gruppen">Getrennte Gruppenräume</option>
  </select></label>
  <label><input type="checkbox" name="kandidat" value="1"> Beamer als Kandidat mitspielen (optional, nur Quiz)</label>
  <label>Anzahl Gruppen (nur bei „Getrennte Gruppenräume“)
    <input name="gruppen" type="number" value="4" min="1" max="{MAX_GRUPPEN}" inputmode="numeric" required></label>
  <label>Raumname<input name="raum" value="klasse" pattern="[A-Za-z0-9](?:[A-Za-z0-9_]|-){{0,35}}"
    maxlength="36" autocomplete="off" required></label>
  <p><button type="submit">Raum oder Gruppen mit Codes und QR-Codes erzeugen</button></p>
</form>
<p class="hinweis">Im gemeinsamen Modus arbeiten alle mit demselben Raum und Beamer; der bisherige
vierstellige Code bleibt hier gültig. Im Gruppenmodus erhält jede Gruppe einen eigenen Raum und
einen eigenen sechsstelligen Code. Der Raumname wird dann um „-g01“, „-g02“ usw. ergänzt.</p>
<ol>
  <li>Spiel und Modus wählen und die Räume reservieren.</li>
  <li>QR-Code oder direkten Link teilen; die Schüler nennen nur noch ein Pseudonym.</li>
  <li>Das ausgewählte Spiel am Beamer öffnen. Tastatur und Bluetooth-Controller funktionieren
      zusätzlich zu den Handys.</li>
</ol>
"""
    antwort = host.seite(request, "Live-Spiele", schueler + lehrkraft)
    antwort.headers["Cache-Control"] = "no-store"
    return antwort


def _admin_session(settings, owner: str) -> SimpleCookie:
    """Internen Session-Austausch ohne Redirects und ohne Token in Fehlermeldungen."""
    ziel = urlsplit(settings.spiele_fern_url)
    verbindung = None
    try:
        if ziel.scheme == "https":
            verbindung = http.client.HTTPSConnection(ziel.hostname, ziel.port or 443, timeout=5,
                                                     context=ssl.create_default_context())
        else:
            verbindung = http.client.HTTPConnection(ziel.hostname, ziel.port or 80, timeout=5)
        pfad = ziel.path.rstrip("/") + "/api/admin/session"
        headers = {
            "Content-Type": "application/json",
            "X-Code": settings.spiele_fern_code,
            "X-Admin": settings.spiele_fern_admin,
        }
        if ziel.scheme == "http":
            headers["X-Real-IP"] = "127.0.0.1"
        verbindung.request("POST", pfad, body=json.dumps({"owner": owner}), headers=headers)
        antwort = verbindung.getresponse()
        roh = antwort.read(4096)
        if antwort.status != 200:
            raise SpieleFehler
        daten = json.loads(roh.decode("utf-8"))
        if not isinstance(daten, dict) or daten.get("ok") is not True:
            raise SpieleFehler
        cookie = SimpleCookie()
        cookie.load(antwort.getheader("Set-Cookie") or "")
        # Ein älterer Spieledienst schickt hier sein Hauptgeheimnis. Das darf nie in den Browser.
        if "fern_admin" not in cookie or not cookie["fern_admin"].value or hmac.compare_digest(
                cookie["fern_admin"].value.encode(), settings.spiele_fern_admin.encode()):
            raise SpieleFehler
        return cookie
    except SpieleFehler:
        raise
    except (OSError, ValueError, CookieError, http.client.HTTPException, json.JSONDecodeError):
        raise SpieleFehler from None
    finally:
        if verbindung is not None:
            verbindung.close()


def _owner_id(settings, username: str) -> str:
    """Pseudonyme, stabile Owner-ID ohne Klarnamen im Spieleserver oder in Links."""
    return hashlib.sha256((settings.spiele_fern_admin + "\0" + username).encode("utf-8")).hexdigest()[:16]


def _raum_reservieren(settings, raum: str, owner: str, legacy: bool,
                     kopfuebung: dict | None = None) -> dict:
    ziel = urlsplit(settings.spiele_fern_url)
    verbindung = None
    try:
        if ziel.scheme == "https":
            verbindung = http.client.HTTPSConnection(ziel.hostname, ziel.port or 443, timeout=5,
                                                     context=ssl.create_default_context())
        else:
            verbindung = http.client.HTTPConnection(ziel.hostname, ziel.port or 80, timeout=5)
        pfad = ziel.path.rstrip("/") + "/api/raum/reservieren"
        headers = {
            "Content-Type": "application/json",
            "X-Code": settings.spiele_fern_code,
            "X-Admin": settings.spiele_fern_admin,
        }
        if ziel.scheme == "http":
            headers["X-Real-IP"] = "127.0.0.1"
        body = json.dumps({"raum": raum, "owner": owner, "legacy": legacy,
                           **({"kopfuebung": kopfuebung} if kopfuebung else {})})
        verbindung.request("POST", pfad, body=body, headers=headers)
        antwort = verbindung.getresponse()
        roh = antwort.read(4096)
        daten = json.loads(roh.decode("utf-8"))
        if (antwort.status != 200 or not isinstance(daten, dict) or daten.get("ok") is not True
                or daten.get("raum") != raum or not re.fullmatch(r"[0-9]{6}", str(daten.get("code") or ""))):
            raise SpieleFehler
        return daten
    except SpieleFehler:
        raise
    except (OSError, ValueError, http.client.HTTPException, json.JSONDecodeError):
        raise SpieleFehler from None
    finally:
        if verbindung is not None:
            verbindung.close()


def _spiel_url(settings, raum: str, spiel: str | None = None, owner: str = "",
               kandidat: bool = False) -> str:
    pfad = "/spiele/" if spiel is None else (
        f"/spiele/{spiel}" if spiel in ("quiz", "gipfel") else f"/spiele/g/{spiel}")
    query = {"code": settings.spiele_fern_code, "raum": raum}
    if owner:
        query["owner"] = owner
    if kandidat and spiel == "quiz":
        query["kandidat"] = "1"
    return pfad + "?" + urlencode(query)


def _public_base(request: Request, settings) -> str:
    """Öffentliche Basis-URL nur aus konfigurierten Domains ableiten."""
    host = request.url.hostname
    for basis in settings.base_urls:
        if urlsplit(basis).hostname == host:
            return basis.rstrip("/")
    raise SpieleFehler


def _beitritt_url(request: Request, settings, raum: str) -> str:
    return _public_base(request, settings) + "/classroom/spiele?" + urlencode({
        "code": settings.spiele_fern_code, "raum": raum})


def _pad_url(request: Request, settings, raum: str, spiel: str, code: str = "") -> str:
    """Direkter Schüler-Link; enthält weder Admin-Token noch Owner-ID oder Session-Cookies."""
    return _public_base(request, settings) + "/spiele/pad?" + urlencode({
        "spiel": spiel, "code": code or settings.spiele_fern_code, "raum": raum})


async def spiele_start(request: Request, app, host) -> HTMLResponse:
    denied = host.lehrkraft(request)
    if denied:
        return denied
    settings = _einstellungen(app)
    plugin = _spiele_plugin(app)
    if not plugin and not _konfiguriert(settings):
        return _fehler(request, app, host, "Die Live-Spiele sind nicht konfiguriert.", 503)
    form = await request.form()
    raum = str(form.get("raum") or "klasse").strip()
    spiel = str(form.get("spiel") or "quiz").strip()
    modus = str(form.get("modus") or "gemeinsam").strip()
    kandidat = form.get("kandidat") == "1"
    if not RAUM_RE.fullmatch(raum) or len(raum) > 36:
        return _fehler(request, app, host, "Raumname: 1–36 Zeichen, nur Buchstaben, Ziffern, _ und -.")
    if spiel not in HOSTING_SPIELE:
        return _fehler(request, app, host, "Bitte ein verfügbares Spiel auswählen.")
    if modus not in ("gemeinsam", "gruppen"):
        return _fehler(request, app, host, "Bitte einen gültigen Raummodus auswählen.")
    gruppen = 1
    if modus == "gruppen":
        try:
            gruppen = int(str(form.get("gruppen") or "1"))
        except ValueError:
            gruppen = 0
        if not 1 <= gruppen <= MAX_GRUPPEN:
            return _fehler(request, app, host, f"Gruppenzahl: ganze Zahl von 1 bis {MAX_GRUPPEN}.")
    raeume = ([_gruppen_raum(raum, nr) for nr in range(1, gruppen + 1)]
              if modus == "gruppen" else [raum])
    if any(not RAUM_RE.fullmatch(group) for group in raeume):
        return _fehler(request, app, host, "Der Raumname ist für die Gruppenkürzel zu lang.")
    benutzer = host.benutzer(request)
    if not benutzer:
        return _fehler(request, app, host, "Bitte zuerst als Lehrkraft anmelden.", 401)
    kopfuebung = None
    if spiel == "gipfel":
        try:
            kopfuebung = await asyncio.to_thread(_kopfuebung, app.state.settings, str(form.get("kopfuebung") or ""))
        except SpieleFehler as fehler:
            return _fehler(request, app, host, str(fehler))
    if plugin:
        return await host.launch(request, plugin["id"], optionen={
            "raum": raum, "spiel": spiel, "modus": modus,
            "gruppen": gruppen, "kandidat": kandidat,
            **({"kopfuebung": kopfuebung} if kopfuebung else {}),
        })
    owner = _owner_id(settings, benutzer)
    legacy = modus == "gemeinsam"
    try:
        _public_base(request, settings)
    except SpieleFehler:
        return _fehler(request, app, host, "Die öffentliche Classroom-Adresse ist nicht konfiguriert.", 500)
    try:
        cookie = await asyncio.to_thread(_admin_session, settings, owner)
        reservierungen = await asyncio.gather(*(
            asyncio.to_thread(_raum_reservieren, settings, group, owner, legacy, *([kopfuebung] if kopfuebung else []))
            for group in raeume
        ))
    except SpieleFehler:
        return _fehler(request, app, host,
                       "Die Räume konnten nicht reserviert werden. Bitte Basisnamen und Konfiguration prüfen.", 502)

    gruppen_html = []
    for nr, (group, reservierung) in enumerate(zip(raeume, reservierungen), start=1):
        code = str(reservierung["code"])
        pad_url = _pad_url(request, settings, group, spiel, code)
        beamer_url = html.escape(_spiel_url(settings, group, spiel, owner, kandidat))
        pad_html = html.escape(pad_url)
        qr = qr_svg(pad_url)
        offen = " open" if modus == "gemeinsam" or gruppen <= 4 else ""
        label = "Klassenraum" if modus == "gemeinsam" else f"Gruppe {nr}"
        gruppen_html.append(f"""
<details class="gruppe"{offen}>
  <summary>{label} · Raum <strong>{html.escape(group)}</strong></summary>
  <div class="beitritt">
    <div>
      <p>Beitrittscode: <span class="code-anzeige"><code>{html.escape(code)}</code></span></p>
      <p><a href="{pad_html}">Direkten Beitrittslink öffnen</a></p>
      <p><a class="knopf" href="{beamer_url}">{html.escape(HOSTING_SPIELE[spiel])} am Beamer öffnen</a></p>
      <p class="hinweis">Code und Raum sind im Link enthalten. Die Schüler geben nur noch ein Pseudonym ein.</p>
    </div>
    <div class="qr-code" role="img" aria-label="QR-Code zum Beitritt für {label}">{qr}</div>
  </div>
</details>""")
    if modus == "gemeinsam":
        titel = f"{HOSTING_SPIELE[spiel]}: Klassenraum „{raum}“ bereit"
        code_info = f"""<p>Der Beitrittscode lautet:</p>
    <p class="code-anzeige"><code>{html.escape(str(reservierungen[0]['code']))}</code></p>
    <p class="hinweis">Der bisherige vierstellige Code <code>{html.escape(settings.spiele_fern_code)}</code>
    bleibt für diesen gemeinsamen Raum ebenfalls gültig.</p>"""
        zusatz = (f"<p><a class='knopf' href=\"{html.escape(_spiel_url(settings, raum, 'scoreboard', owner))}\">"
                  "Turnier-Anzeige öffnen</a></p>")
        anleitung = """<li>Den gemeinsamen QR-Code oder Link an die Klasse geben.</li>
  <li>Das Spiel und optional die Turnier-Anzeige am Beamer öffnen.</li>"""
    else:
        titel = f"{HOSTING_SPIELE[spiel]}: {gruppen} Gruppen bereit"
        code_info = "<p>Jede Gruppe hat einen eigenen sechsstelligen Beitrittscode.</p>"
        zusatz = ""
        anleitung = """<li>Bei bis zu vier Gruppen sind alle QR-Codes aufgeklappt; bei mehr Gruppen die gewünschte Gruppe öffnen.</li>
  <li>Pro Gruppe das Spiel am Beamer öffnen und den Gruppen-QR-Code zeigen.</li>"""
    body = f"""{STIL}
<h1>{html.escape(titel)}</h1>
<div class="beitritt">
  <div>
    {code_info}
    <p class="hinweis">Basisraum: <strong>{html.escape(raum)}</strong></p>
  </div>
</div>
<p class="hinweis">QR-Code scannen oder direkten Link teilen. Diese Seite ist nur für
angemeldete Lehrkräfte und wird nicht zwischengespeichert.</p>
<h2>{"Klassenraum" if modus == "gemeinsam" else "Gruppenräume"}</h2>
{''.join(gruppen_html)}
{zusatz}
<h2>Kurzanleitung</h2>
<ol>
  {anleitung}
  <li>Für ein anderes Spiel oder andere Schüler zurückgehen und den Raum erneut reservieren.
      Bei derselben Owner-ID bleiben die Codes erhalten.</li>
</ol>
<p><a href="/classroom/spiele">Anderes Spiel oder neue Gruppen hosten</a></p>
"""
    response = host.seite(request, "Live-Raum bereit", body)
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie("fern_admin", cookie["fern_admin"].value, max_age=28800, path="/spiele",
                        secure=True, httponly=True, samesite="lax")
    return response
