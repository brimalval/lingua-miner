"""Furigana: la lectura en kana de las palabras con kanji (solo japonés).

El modelo de spaCy (Sudachi) da la lectura de cada token en katakana
(抱え → カカエ). Aquí se pasa a hiragana y se reparte sobre el token para que
el ruby cubra solo los kanji: 抱(かか)え, お茶(ちゃ), 引(ひ)き換(か)え.

Funciones puras, sin spaCy: nlp.py les pasa el texto y la lectura.
"""
import html
import re

# Kanji (bloques CJK unificados, extensión A y compatibilidad) más los signos
# que se leen como un kanji: 々 (時々), 〆 y la ヶ pequeña de 一ヶ月.
_KANJI = re.compile(r"[㐀-䶿一-鿿豈-﫿々〆ヶヵ]")
# Katakana con equivalente en hiragana (ァ..ゔ). ー y la ヶ/ヵ pequeñas se
# quedan como están: no tienen pareja que valga para la lectura.
_KATA_TO_HIRA = {c: c - 0x60 for c in range(0x30A1, 0x30F5)}
_KANA = re.compile(r"[ぁ-ゖァ-ヺーー]")


def has_kanji(text: str) -> bool:
    return bool(text) and bool(_KANJI.search(text))


def to_hiragana(text: str) -> str:
    """カカエ → かかえ. Lo demás (ー, latín, números) no se toca."""
    return (text or "").translate(_KATA_TO_HIRA)


def _runs(surface: str) -> list[tuple[str, str]]:
    """Trozos consecutivos del mismo tipo: («抱», "k"), («え», "a"). "k" =
    kanji, "a" = kana, "o" = cualquier otra cosa (latín, números)."""
    out: list[tuple[str, str]] = []
    for ch in surface:
        kind = "k" if _KANJI.match(ch) else "a" if _KANA.match(ch) else "o"
        if out and out[-1][1] == kind:
            out[-1] = (out[-1][0] + ch, kind)
        else:
            out.append((ch, kind))
    return out


def segments(surface: str, reading: str | None) -> list[list[str]] | None:
    """Reparte la lectura sobre el token: [[texto, ruby], …], ruby "" donde no
    hace falta (el okurigana y el resto del kana).

        抱え, カカエ      → [["抱", "かか"], ["え", ""]]
        お茶, オチャ      → [["お", ""], ["茶", "ちゃ"]]
        引き換え, ヒキカエ → [["引", "ひ"], ["き", ""], ["換", "か"], ["え", ""]]

    None si no hay nada que poner: sin kanji (kana, latín, números,
    puntuación) o sin una lectura válida. Si el kana del token no casa con la
    lectura, el ruby va sobre el token entero: mejor una lectura sin recortar
    que ninguna.
    """
    if not has_kanji(surface) or not reading:
        return None
    hira = to_hiragana(reading)
    # Sudachi repite la superficie como lectura de lo que no conoce: unos
    # kanji encima de los mismos kanji no ayudan a nadie
    if has_kanji(hira) or not _KANA.search(hira):
        return None
    runs = _runs(surface)
    whole = [[surface, hira]]
    if any(kind == "o" for _, kind in runs):
        return whole
    # cada grupo de kanji se lleva lo que haya entre los kana que lo rodean;
    # el kana se compara en hiragana (vale también para la katakana)
    pat = "".join("(.+?)" if kind == "k" else "(" + re.escape(to_hiragana(text)) + ")"
                  for text, kind in runs)
    m = re.fullmatch(pat, hira)
    if not m:
        return whole
    return [[text, m.group(i + 1) if kind == "k" else ""]
            for i, (text, kind) in enumerate(runs)]


def ruby_html(text: str, tokens: list[tuple[str, list | None]]) -> str:
    """El texto con <ruby> sobre los kanji, para el campo Frase de Anki.

    `tokens` son (superficie, segmentos) en orden. Cada superficie se busca en
    el texto a partir de la anterior: lo que hay entre medias (espacios, lo
    que el tokenizador se haya saltado) se copia tal cual, así el texto no
    pierde nada aunque los tokens no lo cubran entero.
    """
    out, cur = [], 0
    for surface, segs in tokens:
        idx = text.find(surface, cur) if surface else -1
        if idx < 0:
            continue
        out.append(html.escape(text[cur:idx], quote=False))
        if segs:
            out.append("".join(
                f"<ruby>{html.escape(t, quote=False)}<rt>{html.escape(r, quote=False)}</rt></ruby>"
                if r else html.escape(t, quote=False) for t, r in segs))
        else:
            out.append(html.escape(surface, quote=False))
        cur = idx + len(surface)
    out.append(html.escape(text[cur:], quote=False))
    return "".join(out)
