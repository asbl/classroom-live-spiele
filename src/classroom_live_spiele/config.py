"""Eigene Konfiguration des Live-Spiele-Plugins."""

from dataclasses import dataclass
import os
from pathlib import Path
import re
from urllib.parse import urlsplit


def _env(name: str) -> str:
    """Wie im Host gewinnt `NAME_FILE`, wenn gesetzt (Docker Secret als Datei)."""
    if datei := os.environ.get(name + "_FILE"):
        return Path(datei).read_text(encoding="utf-8").strip()
    return os.environ.get(name, "")


@dataclass(frozen=True)
class Konfiguration:
    spiele_fern_url: str = ""
    spiele_fern_code: str = ""
    spiele_fern_admin: str = ""
    base_urls: tuple[str, ...] = ()

    @property
    def konfiguriert(self) -> bool:
        return bool(self.spiele_fern_url and self.spiele_fern_code and self.spiele_fern_admin)


def aus_umgebung(base_urls: tuple[str, ...] = ()) -> Konfiguration:
    """Liest und prüft OM_SPIELE_FERN_URL, _CODE und _ADMIN einschließlich *_FILE."""
    url = _env("OM_SPIELE_FERN_URL").rstrip("/")
    code = _env("OM_SPIELE_FERN_CODE")
    admin = _env("OM_SPIELE_FERN_ADMIN")
    if any((url, code, admin)) and not all((url, code, admin)):
        raise RuntimeError("OM_SPIELE_FERN_URL, OM_SPIELE_FERN_CODE und OM_SPIELE_FERN_ADMIN gemeinsam setzen")
    if code and not re.fullmatch(r"[0-9]{4}", code):
        raise RuntimeError("OM_SPIELE_FERN_CODE muss vierstellig sein")
    if admin and len(admin) < 32:
        raise RuntimeError("OM_SPIELE_FERN_ADMIN muss mindestens 32 Zeichen lang sein")
    if url:
        ziel = urlsplit(url)
        if (ziel.scheme not in ("http", "https") or not ziel.hostname or ziel.query or ziel.fragment
                or ziel.username or ziel.password):
            raise RuntimeError("OM_SPIELE_FERN_URL ist ungültig")
        if ziel.scheme == "http" and ziel.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise RuntimeError("HTTP für OM_SPIELE_FERN_URL ist nur auf Loopback erlaubt")
    return Konfiguration(url, code, admin, tuple(base_urls))
