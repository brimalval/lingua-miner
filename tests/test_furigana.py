"""Furigana del japonés: la lectura en kana sobre los kanji.

El modelo de spaCy (Sudachi) da la lectura en katakana de cada token; aquí se
comprueba el reparto sobre el token (el okurigana no lleva ruby), que solo el
japonés la recibe y que el resto de idiomas tokeniza exactamente igual que
antes. spaCy se sustituye por un modelo de mentira: el ja_core_news_sm no está
en el CI.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import anki, db, furigana, languages, nlp

ROOT = Path(__file__).resolve().parent.parent
APP_JS = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
INDEX = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
I18N = (ROOT / "static" / "i18n.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "style.css").read_text(encoding="utf-8")

S = furigana.segments


# ---------- el reparto de la lectura (función pura) ----------

@pytest.mark.parametrize("surface, reading, want", [
    # okurigana: el ruby solo sobre el kanji
    ("抱え", "カカエ", [["抱", "かか"], ["え", ""]]),
    ("抱える", "カカエル", [["抱", "かか"], ["える", ""]]),
    ("食べる", "タベル", [["食", "た"], ["べる", ""]]),
    ("食べ", "タベ", [["食", "た"], ["べ", ""]]),
    ("行っ", "イッ", [["行", "い"], ["っ", ""]]),
    # prefijo en kana
    ("お茶", "オチャ", [["お", ""], ["茶", "ちゃ"]]),
    # kana entre dos grupos de kanji
    ("引き換え", "ヒキカエ", [["引", "ひ"], ["き", ""], ["換", "か"], ["え", ""]]),
    # el kana del medio también sale en la lectura del kanji: 聞(き)き
    ("聞き", "キキ", [["聞", "き"], ["き", ""]]),
    # solo kanji: la lectura entera, también las de un solo bloque (熟字訓)
    ("東京", "トウキョウ", [["東京", "とうきょう"]]),
    ("今日", "キョウ", [["今日", "きょう"]]),
    ("一人", "ヒトリ", [["一人", "ひとり"]]),
    ("時々", "トキドキ", [["時々", "ときどき"]]),
    ("一ヶ月", "イッカゲツ", [["一ヶ月", "いっかげつ"]]),
    # katakana mezclada con kanji: el kana se compara en hiragana
    ("ドイツ語", "ドイツゴ", [["ドイツ", ""], ["語", "ご"]]),
])
def test_segments(surface, reading, want):
    assert S(surface, reading) == want


@pytest.mark.parametrize("surface, reading", [
    ("スピード", "スピード"),      # katakana
    ("たべる", "タベル"),          # hiragana
    ("を", "ヲ"),
    ("。", "。"),                   # puntuación
    ("3", "サン"),                  # números
    ("2024", "ニセンニジュウヨン"),
    ("Netflix", "ネットフリックス"),  # latín
    ("", "カ"),
])
def test_no_furigana_without_kanji(surface, reading):
    assert S(surface, reading) is None


def test_missing_or_useless_reading():
    assert S("抱え", None) is None
    assert S("抱え", "") is None
    # Sudachi repite la superficie como lectura de lo que no conoce
    assert S("鬱鬱", "鬱鬱") is None
    assert S("漢字", "123") is None


def test_unalignable_kana_falls_back_to_whole_token():
    # el kana del token no está en la lectura: ruby sobre el token entero
    assert S("抱え", "ダキ") == [["抱え", "だき"]]
    # kanji con números o latín dentro: tampoco se reparte
    assert S("3枚", "サンマイ") == [["3枚", "さんまい"]]


def test_to_hiragana():
    assert furigana.to_hiragana("カカエル") == "かかえる"
    assert furigana.to_hiragana("スピード") == "すぴーど"      # ー se queda
    assert furigana.to_hiragana("ヴ") == "ゔ"
    assert furigana.to_hiragana("abc 1") == "abc 1"


def test_ruby_html_keeps_the_text_and_escapes():
    toks = [("お茶", S("お茶", "オチャ")), ("を", None), ("飲む", S("飲む", "ノム")),
            ("<", None), ("。", None)]
    html = furigana.ruby_html("お茶を 飲む<。", toks)
    assert html == ("お<ruby>茶<rt>ちゃ</rt></ruby>を <ruby>飲<rt>の</rt></ruby>む"
                    "&lt;。")


# ---------- tokenize(): de la misma pasada de spaCy ----------

def _tok(i, text, reading, lemma=None, pos="NOUN", punct=False):
    return SimpleNamespace(
        i=i, text=text, lemma_=lemma or text, pos_=pos, is_space=False,
        is_punct=punct, whitespace_="", dep_="", head=None,
        morph=SimpleNamespace(get=lambda k, r=reading: [r] if k == "Reading" and r else []))


class FakeModel:
    """Un spaCy de mentira: devuelve los tokens que se le den por texto."""

    def __init__(self, by_text):
        self.by_text = by_text
        self.calls = []

    def __call__(self, text):
        self.calls.append(text)
        return self.by_text[text]


JA = "お茶を抱える。"
JA_TOKS = [_tok(0, "お茶", "オチャ"), _tok(1, "を", "ヲ", pos="ADP"),
           _tok(2, "抱える", "カカエル", pos="VERB"), _tok(3, "。", "。", punct=True)]


@pytest.fixture
def ja(monkeypatch):
    fake = FakeModel({JA: JA_TOKS, "抱える": [_tok(0, "抱える", "カカエル")],
                      "来る": [_tok(0, "来る", "クル")]})
    monkeypatch.setattr(languages, "active_code", lambda: "ja")
    monkeypatch.setitem(nlp._NLPS, "ja", fake)
    monkeypatch.setattr(nlp, "zipf", lambda w: 4.0)
    return fake


def test_japanese_tokens_carry_readings(ja):
    toks = {t["t"]: t for t in nlp.tokenize(JA)}
    assert toks["お茶"]["rb"] == [["お", ""], ["茶", "ちゃ"]]
    assert toks["抱える"]["rb"] == [["抱", "かか"], ["える", ""]]
    assert "rb" not in toks["を"] and "rb" not in toks["。"]
    assert ja.calls == [JA]                 # una sola pasada por línea


def test_lemma_reading_reads_the_lemma_itself(ja):
    # 来(き)ます → 来る: la lectura del token no vale para el lema
    assert nlp.lemma_reading("来る") == "くる"
    assert nlp.lemma_reading("抱える") == "かかえる"
    assert nlp.lemma_reading("たべる") == ""       # sin kanji, nada
    assert nlp.lemma_reading("抱える", code="ca") == ""
    assert nlp.lemma_reading("重い 荷物") == ""   # expresión: sin lectura junta


def test_furigana_html(ja):
    assert nlp.furigana_html(JA) == (
        "お<ruby>茶<rt>ちゃ</rt></ruby>を<ruby>抱<rt>かか</rt></ruby>える。")
    assert nlp.furigana_html(JA, code="es") == ""


CA = "El gos corre."
CA_TOKS = [_tok(0, "El", "", lemma="el", pos="DET"), _tok(1, "gos", "", pos="NOUN"),
           _tok(2, "corre", "", lemma="córrer", pos="VERB"),
           _tok(3, ".", "", punct=True)]


@pytest.mark.parametrize("code", ["ca", "es"])
def test_other_languages_tokenize_exactly_as_before(monkeypatch, code):
    """Ni «rb» ni ninguna otra clave nueva: la misma salida que antes."""
    for t in CA_TOKS:
        t.whitespace_ = " " if t.i < 2 else ""
    # aunque el modelo diera una lectura, sin el flag no se mira
    CA_TOKS[1].morph = SimpleNamespace(get=lambda k: ["ゴス"])
    monkeypatch.setattr(languages, "active_code", lambda: code)
    monkeypatch.setitem(nlp._NLPS, code, FakeModel({CA: CA_TOKS}))
    monkeypatch.setattr(nlp, "zipf", lambda w: 4.0)
    toks = nlp.tokenize(CA)
    assert toks == [
        {"t": "El", "lemma": "el", "pos": "DET", "is_word": True, "zipf": 4.0, "ws": " "},
        {"t": "gos", "lemma": "gos", "pos": "NOUN", "is_word": True, "zipf": 4.0, "ws": " "},
        {"t": "corre", "lemma": "córrer", "pos": "VERB", "is_word": True, "zipf": 4.0,
         "ws": ""},
        {"t": ".", "lemma": "", "pos": "", "is_word": False, "zipf": 0.0, "ws": ""},
    ]
    assert not any("rb" in t for t in nlp.naive_tokenize("Hola, què tal?"))


def test_only_japanese_has_the_flag():
    assert [c for c, p in languages.PROFILES.items() if p.get("furigana")] == ["ja"]


# ---------- API ----------

def _client(tmp_path):
    main.CON = db.connect(tmp_path / "t.db")
    return TestClient(main.app)


def test_old_japanese_sessions_get_readings_when_opened(tmp_path, ja):
    """Sesiones guardadas antes del furigana: se re-tokenizan al abrirlas
    (TOK_VERSION) y la transcripción guardada queda ya con las lecturas."""
    c = _client(tmp_path)
    segs = [{"start": 0, "end": 1, "text": JA, "text_es": "tea",
             "tokens": [{"t": JA, "lemma": "", "pos": "", "is_word": False,
                         "zipf": 0, "ws": ""}]}]
    sid = db.create_session(main.CON, title="t", source_type="text", media_path="",
                            srt_source="text", model_size="-", duration_secs=0,
                            transcript_json=json.dumps(segs), language="ja")
    main.CON.execute("UPDATE sessions SET tok_version=5 WHERE id=?", (sid,))
    main.CON.commit()
    s = c.get(f"/api/sessions/{sid}").json()
    toks = {t["t"]: t for t in s["transcript"][0]["tokens"]}
    assert toks["抱える"]["rb"] == [["抱", "かか"], ["える", ""]]
    assert s["transcript"][0]["text_es"] == "tea"      # la traducción se queda
    saved = db.get_session(main.CON, sid)
    assert saved["tok_version"] == nlp.TOK_VERSION
    assert '"rb"' in saved["transcript_json"]


def test_lookup_returns_the_lemma_reading(tmp_path, ja, monkeypatch):
    c = _client(tmp_path)
    monkeypatch.setattr(main, "_word_info", lambda sel, sent: {
        "lemma": "抱える", "pos": "VERB", "headword": "", "word_es": "",
        "gloss_key": "抱える"})
    monkeypatch.setattr(main, "_sentence_es", lambda s: "")
    r = c.post("/api/lookup", json={"selection": "抱える", "sentence": JA}).json()
    assert r["reading"] == "かかえる"


def test_lookup_has_no_reading_in_other_languages(tmp_path, monkeypatch):
    c = _client(tmp_path)
    monkeypatch.setattr(main, "_word_info", lambda sel, sent: {
        "lemma": "gos", "pos": "NOUN", "headword": "", "word_es": "",
        "gloss_key": "gos"})
    monkeypatch.setattr(main, "_sentence_es", lambda s: "")
    r = c.post("/api/lookup", json={"selection": "gos", "sentence": "El gos"}).json()
    assert r["reading"] == ""


def test_furigana_setting(tmp_path):
    c = _client(tmp_path)
    s = c.get("/api/settings").json()
    assert s["furigana"] == "unknown"           # por defecto, estilo Migaku
    assert s["has_furigana"] is False           # el idioma por defecto es el catalán
    assert c.post("/api/settings", json={"furigana": "all"}).json()["furigana"] == "all"
    assert c.post("/api/settings", json={"furigana": "off"}).json()["furigana"] == "off"
    assert c.post("/api/settings", json={"furigana": "kanji"}).status_code == 400
    assert c.post("/api/settings", json={"furigana": True}).status_code == 400


def test_settings_say_when_the_language_has_furigana(tmp_path, monkeypatch):
    monkeypatch.setattr(languages, "active_code", lambda: "ja")
    assert _client(tmp_path).get("/api/settings").json()["has_furigana"] is True


# ---------- Anki ----------

CARD = {"paraula": "抱える", "lema": "抱える", "paraula_es": "to hold",
        "frase": JA, "frase_es": "", "language": "ja"}


def test_japanese_card_gets_ruby_and_reading(ja):
    f = anki.build_note(CARD, deck="D")["fields"]
    assert f["Frase"] == "お<ruby>茶<rt>ちゃ</rt></ruby>を<ruby>抱<rt>かか</rt></ruby>える。"
    assert f["ParaulaES"] == "【かかえる】 to hold"
    assert f["Paraula"] == "抱える"           # el primer campo, intacto


def test_japanese_card_without_model_goes_out_plain(monkeypatch):
    monkeypatch.setitem(nlp._NLPS, "ja", None)
    f = anki.build_note(CARD, deck="D")["fields"]
    assert f["Frase"] == JA and f["ParaulaES"] == "to hold"


def test_other_cards_are_untouched(ja):
    card = {**CARD, "language": "ca", "frase": "El gos <b>corre</b>", "paraula_es": "perro"}
    f = anki.build_note(card, deck="D")["fields"]
    assert f["Frase"] == "El gos <b>corre</b>" and f["ParaulaES"] == "perro"
    assert ja.calls == []
    # el tipo de nota no cambia: ni campos nuevos ni {{furigana:}}
    front, back = anki.templates()
    assert "furigana:" not in front + back


# ---------- frontend ----------

def test_frontend_renders_ruby_outside_the_selectable_text():
    # la lectura va en data-r y la pinta el CSS: textContent y la selección
    # siguen siendo «抱え», y eso es lo que va al popup y a la tarjeta
    assert '<rt data-r="${esc(r)}"></rt>' in APP_JS
    assert "rt[data-r]::before { content: attr(data-r); }" in CSS
    assert 'id="set-furigana"' in INDEX
    for key in ("set.furigana", "set.furi_all", "set.furi_unknown", "set.furi_off"):
        assert I18N.count(f'"{key}"') == 3, key
