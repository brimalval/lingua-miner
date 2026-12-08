"""La extensión «LinguaMiner for Netflix» (carpeta extension/): lo que Chrome
lee del manifest y lo que la extensión nunca debe hacer.

Se carga a mano en chrome://extensions (modo desarrollador), así que nada de
esto pasa por la revisión de la Chrome Web Store: estas pruebas son la revisión.
"""
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"
NETFLIX = ["https://www.netflix.com/*"]


def _manifest() -> dict:
    return json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))


def _version() -> str:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def test_manifest_version_matches_app():
    m = _manifest()
    assert m["manifest_version"] == 3
    assert m["version"] == _version()


def test_permissions_are_minimal():
    m = _manifest()
    # contextMenus: el «Abrir en LinguaMiner» del clic derecho. No da acceso
    # a ninguna web; abrir una pestaña no pide permisos.
    assert m["permissions"] == ["storage", "contextMenus"]
    assert "host_permissions" not in m and "optional_permissions" not in m


def test_scripts_only_on_netflix():
    scripts = {tuple(cs["js"]): cs for cs in _manifest()["content_scripts"]}
    assert set(scripts) == {("content.js",), ("page.js",)}
    for cs in scripts.values():
        assert cs["matches"] == NETFLIX
        assert cs["run_at"] == "document_start"      # las teclas, antes que Netflix
    assert scripts[("page.js",)]["world"] == "MAIN"
    assert scripts[("content.js",)].get("world", "ISOLATED") == "ISOLATED"


def test_only_the_overlay_page_is_web_accessible():
    (war,) = _manifest()["web_accessible_resources"]
    assert war == {"resources": ["overlay.html"], "matches": NETFLIX}


def test_every_file_the_manifest_names_exists():
    m = _manifest()
    names = {m["background"]["service_worker"], m["options_page"],
             *m["icons"].values(), *m["action"]["default_icon"].values(),
             *(js for cs in m["content_scripts"] for js in cs["js"]),
             *m["web_accessible_resources"][0]["resources"]}
    missing = sorted(n for n in names if not (EXT / n).is_file())
    assert not missing, f"faltan: {missing}"


def test_never_records_or_grabs_netflix_media():
    """Nada de capturar el vídeo o el audio de Netflix: eso lo hace asbplayer,
    de la pestaña, como siempre. Y nunca `video.currentTime =`: Netflix se
    cuelga (M7375); se salta con su propio reproductor (page.js)."""
    code = "\n".join(p.read_text(encoding="utf-8") for p in EXT.glob("*.js"))
    for banned in ("captureStream", "MediaRecorder", "getDisplayMedia", "tabCapture",
                   "drawImage", "chrome.downloads"):
        assert banned not in code, banned
    assert not re.search(r"currentTime\s*=(?!=)", code)


def _background() -> str:
    return (EXT / "background.js").read_text(encoding="utf-8")


def test_context_menu_items_are_registered():
    """Clic derecho: «abrir enlace» en cualquier enlace http(s) y «abrir este
    vídeo» solo en las páginas de vídeo de YouTube."""
    js = _background()
    assert "chrome.runtime.onInstalled.addListener" in js   # se crean una vez
    assert 'id: "lm-open-link"' in js and 'contexts: ["link"]' in js
    assert 'targetUrlPatterns: ["http://*/*", "https://*/*"]' in js
    assert 'id: "lm-open-video"' in js and 'contexts: ["page", "video"]' in js
    assert "documentUrlPatterns: YOUTUBE_VIDEOS" in js
    pats = re.search(r"const YOUTUBE_VIDEOS = \[(.*?)\];", js, re.S).group(1)
    for p in re.findall(r'"([^"]+)"', pats):
        assert re.match(r"https://(www|m)\.youtube\.com/", p), p


def test_context_menu_opens_the_app_with_open_param():
    """El enlace va escapado en ?open= del puerto guardado en Opciones; quien
    decide si se abre es la app, con su diálogo."""
    js = _background()
    assert "chrome.contextMenus.onClicked.addListener" in js
    assert "chrome.storage.local.get({ port: 8977 })" in js
    assert "/?open=${encodeURIComponent(url)}" in js
    assert "chrome.tabs.create(" in js
    # nada de leer ni tocar la página: solo info.linkUrl / info.pageUrl
    assert "chrome.scripting" not in js and "executeScript" not in js
