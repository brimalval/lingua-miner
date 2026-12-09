"""Sincronizar el progreso de Bunpro con los estados de palabra del japonés.

Quien estudia en Bunpro ya tiene allí, palabra por palabra, lo que sabe y lo que
está aprendiendo. Sin esto el primer vídeo en japonés sale rojo entero aunque se
sepa todo el N5 y el N4.

**Qué se lee.** Bunpro no tiene API pública; se usa la misma que su web
(`api.bunpro.jp/api/frontend`), con el token de la cookie `frontend_api_token`.
Puede cambiar sin aviso. Tres llamadas bastan:

- `GET reviews/hydrate_reviewable_index?reviewable_type=Vocab|GrammarPoint`:
  todas las revisiones del usuario, con `streak` (nivel SRS 0-12).
- `POST decks/{code}/contents` (sí, POST: con GET da 404): los datos de cada
  palabra de un mazo (título, furigana). Se guardan en caché; no cambian.
- `GET reviewables/{vocab|grammar_point}/{id}`: las que no están en ningún mazo.

**Niveles.** streak 1-3 Beginner, 4-6 Adept, 7-9 Seasoned, 10-11 Expert,
12 Master (comprobado contra `user_stats/jlpt_progress_mixed`). Desde Seasoned
(intervalos de semanas) la palabra cuenta como conocida; antes, aprendiendo.

**De Bunpro a lemas.** Los estados se guardan por lema, así que cada título se
pasa por el MISMO modelo spaCy que tokeniza los subtítulos: lo que importa es
coincidir con lo que la app verá. Además de la palabra tal cual:

- su lectura en kana (事 → こと, 来る → くる): en el habla se escriben así;
- de una expresión partida (お土産 → お + 土産) se marcan sus palabras;
- de la gramática, sus palabras gramaticales (だ, ます, て, のに…).

**Nunca pisa lo que marcaste tú.** `synced_status` recuerda qué escribió la
sincronización. Una palabra solo se actualiza si no tiene estado o si sigue
teniendo el que puso Bunpro la última vez; si la cambiaste a mano, manda la tuya.
"""
import json
import os
import re

from . import config, db

API = "https://api.bunpro.jp/api/frontend"
SOURCE = "bunpro"
LANG = "ja"
KNOWN_MIN_STREAK = 7                      # Seasoned o más → conocida
TOKEN_PATH = config.APP_DIR / "bunpro.json"
CACHE_PATH = config.APP_DIR / "bunpro_items.json"

TYPES = {"Vocab": "vocab", "GrammarPoint": "grammar_point"}
CONTENT_POS = {"NOUN", "PROPN", "VERB", "ADJ", "ADV", "INTJ", "PRON", "NUM"}
AFFIXES = {"お", "ご", "御", "さん", "様", "さま", "ちゃん"}
RANK = {"learning": 1, "known": 2}
# Contracciones del habla que Bunpro enseña en su forma estándar: siguen el
# progreso de esa forma (en los subtítulos salen tal cual, como lema propio)
ALIASES = {"ている": ("てる", "ってる"), "ておく": ("とく",),
           "てしまう": ("ちゃう", "じゃう"), "ては": ("ちゃ",),
           "では": ("じゃ",), "くらい": ("ぐらい",), "ぐらい": ("くらい",)}

_KANJI = re.compile(r"[一-鿿々〆ヶ]")
_RUBY = re.compile(r"[一-鿿々〆ヶ]+（([^）]+)）")
_KANA = re.compile(r"[\u3040-\u30ffー]+")
_SHORT_KANA = re.compile(r"[぀-ヿー]{1,2}")
_WORD = re.compile(r"[\w々〆ー]+")
_ASCII = re.compile(r"[A-Za-z]")
_CIRCLED = re.compile(r"[①-⑳]")


class BunproError(RuntimeError):
    def __init__(self, key: str, msg: str):
        super().__init__(msg)
        self.key = key


def level_name(streak: int) -> str:
    if streak <= 0:
        return "unlearned"
    return ("beginner" if streak <= 3 else "adept" if streak <= 6
            else "seasoned" if streak <= 9 else "expert" if streak <= 11
            else "master")


def status_of(streak: int) -> str:
    return "known" if streak >= KNOWN_MIN_STREAK else "learning"


# ---------- token ----------

def load_token() -> str:
    tok = _state().get("token", "")
    return tok or os.environ.get("BUNPRO_FRONTEND_API_TOKEN", "")


def _state() -> dict:
    try:
        return json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_token(token: str) -> None:
    TOKEN_PATH.write_text(json.dumps({**_state(), "token": token}), encoding="utf-8")
    try:
        TOKEN_PATH.chmod(0o600)           # es una credencial de la cuenta
    except OSError:
        pass


