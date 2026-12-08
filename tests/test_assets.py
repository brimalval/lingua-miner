"""Invariante de release: el cache-bust de los assets debe subir con la versión.

Si `static/index.html` referencia `app.js?v=X` con una X vieja, los navegadores
(y el WKWebView del escritorio) sirven el JS/CSS cacheado y los usuarios que ya
usaron una versión previa nunca reciben los arreglos. Este test ata el `?v=` a
la versión de `pyproject.toml` para que no vuelva a quedar rezagado.
"""
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _project_version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]["version"]


def test_index_cache_bust_matches_version():
    # utf-8 explícito: en Windows read_text() usa cp1252 y el HTML trae à/emojis
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    versions = set(re.findall(r"\?v=([0-9]+\.[0-9]+\.[0-9]+)", html))
    assert versions, "index.html debería usar cache-bust ?v=… en sus assets"
    assert versions == {_project_version()}, (
        f"cache-bust {versions} no coincide con la versión "
        f"{_project_version()} de pyproject.toml"
    )


def test_sw_cache_name_matches_version():
    # el nombre de la caché del service worker invalida el shell PWA viejo;
    # si no sube con la versión, los usuarios PWA arrancan con UI vieja
    sw = (ROOT / "static" / "sw.js").read_text(encoding="utf-8")
    m = re.search(r'const CACHE = "linguaminer-([0-9.]+)"', sw)
    assert m, "sw.js debería definir const CACHE = \"linguaminer-<versión>\""
    assert m.group(1) == _project_version(), (
        f"CACHE del sw.js ({m.group(1)}) no coincide con la versión "
        f"{_project_version()} de pyproject.toml"
    )


def test_share_target_uses_the_open_flow():
    # compartir desde Android a la PWA llega como /?open=… (o con el enlace
    # dentro de `text`): el mismo diálogo que el menú de la extensión
    m = json.loads((ROOT / "static" / "manifest.webmanifest").read_text(encoding="utf-8"))
    st = m["share_target"]
    assert st["action"] == "/" and st["method"] == "GET"
    assert st["params"]["url"] == "open"


def test_open_param_waits_for_the_users_click():
    """Cualquier web puede enlazar a localhost:8977/?open=…: el enlace solo se
    pide al servidor tras pulsar «Ver online» en el diálogo, y ?open= se borra
    de la barra pase lo que pase."""
    js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert '<dialog id="open-dlg">' in html
    body = js[js.index("function offerOpenLink()"):]
    body = body[:body.index("\n}\n")]
    assert "isWebLink(link)" in body
    assert body.index('returnValue !== "ok"') < body.index("watchOnline(link)")
    assert body.count("forgetOpenParam()") == 2       # rechazado y al cerrar
    assert "history.replaceState" in js
