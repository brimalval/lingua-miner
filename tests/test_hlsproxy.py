"""Proxy HLS (app/hlsproxy.py) y su uso para el HD de YouTube en «Ver online»."""
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
from requests.structures import CaseInsensitiveDict

import app.main as main
from app import hlsproxy, stream

M = "https://manifest.googlevideo.com/api/manifest/hls_variant/id/abc/file/index.m3u8"
SEG = "https://rr4---sn-x.googlevideo.com/videoplayback/id/abc/sq/1"


def _target(proxied: str) -> str:
    """URL de origen detrás de una ruta del proxy."""
    p = urlparse(proxied)
    assert p.path == hlsproxy.PATH and not p.netloc
    return parse_qs(p.query)["u"][0]


class FakeResp:
    def __init__(self, url, status=200, body=b"", headers=None):
        self.url, self.status_code, self._body = url, status, body
        self.headers = CaseInsensitiveDict(headers or {})
        self.closed = False

    @property
    def is_redirect(self):
        return self.status_code in (301, 302, 303, 307, 308)

    @property
    def ok(self):
        return self.status_code < 400

    def iter_content(self, n):
        for i in range(0, len(self._body), n):
            yield self._body[i:i + n]

    def close(self):
        self.closed = True


def _fake_get(routes, calls):
    def get(url, headers=None, **kw):
        calls.append((url, headers or {}, kw))
        assert kw.get("allow_redirects") is False      # las redirecciones, a mano
        return routes[url]()
    return get


# ---------- reescritura de listas ----------

def test_rewrites_master_variants_and_audio_groups():
    body = (
        "#EXTM3U\n"
        '#EXT-X-MEDIA:URI="https://manifest.googlevideo.com/api/manifest/'
        'hls_playlist/itag/233/index.m3u8",TYPE=AUDIO,GROUP-ID="233",NAME="a"\n'
        "#EXT-X-STREAM-INF:BANDWIDTH=4000000,RESOLUTION=1920x1080,AUDIO=\"233\"\n"
        "https://manifest.googlevideo.com/api/manifest/hls_playlist/itag/617/index.m3u8\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=300000,RESOLUTION=640x360,AUDIO=\"233\"\n"
        "low/index.m3u8\n")
    out = hlsproxy.rewrite_playlist(body, M)
    lines = out.splitlines()
    media = next(ln for ln in lines if ln.startswith("#EXT-X-MEDIA"))
    uri = media.split('URI="')[1].split('"')[0]
    assert _target(uri).endswith("/itag/233/index.m3u8")
    assert 'TYPE=AUDIO,GROUP-ID="233"' in media           # el resto, intacto
    uris = [ln for ln in lines if ln and not ln.startswith("#")]
    assert [_target(u) for u in uris] == [
        "https://manifest.googlevideo.com/api/manifest/hls_playlist/itag/617/index.m3u8",
        # relativa: contra la URL de la lista
        "https://manifest.googlevideo.com/api/manifest/hls_variant/id/abc/file/low/index.m3u8"]
    assert all(u.startswith(hlsproxy.PATH + "?u=https%3A%2F%2F") for u in uris)


def test_rewrites_media_playlist_segments_map_and_key():
    base = "https://manifest.googlevideo.com/api/manifest/hls_playlist/itag/617/index.m3u8"
    body = (
        "#EXTM3U\n#EXT-X-TARGETDURATION:7\n"
        '#EXT-X-MAP:URI="https://rr4---sn-x.googlevideo.com/videoplayback/sq/0"\n'
        '#EXT-X-KEY:METHOD=AES-128,URI="/key/1"\n'
        "#EXTINF:5.0,\nhttps://rr4---sn-x.googlevideo.com/videoplayback/sq/1\n"
        "#EXTINF:5.0,\nseg/2.ts\n#EXT-X-ENDLIST\n")
    out = hlsproxy.rewrite_playlist(body, base)
    attrs = [ln.split('URI="')[1].split('"')[0] for ln in out.splitlines() if 'URI="' in ln]
    assert [_target(a) for a in attrs] == [
        "https://rr4---sn-x.googlevideo.com/videoplayback/sq/0",
        "https://manifest.googlevideo.com/key/1"]
    segs = [ln for ln in out.splitlines() if ln and not ln.startswith("#")]
    assert [_target(s) for s in segs] == [
        "https://rr4---sn-x.googlevideo.com/videoplayback/sq/1",
        "https://manifest.googlevideo.com/api/manifest/hls_playlist/itag/617/seg/2.ts"]
    assert "#EXTINF:5.0," in out and out.rstrip().endswith("#EXT-X-ENDLIST")


