"""Tests for named reharmonization techniques."""

from __future__ import annotations

import jsonschema
import pytest

from midison.mcp_server import GENERATE_MIDI_PROGRESSION_SCHEMA
from midison.midi_writer import ChordSpec, GenerationRequest, generate
from midison.reharmonize import TECHNIQUES, reharmonize
from midison.theory import build_chord, parse_pitch_class, parse_roman_numeral


def _by_technique(results):
    return {r.technique: r for r in results}


def _numerals(r) -> list[str]:
    return [c["numeral"] for c in r.chords]


def _total(r) -> float:
    return sum(c["duration_beats"] for c in r.chords)


def _roots(r, key="C", mode="major") -> list[int]:
    key_pc = parse_pitch_class(key)
    return [
        build_chord(parse_roman_numeral(c["numeral"]), key_pc, mode).root_pc
        for c in r.chords
    ]


def test_techniques_listed():
    assert set(TECHNIQUES) == {
        "tritone_sub",
        "backdoor",
        "ii_v_insertion",
        "modal_interchange",
        "secondary_dominants",
        "coltrane",
    }


def test_tritone_sub_on_ii_v_i():
    r = _by_technique(reharmonize("ii7 - V7 - Imaj7", "C"))["tritone_sub"]
    assert _numerals(r) == ["ii7", "bII7", "Imaj7"]
    assert r.explanation
    assert r.changed == [1]


def test_tritone_sub_on_secondary_dominant():
    r = _by_technique(reharmonize("I - V7/V - V7 - I", "C"))["tritone_sub"]
    # D7 -> Ab7, G7 -> Db7
    assert _numerals(r) == ["I", "bVI7", "bII7", "I"]


def test_backdoor_replaces_ii_v():
    r = _by_technique(reharmonize("ii7 - V7 - Imaj7", "C"))["backdoor"]
    assert _numerals(r) == ["iv7", "bVII7", "Imaj7"]


def test_backdoor_splits_lone_dominant():
    r = _by_technique(reharmonize("IVmaj7 - V7 - Imaj7", "C"))["backdoor"]
    assert _numerals(r) == ["IVmaj7", "iv7", "bVII7", "Imaj7"]
    assert _total(r) == 12


def test_ii_v_insertion_before_targets():
    r = _by_technique(reharmonize("I - vi - IV - V", "C"))["ii_v_insertion"]
    # I -> (Bm7b5 E7) -> vi ; vi -> (Gm7 C7) -> IV ; IV -> (Am7 D7) -> V
    assert _numerals(r) == [
        "I",
        "viiø7",
        "V7/vi",
        "vi",
        "v7",
        "V7/IV",
        "IV",
        "vi7",
        "V7/V",
        "V",
    ]
    assert _total(r) == 16


def test_secondary_dominants_convert_fifth_motion():
    r = _by_technique(reharmonize("I - vi - ii - V", "C"))["secondary_dominants"]
    # vi falls a fifth to ii: Am -> A7 ; ii falls a fifth to V: Dm -> D7.
    # I does not, so its back half becomes E7, the dominant of vi.
    assert _numerals(r) == ["I", "V7/vi", "V7/ii", "V7/V", "V"]
    assert _total(r) == 16


def test_secondary_dominants_insert_when_no_fifth_motion():
    r = _by_technique(reharmonize("I - IV", "C"))["secondary_dominants"]
    assert _numerals(r) == ["I", "V7/IV", "IV"]
    assert _total(r) == 8


def test_modal_interchange_in_major():
    r = _by_technique(reharmonize("Imaj7 - vi7 - IVmaj7 - V7", "C"))[
        "modal_interchange"
    ]
    assert _numerals(r) == ["Imaj7", "bVImaj7", "iv7", "V7"]


def test_modal_interchange_in_minor_borrows_dorian_iv_and_major_v():
    r = _by_technique(reharmonize("i7 - iv7 - v7 - i7", "A", "minor"))[
        "modal_interchange"
    ]
    assert _numerals(r) == ["i7", "IV7", "V7", "i7"]


def test_coltrane_cycle_on_ii_v_i():
    r = _by_technique(reharmonize("ii7 - V7 - Imaj7", "C"))["coltrane"]
    # Dm7 Eb7 Abmaj7 B7 Emaj7 G7 Cmaj7: tonal centres a major third apart.
    assert _roots(r) == [2, 3, 8, 11, 4, 7, 0]
    assert _total(r) == 12
    assert r.chords[-1]["numeral"] == "Imaj7"


def test_durations_preserved_except_where_documented():
    for r in reharmonize("Imaj7 - vi7 - ii7 - V7 - Imaj7", "F"):
        assert _total(r) == 20, r.technique


def test_only_applicable_techniques_returned():
    results = reharmonize("I", "C")
    assert results == []


def test_techniques_filter():
    results = reharmonize("ii7 - V7 - Imaj7", "C", techniques=["tritone_sub"])
    assert [r.technique for r in results] == ["tritone_sub"]


def test_unknown_technique_raises():
    with pytest.raises(ValueError, match="Unknown technique"):
        reharmonize("ii7 - V7 - Imaj7", "C", techniques=["nope"])


def test_durations_from_input_are_respected():
    r = _by_technique(reharmonize("ii7:2 - V7:2 - Imaj7:4", "C"))["tritone_sub"]
    assert [c["duration_beats"] for c in r.chords] == [2.0, 2.0, 4.0]
    assert r.progression == "ii7:2 - bII7:2 - Imaj7:4"


@pytest.mark.parametrize(
    ("progression", "key", "mode"),
    [
        ("ii7 - V7 - Imaj7", "C", "major"),
        ("I - V - vi - IV", "G", "major"),
        ("Imaj7 - vi7 - ii7 - V7", "Eb", "major"),
        ("i7 - iv7 - V7 - i7", "D", "minor"),
        ("I - V7/V - V7 - I", "Bb", "major"),
        ("i - VI - III - VII", "E", "minor"),
    ],
)
def test_every_output_is_valid_generate_input(tmp_path, progression, key, mode):
    results = reharmonize(progression, key, mode)
    assert results
    for r in results:
        assert r.explanation and "\n" not in r.explanation
        jsonschema.validate(
            {"key_center": key, "scale_type": mode, "bpm": 90, "chords": r.chords},
            GENERATE_MIDI_PROGRESSION_SCHEMA,
        )
        request = GenerationRequest(
            key_center=key,
            scale_type=mode,
            bpm=90,
            chords=[ChordSpec(**c) for c in r.chords],
            filename=f"reharm_{r.technique}",
        )
        generate(request, tmp_path)


def test_chord_names_accompany_numerals():
    r = _by_technique(reharmonize("ii7 - V7 - Imaj7", "C"))["tritone_sub"]
    assert r.chord_names == ["Dm7", "Db7", "Cmaj7"]


def test_cli_technique_choices_match():
    from midison.cli import REHARMONIZE_TECHNIQUES

    assert REHARMONIZE_TECHNIQUES == TECHNIQUES
