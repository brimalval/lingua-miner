"""Proxy HLS para reproducir en el navegador manifiestos sin CORS.

El HLS de YouTube (144p-1080p) no manda Access-Control-Allow-Origin ni en los
manifiestos ni en los segmentos, así que hls.js no puede cargarlo desde la app.
Sí puede cargarlo a través de nuestro propio servidor: las listas se reescriben
para que cada URI vuelva a pasar por aquí y los segmentos se retransmiten a
trozos, sin guardarlos enteros en memoria.

Solo se sirven hosts de la lista blanca (_ALLOWED), comprobada también tras cada
redirección: sin eso el proxy dejaría a cualquiera de la red pedir URLs
arbitrarias desde el equipo anfitrión (SSRF)."""
import re
from urllib.parse import quote, urljoin, urlparse

PATH = "/api/hls"
# Hosts permitidos: exactos o «*.dominio». Para otro sitio sin CORS basta con
# añadir aquí su CDN.
_ALLOWED = ("manifest.googlevideo.com", "*.googlevideo.com")
_MAX_REDIRECTS = 5
_MAX_PLAYLIST = 4 * 1024 * 1024          # una lista HLS ocupa KB, no MB
_CHUNK = 64 * 1024
_TIMEOUT = (10, 30)                      # (conectar, leer) en segundos
# cabeceras de la respuesta que interesan al reproductor
_PASS = ("content-type", "content-length", "content-range", "accept-ranges",
         "last-modified", "etag")
_URI_ATTR = re.compile(r'URI="([^"]*)"')


class Refused(Exception):
    """URL fuera de la lista blanca (o no https)."""


def allowed(url: str) -> bool:
    try:
        p = urlparse(url)
    except ValueError:
        return False
    host = (p.hostname or "").lower()
    if p.scheme != "https" or not host:
        return False
    for pat in _ALLOWED:
        if pat.startswith("*."):
            if host.endswith(pat[1:]):
                return True
        elif host == pat:
            return True
    return False


def proxy_url(url: str) -> str:
    """Ruta local que sirve `url` a través del proxy."""
    return f"{PATH}?u={quote(url, safe='')}"


def rewrite_playlist(body: str, base: str) -> str:
    """Reescribe toda URI de una lista HLS (máster o de medios) al proxy.

    Las relativas se resuelven contra `base`, la URL final de la lista (tras
    las redirecciones). Cubre las líneas de variante/segmento y los atributos
    URI="…" (EXT-X-MEDIA, EXT-X-MAP, EXT-X-KEY, EXT-X-I-FRAME-STREAM-INF…)."""
    out = []
    for line in body.splitlines():
        s = line.strip()
        if not s:
            out.append(line)
        elif s.startswith("#"):
            out.append(_URI_ATTR.sub(
                lambda m: f'URI="{proxy_url(urljoin(base, m.group(1)))}"', line))
        else:
            out.append(proxy_url(urljoin(base, s)))
    return "\n".join(out) + "\n"


def _is_playlist(ctype: str, head: bytes) -> bool:
    ctype = ctype.lower()
    return ("mpegurl" in ctype or "m3u" in ctype
            or head.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"#EXTM3U"))


def open_upstream(url: str, range_header: str | None = None):
    """GET en streaming siguiendo las redirecciones a mano, comprobando la lista
    blanca en cada salto. Devuelve la respuesta abierta de requests (hay que
    cerrarla) o lanza Refused."""
    import requests

    from .stream import _BROWSER_UA
    headers = {"User-Agent": _BROWSER_UA}
    if range_header:
        headers["Range"] = range_header
    for _ in range(_MAX_REDIRECTS + 1):
        if not allowed(url):
            raise Refused(url)
        r = requests.get(url, headers=headers, timeout=_TIMEOUT, stream=True,
                         allow_redirects=False)
        if r.is_redirect and r.headers.get("location"):
            nxt = urljoin(url, r.headers["location"])
            r.close()
            url = nxt
            continue
        return r
    raise Refused(url)                    # demasiadas redirecciones


def fetch(url: str, range_header: str | None = None):
    """(status, cabeceras, cuerpo) para el endpoint. El cuerpo es bytes (lista
    ya reescrita) o un iterador asíncrono de trozos (segmento), junto con la
    función que cierra la conexión de origen."""
    r = open_upstream(url, range_header)
    it = r.iter_content(_CHUNK)
    try:
        head = next(it, b"")
    except Exception:
        r.close()
        raise
    ctype = r.headers.get("content-type", "")
    if r.ok and _is_playlist(ctype, head):
        try:
            data = bytearray(head)
            for chunk in it:
                data += chunk
                if len(data) > _MAX_PLAYLIST:
                    raise Refused(url)
        finally:
            r.close()
        text = rewrite_playlist(data.decode("utf-8", errors="replace"), r.url)
        return (r.status_code,
                {"Content-Type": "application/vnd.apple.mpegurl",
                 "Cache-Control": "no-store"},
                text.encode("utf-8"), None)
    headers = {k: v for k, v in r.headers.items() if k.lower() in _PASS}
    return r.status_code, headers, _relay(head, it, r), r.close


async def _relay(head: bytes, it, r):
    """Trozos del segmento según llegan. Al cortar el cliente, la tarea se
    cancela aquí dentro y el finally cierra la conexión de origen."""
    import anyio
    try:
        if head:
            yield head
        while True:
            chunk = await anyio.to_thread.run_sync(next, it, None)
            if chunk is None:
                break
            if chunk:
                yield chunk
    finally:
        r.close()