def test_allowlist():
    assert hlsproxy.allowed(M)
    assert hlsproxy.allowed(SEG)
    assert not hlsproxy.allowed("http://rr4---sn-x.googlevideo.com/x")      # no https
    assert not hlsproxy.allowed("https://googlevideo.com.evil.example/x")
    assert not hlsproxy.allowed("https://evilgooglevideo.com/x")
    assert not hlsproxy.allowed("https://127.0.0.1/x")
    assert not hlsproxy.allowed("file:///etc/passwd")
    assert not hlsproxy.allowed("")


# ---------- endpoint ----------

def _client(tmp_path):
    main.CON = main.db.connect(tmp_path / "t.db")
    return TestClient(main.app)


def test_proxy_refuses_disallowed_host_without_fetching(tmp_path):
    c = _client(tmp_path)
    with patch("requests.get") as get:
        for bad in ("https://example.com/a.m3u8", "http://rr4.googlevideo.com/x",
                    "https://169.254.169.254/latest/meta-data/", ""):
            r = c.get(hlsproxy.PATH, params={"u": bad})
            assert r.status_code == 403
            assert r.json()["error_key"] == "err.hls_host"
    get.assert_not_called()


def test_proxy_refuses_redirect_to_disallowed_host(tmp_path):
    calls = []
    routes = {SEG: lambda: FakeResp(SEG, 302, headers={
        "Location": "https://internal.example/secret"})}
    c = _client(tmp_path)
    with patch("requests.get", side_effect=_fake_get(routes, calls)):
        r = c.get(hlsproxy.PATH, params={"u": SEG})
    assert r.status_code == 403
    assert [u for u, _, _ in calls] == [SEG]           # el destino nunca se pide


def test_proxy_serves_rewritten_playlist_after_redirects(tmp_path):
    hop = "https://rr1---sn-y.googlevideo.com/api/manifest/hls_variant/id/abc/index.m3u8"
    body = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nv/617.m3u8\n"
    calls = []
    routes = {M: lambda: FakeResp(M, 302, headers={"Location": hop}),
              hop: lambda: FakeResp(hop, 200, body,
                                    {"Content-Type": "application/vnd.apple.mpegurl"})}
    c = _client(tmp_path)
    with patch("requests.get", side_effect=_fake_get(routes, calls)):
        r = c.get(hlsproxy.PATH, params={"u": M})
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/vnd.apple.mpegurl"
    uri = [ln for ln in r.text.splitlines() if ln and not ln.startswith("#")][0]
    # relativa a la URL final, la de después de la redirección
    assert _target(uri) == "https://rr1---sn-y.googlevideo.com/api/manifest/hls_variant/id/abc/v/617.m3u8"
    assert all("Mozilla" in h["User-Agent"] for _, h, _ in calls)


def test_proxy_detects_playlist_by_content(tmp_path):
    body = b"#EXTM3U\n#EXTINF:5,\nhttps://rr4---sn-x.googlevideo.com/s/1\n"
    routes = {M: lambda: FakeResp(M, 200, body, {"Content-Type": "text/plain"})}
    c = _client(tmp_path)
    with patch("requests.get", side_effect=_fake_get(routes, [])):
        r = c.get(hlsproxy.PATH, params={"u": M})
    assert hlsproxy.PATH + "?u=" in r.text


def test_proxy_streams_segment_with_range(tmp_path):
    data = bytes(range(256)) * 1024                     # 256 KB: varios trozos
    resp = FakeResp(SEG, 206, data, {
        "Content-Type": "video/mp4", "Content-Length": str(len(data)),
        "Content-Range": f"bytes 0-{len(data) - 1}/999999", "Accept-Ranges": "bytes",
        "Set-Cookie": "x=1"})
    calls = []
    c = _client(tmp_path)
    with patch("requests.get", side_effect=_fake_get({SEG: lambda: resp}, calls)):
        r = c.get(hlsproxy.PATH, params={"u": SEG}, headers={"Range": "bytes=0-"})
    assert r.status_code == 206
    assert r.content == data
    assert r.headers["content-range"] == f"bytes 0-{len(data) - 1}/999999"
    assert r.headers["content-type"] == "video/mp4"
    assert "set-cookie" not in r.headers                 # solo las del reproductor
    assert calls[0][1]["Range"] == "bytes=0-"
    assert calls[0][2]["stream"] is True                 # sin bajar el segmento entero
    assert resp.closed