def clean_token(raw: str) -> str:
    """Acepta el valor pelado o «frontend_api_token=…» copiado de DevTools."""
    t = (raw or "").strip().strip('"\'')
    if "=" in t:
        t = t.split("=", 1)[1]
    return t.split(";", 1)[0].strip()


# ---------- red ----------

class Client:
    def __init__(self, token: str, session=None):
        import requests
        self.s = session or requests.Session()
        self.s.headers.update({"Authorization": f"Token token={token}",
                               "Accept": "application/json"})

    def _req(self, method: str, path: str, body=None, tries: int = 3):
        last = None
        for _ in range(tries):    # Bunpro da 503 sueltos (Heroku); se reintenta
            try:
                r = self.s.request(method, f"{API}/{path}", json=body, timeout=30)
            except Exception as e:                     # noqa: BLE001
                last = e
                continue
            if r.status_code in (401, 403):
                raise BunproError("err.bunpro_token",
                                  "Bunpro rechazó el token (¿caducado?)")
            if r.status_code == 404:
                return None
            if r.status_code >= 500:
                last = RuntimeError(f"HTTP {r.status_code}")
                continue
            r.raise_for_status()
            return r.json()
        raise BunproError("err.bunpro_down", f"Bunpro no responde: {last}")

    def reviews(self, rtype: str) -> list[dict]:
        d = self._req("GET", f"reviews/hydrate_reviewable_index?reviewable_type={rtype}")
        return [x["attributes"] for x in (d or {}).get("data", [])]

    def decks(self) -> list[str]:
        """Mazos del usuario y luego los oficiales de Bunpro (N5 → N1)."""
        codes: list[str] = []
        mine = self._req("GET", "decks/my_decks") or {}
        for v in mine.values():
            for x in (v.get("data") if isinstance(v, dict) else None) or []:
                codes.append(x["attributes"]["deck_code"])
        explore = self._req("GET", "decks/explore") or {}
        official = []
        for kind in ("vocab", "grammar"):
            for x in (explore.get(kind) or {}).get("decks", {}).get("data", []):
                a = x["attributes"]
                if a.get("is_bunpro_deck") and a.get("slug", "").startswith("bunpro-n"):
                    official.append((a["slug"][8:9], a["deck_code"]))
        codes += [c for _, c in sorted(official, key=lambda t: -int(t[0] or 0))]
        return list(dict.fromkeys(codes))

    def deck_items(self, code: str) -> list[dict]:
        out, page = [], 1
        while page:
            d = self._req("POST", f"decks/{code}/contents",
                          {"page": page, "per_page": 1000,
                           "sorting_order": "default", "filters": {}})
            if not d:
                break
            out += [x["attributes"] for x in d["contents"].get("included", [])]
            page = d.get("pagy", {}).get("next")
        return out

    def item(self, rtype: str, rid: int) -> dict | None:
        return _find_item(self._req("GET", f"reviewables/{TYPES[rtype]}/{rid}"))


def _find_item(x):
    if isinstance(x, dict):
        if "title" in x and "type_pascal" in x:
            return x
        x = list(x.values())
    if isinstance(x, list):
        for v in x:
            r = _find_item(v)
            if r:
                return r
    return None


def _key(rtype: str, rid) -> str:
    return f"{rtype}:{rid}"


def _slim(a: dict) -> dict:
    return {k: a.get(k) for k in ("title", "furigana", "meaning", "level")}


def fetch(client: Client, progress=lambda p, m: None) -> list[dict]:
    """Revisiones del usuario con los datos de cada palabra o punto gramatical."""
    try:
        cache = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    progress(0.05, "reviews")
    reviews = [r for t in TYPES for r in client.reviews(t)]
    missing = {_key(r["reviewable_type"], r["reviewable_id"]) for r in reviews} - set(cache)
    if len(missing) > 50:            # primera vez: por mazos (1 petición = 1000)
        for i, code in enumerate(client.decks()):
            if not missing:
                break
            progress(0.1 + 0.6 * min(i / 12, 1), "decks")
            for a in client.deck_items(code):
                k = _key(a.get("type_pascal"), a.get("id"))
                cache[k] = _slim(a)
                missing.discard(k)
    for k in sorted(missing)[:300]:  # sueltas (mazos propios, fuera de JLPT)
        rtype, rid = k.split(":")
        a = client.item(rtype, int(rid))
        if a:
            cache[k] = _slim(a)
    CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    rows = []
    for r in reviews:
        it = cache.get(_key(r["reviewable_type"], r["reviewable_id"]))
        if not it:
            continue
        rows.append({**it, "type": r["reviewable_type"], "streak": r["streak"],
                     "misses": r.get("review_misses", 0),
                     "next_review": r.get("next_review")})
    return rows


# ---------- de Bunpro a lemas ----------

def _reading(furigana: str) -> str:
    rd = _RUBY.sub(r"\1", furigana or "")
    return "" if _KANJI.search(rd) or "（" in rd else rd


