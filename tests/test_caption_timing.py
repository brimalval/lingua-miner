"""Prototipo de recorte de fines con json3 (app/caption_timing.py, sin conectar)."""
from app.caption_timing import fit_ends, json3_events, looks_auto

# json3 automático real, recortado (AOb4eVb1kPk): la frase de 31.72 s se
# muestra 3 s, pero en el VTT dura hasta 51.229 s
AUTO = {"events": [
    {"tStartMs": 0, "dDurationMs": 1631023, "id": 1, "wpWinPosId": 1},
    {"tStartMs": 21480, "dDurationMs": 3000, "wWinId": 1,
     "segs": [{"utf8": "やばいやばい", "acAsrConf": 0}]},
    {"tStartMs": 31710, "wWinId": 1, "aAppend": 1, "segs": [{"utf8": "\n"}]},
    {"tStartMs": 31720, "dDurationMs": 3000, "wWinId": 1,
     "segs": [{"utf8": "終わった終わった通報された爆弾えてるみたいじゃねえか",
               "acAsrConf": 0}]},
    {"tStartMs": 51229, "wWinId": 1, "aAppend": 1, "segs": [{"utf8": "\n"}]},
    {"tStartMs": 51239, "dDurationMs": 2020, "wWinId": 1,
     "segs": [{"utf8": "皆", "acAsrConf": 0},
              {"utf8": "さん", "tOffsetMs": 281, "acAsrConf": 0}]},
]}

MANUAL = {"events": [
    {"tStartMs": 680, "dDurationMs": 9560, "segs": [{"utf8": "こんにちは。"}]},
]}


def _segs():
    return [
        {"start": 21.48, "end": 31.71, "text": "やばいやばい"},
        {"start": 31.72, "end": 51.229, "text": "終わった終わった通報された爆弾えてるみたいじゃねえか"},
        {"start": 51.239, "end": 52.39, "text": "皆さん"},
    ]


def test_json3_events_skips_window_and_line_breaks():
    evs = json3_events(AUTO)
    assert [e["start"] for e in evs] == [21.48, 31.72, 51.239]
    assert evs[1]["end"] == 34.72 and evs[1]["offsets"] == []
    assert evs[2]["offsets"] == [0.281]


def test_looks_auto_tells_asr_from_manual():
    assert looks_auto(AUTO)
    assert not looks_auto(MANUAL)
    assert not looks_auto({})


def test_fit_ends_shortens_stretched_cue_with_text_floor():
    out = fit_ends(_segs(), json3_events(AUTO))
    # 26 caracteres a 3/s = 8.7 s > los 3 s del json3: manda el suelo
    assert out[1]["start"] == 31.72
    assert out[1]["end"] == round(31.72 + 26 / 3 + 0.3, 3)
    # «やばいやばい»: 6 caracteres → 2 s; el json3 (3 s) es más largo
    assert out[0]["end"] == round(21.48 + 3.0 + 0.3, 3)


def test_fit_ends_never_lengthens_nor_mutates():
    segs = _segs()
    out = fit_ends(segs, json3_events(AUTO))
    assert segs[1]["end"] == 51.229                       # el original, intacto
    assert all(o["end"] <= s["end"] for o, s in zip(out, segs, strict=True))
    assert out[2]["end"] == 52.39                         # el VTT ya era corto


def test_fit_ends_leaves_unmatched_segments_alone():
    segs = [{"start": 10.0, "end": 30.0, "text": "ずれた"}]
    assert fit_ends(segs, json3_events(AUTO)) == segs
    assert fit_ends(segs, []) == segs


def test_fit_ends_keeps_minimum_but_never_overlaps_next():
    evs = [{"start": 0.0, "end": 0.2, "offsets": []},
           {"start": 5.0, "end": 5.2, "offsets": []},
           {"start": 5.5, "end": 9.0, "offsets": []}]
    segs = [{"start": 0.0, "end": 4.0, "text": "あ"},
            {"start": 5.0, "end": 5.6, "text": "い"},     # solapa al siguiente
            {"start": 5.5, "end": 9.0, "text": "う"}]
    out = fit_ends(segs, evs)
    assert out[0]["end"] == 1.0                   # mínimo de 1 s, no 0.2 + pad
    assert out[1]["end"] == 5.5                   # el mínimo no pisa la siguiente
    assert out[2]["end"] == 9.0


def test_fit_ends_tolerates_rounding_between_vtt_and_json3():
    evs = [{"start": 31.75, "end": 34.75, "offsets": []}]
    segs = [{"start": 31.72, "end": 51.0, "text": "あいう"}]
    assert fit_ends(segs, evs)[0]["end"] == 35.05