def test_proxy_upstream_failure_is_502(tmp_path):
    c = _client(tmp_path)
    with patch("requests.get", side_effect=OSError("boom")):
        r = c.get(hlsproxy.PATH, params={"u": SEG})
    assert r.status_code == 502


# ---------- elegir el HLS para reproducir ----------

def _yt_info(prog_url="https://rr4---sn-x.googlevideo.com/videoplayback?itag=18"):
    fmts = [{"format_id": "18", "height": 360, "vcodec": "avc1", "acodec": "mp4a",
             "protocol": "https", "format_note": "360p", "url": prog_url}]
    for h in (144, 360, 720, 1080):
        fmts.append({"format_id": f"hls-{h}", "protocol": "m3u8_native", "height": h,
                     "vcodec": "avc1", "acodec": "none", "manifest_url": M,
                     "url": f"https://manifest.googlevideo.com/hls_playlist/{h}"})
    return {"title": "動画", "duration": 1634, "formats": fmts}


def test_youtube_like_plays_hls_but_cuts_progressive(monkeypatch):
    stream._CACHE.clear()
    monkeypatch.setattr(stream, "_extract", lambda u, *a: _yt_info())
    monkeypatch.setattr(stream, "_forbidden", lambda u: False)
    monkeypatch.setattr(stream, "_browser_can_load", lambda u: False)
    url = "https://www.youtube.com/watch?v=AOb4eVb1kPk"
    r = stream.resolve(url)
    assert r["hls_url"] == M and r["hls_height"] == 1080
    assert r["is_hls"] is False and r["best_height"] == 360
    play, h = stream.playback_hls(url, 360)
    assert _target(play) == M
    assert h == 0                     # el 360 guardado al crear no se eligió: Auto
    assert stream.playback_hls(url, 720)[1] == 720
    # ffmpeg (tarjetas, condensado) sigue recibiendo el progresivo
    fresh, heights, is_hls = stream.stream_url(url, 1080)
    assert fresh.endswith("itag=18") and is_hls is False
    assert [x["height"] for x in heights] == [360]
    stream._CACHE.clear()


def test_youtube_merges_hls_from_client_whose_progressive_is_forbidden(monkeypatch):
    """El cliente por defecto da el 18 con 403 y un HLS que sí va; tv_simply da
    el 18 bueno sin HLS. Se juntan, y se recuerda el cliente del HLS."""
    stream._CACHE.clear()
    bad, good = "https://rr4.googlevideo.com/bad", "https://rr4.googlevideo.com/good"
    tv = {"youtube": {"player_client": ["tv_simply"]}}
    monkeypatch.setattr(stream.ytdlp, "youtube_attempts", lambda u: [None, tv])

    def extract(u, args=None):
        if args is None:
            return _yt_info(bad)
        info = _yt_info(good)
        info["formats"] = info["formats"][:1]                    # sin HLS
        return info
    monkeypatch.setattr(stream, "_extract", extract)
    monkeypatch.setattr(stream, "_forbidden", lambda u: u == bad)
    worked = []
    monkeypatch.setattr(stream.ytdlp, "youtube_worked", worked.append)
    r = stream.resolve("https://www.youtube.com/watch?v=x")
    assert r["best_url"] == good and r["hls_url"] == M and r["hls_height"] == 1080
    assert worked == [None]
    stream._CACHE.clear()


def test_forbidden_hls_alone_still_reports_blocked(monkeypatch):
    stream._CACHE.clear()
    monkeypatch.setattr(stream.ytdlp, "youtube_attempts", lambda u: [None])
    monkeypatch.setattr(stream, "_extract", lambda u, *a: _yt_info())
    monkeypatch.setattr(stream, "_forbidden", lambda u: True)
    r = stream.resolve("https://www.youtube.com/watch?v=x")
    assert r == {"blocked": True, "title": "動画"}
    stream._CACHE.clear()


