"""Prototipo: fines de línea más realistas para los subtítulos automáticos.

El VTT automático de YouTube alarga cada cue hasta que empieza el siguiente:
una frase de 3 s que va seguida de 20 s de gritos sin transcribir queda
activa 20 s, y la tarjeta minada se lleva 20 s de audio. El mismo subtítulo
en formato json3 dice cuánto lo muestra el propio reproductor de YouTube
(«última palabra + ~3 s»), y con eso se puede recortar el final.

NO está conectado a nada: es un experimento (ver el informe de la tarea). Solo
acorta, nunca alarga, y solo toca segmentos que casan con un evento json3.
"""
import re

PAD = 0.3              # margen tras el fin estimado: que no corte la última sílaba
MIN_DUR = 1.0          # una línea nunca queda más corta que esto (ni que el VTT)
SLOW_CPS = 3.0          # caracteres/s de un habla lenta: con 3, el recorte llega antes de
                       # la última palabra en el 0.4 % de los eventos con tiempos medidos
MATCH_TOL = 0.06       # el VTT y el json3 redondean distinto: ±60 ms es el mismo cue

_NOT_SPOKEN = re.compile(r"[\s、。，．,.？！?!…「」『』（）()\[\]]")


def json3_events(data: dict) -> list[dict]:
    """Eventos con texto de un json3: [{start, end, offsets}] en segundos.

    Los eventos de solo «\\n» (aAppend) son los saltos de la ventana rodante,
    no texto: fuera. `offsets` son los tOffsetMs por palabra (en s), si el
    reconocedor los dio; muchas pistas traen la frase entera en un solo trozo.
    """
    out = []
    for e in data.get("events") or []:
        segs = e.get("segs") or []
        if not "".join(s.get("utf8", "") for s in segs).strip():
            continue
        if "dDurationMs" not in e or "tStartMs" not in e:
            continue
        start = e["tStartMs"] / 1000
        out.append({"start": start, "end": start + e["dDurationMs"] / 1000,
                    "offsets": [s["tOffsetMs"] / 1000 for s in segs
                                if "tOffsetMs" in s]})
    out.sort(key=lambda x: x["start"])
    return out


def looks_auto(data: dict) -> bool:
    """¿El json3 es de subtítulos automáticos (ASR)?

    Los automáticos llevan la confianza del reconocedor (acAsrConf) en cada
    trozo y los saltos de línea de la ventana rodante (aAppend). Una pista
    hecha a mano no trae ninguna de las dos cosas, y sus tiempos son los que
    eligió quien la hizo: esa no se toca."""
    for e in data.get("events") or []:
        if e.get("aAppend"):
            return True
        if any("acAsrConf" in s for s in e.get("segs") or []):
            return True
    return False


def _spoken_len(text: str) -> int:
    return len(_NOT_SPOKEN.sub("", text or ""))


def fit_ends(segs: list[dict], events: list[dict], *, pad: float = PAD,
             min_dur: float = MIN_DUR, slow_cps: float = SLOW_CPS,
             tol: float = MATCH_TOL) -> list[dict]:
    """Copia de `segs` (ordenados, del VTT ya limpio) con el fin recortado.

    fin = min(fin_vtt, max(fin_json3, inicio + caracteres / slow_cps) + pad)

    - fin_json3 es lo que YouTube muestra la frase. Cuando la pista no trae
      tiempos por palabra vale «inicio + 3 s» sea cual sea la frase, así que
      el suelo por longitud de texto evita cortar una frase larga a medias.
    - Nunca pasa del inicio del segmento siguiente ni queda por debajo de
      min_dur (salvo que el VTT ya fuera más corto).
    - Un segmento sin evento json3 que empiece a la vez se deja como está:
      si las dos pistas no casan, no hay en qué apoyarse.
    """
    import bisect
    starts = [e["start"] for e in events]
    out = []
    for i, s in enumerate(segs):
        s = dict(s)
        out.append(s)
        k = bisect.bisect_left(starts, s["start"] - tol)
        if k >= len(events) or abs(events[k]["start"] - s["start"]) > tol:
            continue
        floor = s["start"] + _spoken_len(s.get("text", "")) / slow_cps
        end = min(s["end"], max(events[k]["end"], floor) + pad)
        end = max(end, min(s["end"], s["start"] + min_dur))
        if i + 1 < len(segs):           # el solape gana al mínimo
            end = max(s["start"], min(end, segs[i + 1]["start"]))
        s["end"] = round(end, 3)
    return out
