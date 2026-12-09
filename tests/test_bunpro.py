"""Sincronización con Bunpro: de revisiones a lemas, y sin pisar lo del usuario."""
import json
import time

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import bunpro, db

# Tokenizador de mentira con las segmentaciones que da ja_core_news_sm
SPLITS = {
    "お土産": [("お", "お", "NOUN"), ("土産", "土産", "NOUN")],
    "早く": [("早く", "早い", "ADJ")],
    "たことがある": [("た", "た", "AUX"), ("こと", "こと", "NOUN"),
                   ("が", "が", "ADP"), ("ある", "ある", "VERB")],
    "バレンタインデー": [("バレンタイン", "バレンタイン", "NOUN"), ("デー", "デー", "NOUN")],
}


def fake_tok(text):
    return SPLITS.get(text, [(text, text.lower(), "NOUN")])


def V(title, streak, furigana=None):
    return {"type": "Vocab", "title": title, "furigana": furigana or title,
            "streak": streak}


def G(title, streak):
    return {"type": "GrammarPoint", "title": title, "furigana": title,
            "streak": streak}


@pytest.fixture(autouse=True)
def isolated_files(monkeypatch, tmp_path):
    monkeypatch.setattr(bunpro, "TOKEN_PATH", tmp_path / "bunpro.json")
    monkeypatch.setattr(bunpro, "CACHE_PATH", tmp_path / "bunpro_items.json")
    monkeypatch.delenv("BUNPRO_FRONTEND_API_TOKEN", raising=False)


def test_levels_match_bunpro_buckets():
    assert [bunpro.level_name(s) for s in (1, 3, 4, 6, 7, 9, 10, 11, 12)] == [
        "beginner", "beginner", "adept", "adept", "seasoned", "seasoned",
        "expert", "expert", "master"]
    assert bunpro.status_of(6) == "learning" and bunpro.status_of(7) == "known"


def test_vocab_kana_reading_and_compounds():
    st = bunpro.compute_statuses([
        V("事", 11, "事（こと）"),
        V("来る", 4, "来（く）る"),
        V("お土産", 8, "お土産（みやげ）"),
        V("早く", 9, "早（はや）く"),          # spaCy lo normaliza: sin kana
        V("バレンタインデー", 10),
    ], fake_tok)
    assert st["事"] == "known" and st["こと"] == "known"
    assert st["来る"] == "learning" and st["くる"] == "learning"
    assert st["土産"] == "known" and "お" not in st
    assert st["早い"] == "known" and "はやく" not in st
    assert st["バレンタイン"] == "known"
    assert "デー" not in st                   # trocito de 2 kana: fuera


def test_word_itself_beats_its_pieces():
    # 土産 suelto en learning gana a la pieza de お土産 en known
    st = bunpro.compute_statuses([V("お土産", 11), V("土産", 2)], fake_tok)
    assert st["土産"] == "learning"


def test_grammar_titles():
    st = bunpro.compute_statuses([
        G("のに", 9), G("ている①", 10), G("まるで…ようだ", 8),
        G("る-Verb (Dictionary)", 12), G("たことがある", 5),
        G("Verb［せる・させる］", 10), G("てしまう・ちゃう", 4),
    ], fake_tok)
    assert st["せる"] == "known" and st["させる"] == "known"
    assert "る" not in st
    # forma estándar → su contracción del habla
    assert st["てる"] == "known" and st["じゃう"] == "learning"
    assert st["のに"] == "known" and st["ている"] == "known"
    assert st["まるで"] == "known" and st["ようだ"] == "known"
    assert not any("verb" in k for k in st)
    assert st["た"] == "learning" and st["こと"] == "learning"


def test_apply_never_overrides_user_changes(tmp_path):
    con = db.connect(tmp_path / "t.db")
    db.set_word_status(con, "猫", "ignored", "ja")    # puesto a mano
    r = bunpro.apply(con, {"猫": "known", "犬": "learning", "鳥": "learning"})
    assert r == {"added": 2, "updated": 0, "kept": 1, "total": 3}
    assert db.synced_statuses(con, "bunpro", "ja") == {"犬": "learning", "鳥": "learning"}
    assert db.word_statuses(con, "ja")["猫"] == "ignored"

    # Bunpro sube 犬; el usuario había marcado 鳥 como conocida a mano
    db.set_word_status(con, "鳥", "known", "ja")
    r = bunpro.apply(con, {"猫": "known", "犬": "known", "鳥": "learning"})
    ws = db.word_statuses(con, "ja")
    assert ws["犬"] == "known" and ws["鳥"] == "known" and ws["猫"] == "ignored"
    assert r["updated"] == 1 and r["kept"] == 2


def test_apply_adopts_matching_preexisting_rows(tmp_path):
    """Un lema que ya tenía el mismo estado (importado antes) pasa a ser de
    Bunpro: cuando Bunpro lo cambie, se seguirá."""
    con = db.connect(tmp_path / "t.db")
    db.set_word_status(con, "犬", "learning", "ja")
    bunpro.apply(con, {"犬": "learning"})
    bunpro.apply(con, {"犬": "known"})
    assert db.word_statuses(con, "ja")["犬"] == "known"