def _grammar_variants(title: str) -> list[str]:
    """«まるで…ようだ» → [まるで, ようだ]; «ている①» → [ている].
    Con palabras en inglés solo vale lo de los corchetes: «Verb［せる・させる］»
    → [せる, させる]; «る-Verb (Dictionary)» → [] (ese る no es una palabra)."""
    t = _CIRCLED.sub("", title)
    if _ASCII.search(t):
        t = " ".join(re.findall(r"［([^］]*)］", t))
    t = re.sub(r"[～〜+\-]", " ", t)
    return [p.strip() for p in re.split(r"[・…/／\s]+", t)
            if p.strip() and _WORD.fullmatch(p.strip())]


def compute_statuses(rows: list[dict], tokenize) -> dict[str, str]:
    """{lema: estado}. `tokenize(texto)` → [(texto, lema, pos), …] sin espacios
    ni puntuación. Por capas: la palabra misma manda sobre su lectura en kana, y
    esta sobre las piezas de expresiones y patrones gramaticales."""
    tiers: list[dict[str, list[str]]] = [{}, {}, {}, {}]

    def add(tier: int, lemma: str, st: str):
        if lemma and _WORD.fullmatch(lemma):
            tiers[tier].setdefault(lemma, []).append(st)

    for r in rows:
        st = status_of(r["streak"])
        if r["type"] == "Vocab":
            toks = tokenize(r["title"])
            if len(toks) == 1:
                lm = toks[0][1]
                add(0, lm, st)
                rd = _reading(r.get("furigana"))
                if lm == r["title"].lower() and _KANJI.search(r["title"]) and len(rd) >= 2:
                    add(2, rd, st)
            else:
                for _, lm, pos in toks:
                    if pos in CONTENT_POS and lm not in AFFIXES and not _SHORT_KANA.fullmatch(lm):
                        add(3, lm, st)
        else:
            for part in _grammar_variants(r["title"]):
                toks = tokenize(part)
                if _KANA.fullmatch(part) and len(part) >= 2:
                    # suelto se parte (ので → の + で), pero en una frase el
                    # tokenizador a menudo lo deja entero: que también cuente
                    add(1, part, st)
                    for alias in ALIASES.get(part, ()):
                        add(1, alias, st)
                if len(toks) == 1:
                    add(1, toks[0][1], st)
                else:
                    for _, lm, _pos in toks:
                        if lm not in AFFIXES:
                            add(3, lm, st)
    out: dict[str, str] = {}
    for tier in tiers:
        for lm, sts in tier.items():
            out.setdefault(lm, max(sts, key=RANK.get))
    return out


def spacy_tokenizer():
    from . import nlp
    model = nlp._spacy(LANG)
    if model is None:
        raise BunproError("err.bunpro_model",
                          "falta el modelo de japonés: descárgalo en Ajustes")

    def tok(text: str):
        return [(t.text, (t.lemma_ or t.text).lower(), t.pos_)
                for t in model(text) if not t.is_space and not t.is_punct]
    return tok


# ---------- aplicar ----------

def apply(con, statuses: dict[str, str], lang: str = LANG) -> dict:
    current = db.word_statuses(con, lang)
    owned = db.synced_statuses(con, SOURCE, lang)
    added = updated = kept = 0
    writes, adopt = [], []
    for lm, st in statuses.items():
        cur, prev = current.get(lm), owned.get(lm)
        if cur is None or cur == "tracking":
            writes.append((lm, st))
            added += 1
        elif cur == st:
            pass                                   # ya está; se adopta abajo
        elif prev is not None and cur == prev:     # lo puso Bunpro: se sigue
            writes.append((lm, st))
            updated += 1
        else:                                      # lo cambiaste tú: manda
            kept += 1
            continue
        if prev != st:
            adopt.append((lm, st))
    # una sola transacción: lema a lema con su commit eran cinco minutos
    db.set_word_statuses(con, writes, lang)
    db.set_synced_statuses(con, SOURCE, adopt, lang)
    return {"added": added, "updated": updated, "kept": kept,
            "total": len(statuses)}


def sync(con, token: str, progress=lambda p, m: None, client=None,
         tokenize=None) -> dict:
    client = client or Client(token)
    rows = fetch(client, progress)
    progress(0.8, "lemmas")
    statuses = compute_statuses(rows, tokenize or spacy_tokenizer())
    res = apply(con, statuses)
    res["vocab"] = sum(r["type"] == "Vocab" for r in rows)
    res["grammar"] = sum(r["type"] != "Vocab" for r in rows)
    res["known"] = sum(s == "known" for s in statuses.values())
    res["learning"] = sum(s == "learning" for s in statuses.values())
    return res


def last_sync() -> dict | None:
    return _state().get("last")


def save_last(res: dict) -> None:
    TOKEN_PATH.write_text(json.dumps({**_state(), "last": res}), encoding="utf-8")