def test_rtve_like_hls_only_unchanged(monkeypatch):
    stream._CACHE.clear()
    info = {"title": "T", "duration": 9, "formats": [
        {"protocol": "m3u8_native", "height": 720, "url": "https://rtve/720.m3u8",
         "manifest_url": "https://rtve/master.m3u8"}]}
    monkeypatch.setattr(stream, "_extract", lambda u, *a: info)
    monkeypatch.setattr(stream, "_browser_can_load", lambda u: True)
    r = stream.resolve("https://www.rtve.es/play/videos/x/")
    assert r["is_hls"] is True and r["best_url"] == "https://rtve/master.m3u8"
    assert not r["hls_url"]
    assert stream.playback_hls("https://www.rtve.es/play/videos/x/") == ("", 0)
    stream._CACHE.clear()


def test_hls_not_better_or_not_allowlisted_is_ignored(monkeypatch):
    stream._CACHE.clear()
    monkeypatch.setattr(stream, "_forbidden", lambda u: False)
    info = _yt_info()
    info["formats"] = [f for f in info["formats"] if (f.get("height") or 0) <= 360]
    monkeypatch.setattr(stream, "_extract", lambda u, *a: info)
    assert not stream.resolve("https://site/a")["hls_url"]          # no mejora
    other = _yt_info()
    for f in other["formats"][1:]:
        f["manifest_url"] = "https://cdn.example/master.m3u8"         # sin proxy
    monkeypatch.setattr(stream, "_extract", lambda u, *a: other)
    assert not stream.resolve("https://site/b")["hls_url"]
    stream._CACHE.clear()


def _wait(jid):
    import time
    t0 = time.time()
    while time.time() - t0 < 10:
        j = main.jobs.get(jid)
        if j["status"] in ("done", "error"):
            return j
        time.sleep(0.05)
    raise TimeoutError


def test_stream_url_endpoint_returns_proxied_hls(tmp_path, monkeypatch):
    stream._CACHE.clear()
    monkeypatch.setattr(stream, "_extract", lambda u, *a: _yt_info())
    monkeypatch.setattr(stream, "_forbidden", lambda u: False)
    monkeypatch.setattr(main, "_stream_subs_transcript", lambda r: ("[]", "none"))
    c = _client(tmp_path)
    j = _wait(c.post("/api/sessions/stream",
                     json={"url": "https://www.youtube.com/watch?v=x"}).json()["job_id"])
    assert j["status"] == "done", j.get("message")
    sid = j["result"]["session_id"]
    assert main.db.get_session(main.CON, sid)["stream_height"] == 0     # Auto
    u = c.get(f"/api/sessions/{sid}/stream-url").json()
    assert u["is_hls"] is True and u["hls_proxy"] is True
    assert _target(u["url"]) == M
    assert u["fallback"].endswith("itag=18") and u["height"] == 0
    # el menú de hls.js guarda la altura (y «Auto» como 0) sin pedir otra URL
    assert c.post(f"/api/sessions/{sid}/stream-height", json={"height": 720}).json()["ok"]
    assert c.get(f"/api/sessions/{sid}/stream-url").json()["height"] == 720
    c.post(f"/api/sessions/{sid}/stream-height", json={"height": 0})
    assert main.db.get_session(main.CON, sid)["stream_height"] == 0
    stream._CACHE.clear()


def test_stream_url_endpoint_hls_master_height_counts_as_auto(tmp_path):
    c = _client(tmp_path)
    sid = main.db.create_session(
        main.CON, language="ja", title="t", source_type="stream", media_path="m",
        srt_source="none", model_size="-", duration_secs=1, transcript_json="[]",
        page_url="https://rtve/x", stream_height=720)
    with patch("app.main.stream.stream_url",
               return_value=("https://rtve/m.m3u8", [{"height": 720, "label": "HLS"}], True)), \
         patch("app.main.stream.playback_hls", return_value=("", 0)):
        u = c.get(f"/api/sessions/{sid}/stream-url").json()
    assert u == {"url": "https://rtve/m.m3u8", "height": 0,
                 "heights": [{"height": 720, "label": "HLS"}], "is_hls": True}


def test_stream_height_rejects_non_stream(tmp_path):
    c = _client(tmp_path)
    r = c.post("/api/sessions/nope/stream-height", json={"height": 720})
    assert r.status_code == 400 and r.json()["error_key"] == "err.not_stream"