def test_other_languages_untouched(tmp_path):
    con = db.connect(tmp_path / "t.db")
    db.set_word_status(con, "gos", "known", "ca")
    bunpro.apply(con, {"gos": "learning"})
    assert db.word_statuses(con, "ca") == {"gos": "known"}


def test_clean_token():
    assert bunpro.clean_token(" abc ") == "abc"
    assert bunpro.clean_token("frontend_api_token=abc; path=/") == "abc"


# ---------- red simulada ----------

class Resp:
    def __init__(self, code, data=None):
        self.status_code, self._d = code, data

    def json(self):
        return self._d

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeSession:
    def __init__(self, routes):
        self.routes, self.headers, self.calls = routes, {}, []

    def request(self, method, url, json=None, timeout=None):
        path = url.split("/frontend/", 1)[1]
        self.calls.append((method, path))
        r = self.routes.get((method, path))
        if callable(r):
            r = r()
        return r if isinstance(r, Resp) else Resp(200, r) if r is not None else Resp(404)


def _rev(rtype, rid, streak):
    return {"attributes": {"reviewable_type": rtype, "reviewable_id": rid,
                           "streak": streak, "review_misses": 0,
                           "next_review": None}}


ROUTES = {
    ("GET", "reviews/hydrate_reviewable_index?reviewable_type=Vocab"):
        {"data": [_rev("Vocab", 1, 11), _rev("Vocab", 2, 3)]},
    ("GET", "reviews/hydrate_reviewable_index?reviewable_type=GrammarPoint"):
        {"data": [_rev("GrammarPoint", 9, 10)]},
    ("GET", "reviewables/vocab/1"): {"data": {"attributes": {
        "id": 1, "title": "犬", "furigana": "犬（いぬ）", "type_pascal": "Vocab"}}},
    ("GET", "reviewables/vocab/2"): {"data": {"attributes": {
        "id": 2, "title": "猫", "furigana": "猫（ねこ）", "type_pascal": "Vocab"}}},
    ("GET", "reviewables/grammar_point/9"): {"data": {"attributes": {
        "id": 9, "title": "のに", "furigana": "のに", "type_pascal": "GrammarPoint"}}},
}


def test_sync_end_to_end_and_cache(tmp_path):
    con = db.connect(tmp_path / "t.db")
    s = FakeSession(dict(ROUTES))
    res = bunpro.sync(con, "tok", client=bunpro.Client("tok", s), tokenize=fake_tok)
    ws = db.word_statuses(con, "ja")
    assert ws == {"犬": "known", "いぬ": "known", "猫": "learning",
                  "ねこ": "learning", "のに": "known"}
    assert res["vocab"] == 2 and res["grammar"] == 1 and res["added"] == 5
    assert s.headers["Authorization"] == "Token token=tok"

    # segunda vez: los datos de las palabras salen de la caché
    s2 = FakeSession(dict(ROUTES))
    bunpro.sync(con, "tok", client=bunpro.Client("tok", s2), tokenize=fake_tok)
    assert not any(p.startswith("reviewables/") for _, p in s2.calls)


def test_sync_retries_503_and_reports_bad_token(tmp_path):
    con = db.connect(tmp_path / "t.db")
    routes = dict(ROUTES)
    flaky = iter([Resp(503), Resp(200, routes[("GET", "reviewables/vocab/1")])])
    routes[("GET", "reviewables/vocab/1")] = lambda: next(flaky)
    bunpro.sync(con, "t", client=bunpro.Client("t", FakeSession(routes)),
                tokenize=fake_tok)
    assert db.word_statuses(con, "ja")["犬"] == "known"

    bad = {k: Resp(401) for k in ROUTES}
    with pytest.raises(bunpro.BunproError) as e:
        bunpro.sync(con, "t", client=bunpro.Client("t", FakeSession(bad)),
                    tokenize=fake_tok)
    assert e.value.key == "err.bunpro_token"


# ---------- API ----------

def _client(tmp_path):
    main.CON = db.connect(tmp_path / "t.db")
    return TestClient(main.app)


def _wait(c, jid):
    for _ in range(100):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("job colgado")


def test_api_requires_token(tmp_path):
    c = _client(tmp_path)
    assert c.get("/api/bunpro").json() == {"has_token": False, "last": None}
    r = c.post("/api/bunpro/sync", json={})
    assert r.status_code == 400 and r.json()["error_key"] == "err.bunpro_no_token"


def test_api_saves_token_only_after_success(tmp_path, monkeypatch):
    c = _client(tmp_path)
    monkeypatch.setattr(bunpro, "sync", lambda con, tok, prog: {
        "added": 1, "updated": 0, "kept": 0, "known": 1, "learning": 0})
    j = _wait(c, c.post("/api/bunpro/sync",
                        json={"token": "frontend_api_token=good"}).json()["job_id"])
    assert j["status"] == "done"
    st = c.get("/api/bunpro").json()
    assert st["has_token"] and st["last"]["known"] == 1
    assert "good" not in json.dumps(st)              # el token no sale nunca

    def boom(con, tok, prog):
        raise bunpro.BunproError("err.bunpro_token", "x")
    monkeypatch.setattr(bunpro, "sync", boom)
    j = _wait(c, c.post("/api/bunpro/sync", json={"token": "bad"}).json()["job_id"])
    assert j["status"] == "error" and j["key"] == "err.bunpro_token"
    assert bunpro.load_token() == "good"
