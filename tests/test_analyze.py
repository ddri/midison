"""Tests for MIDI analysis: key detection, chord segmentation, Roman numerals."""

from __future__ import annotations

from pathlib import Path

import mido
import pytest

from midison.analyze import NoteEvent, analyze_midi_file, analyze_notes
from midison.cli import parse_progression_string
from midison.midi_writer import GenerationRequest, generate
from midison.suggest import suggest_next_chords
from midison.theory import parse_roman_numeral


def _generate(
    tmp_path: Path,
    progression: str,
    key: str = "C",
    mode: str = "major",
    pattern: str = "block",
    voicing: str = "close",
    voice_lead: bool = False,
    beats: float = 4.0,
) -> Path:
    chords = parse_progression_string(
        progression, default_beats=beats, default_pattern=pattern
    )
    for c in chords:
        c.voicing = voicing
    request = GenerationRequest(
        key_center=key,
        scale_type=mode,
        bpm=100,
        chords=chords,
        voice_lead=voice_lead,
        seed=1,
        filename="roundtrip",
    )
    return generate(request, tmp_path).filepath


def _numerals(progression: str) -> list[str]:
    return [c.numeral for c in parse_progression_string(progression)]


# ---------------------------------------------------------------------------
# Round trips: a progression Midison generates analyses back to itself.
# ---------------------------------------------------------------------------

ROUND_TRIPS = [
    ("ii7 - V7 - Imaj7", "C", "major"),
    ("ii7 - V7 - Imaj7", "F", "major"),
    ("ii7 - V7 - Imaj7", "Bb", "major"),
    ("ii7 - V7 - Imaj7", "E", "major"),
    ("I - V - vi - IV", "C", "major"),
    ("I - V - vi - IV", "G", "major"),
    ("Imaj7 - vi7 - ii7 - V7", "Eb", "major"),
    ("I - V7/V - V7 - I", "C", "major"),
    ("I - V7/vi - vi - IV", "D", "major"),
    ("Imaj7 - iv7 - bVII7 - Imaj7", "C", "major"),
    ("I - bVII - IV - I", "A", "major"),
    ("i7 - iv7 - V7 - i7", "D", "minor"),
    ("i - VI - III - VII", "A", "minor"),
    ("i - iv - V7 - i", "C", "minor"),
    ("Imaj7 - ii7 - iii7 - IVmaj7 - V7 - vi7 - viiø7 - Imaj7", "C", "major"),
    ("I - IV - V7b9 - I", "G", "major"),
    ("Imaj9 - IVmaj9 - ii9 - V13 - Imaj9", "F", "major"),
]


@pytest.mark.parametrize(("progression", "key", "mode"), ROUND_TRIPS)
def test_round_trip_block(tmp_path, progression, key, mode):
    path = _generate(tmp_path, progression, key, mode)
    result = analyze_midi_file(path)
    assert result.key_center == key
    assert result.scale_type == mode
    assert [c.numeral for c in result.chords] == _numerals(progression)


@pytest.mark.parametrize(
    ("pattern", "voicing", "voice_lead"),
    [
        ("block", "close", True),
        ("block", "drop2", True),
        ("block", "spread", False),
        ("strum", "close", False),
        ("arpeggio_up", "close", False),
        ("arpeggio_down", "drop2", True),
        ("charleston", "close", True),
        ("four_on_floor", "close", False),
        ("comp_syncopated", "drop2", False),
    ],
)
def test_round_trip_survives_patterns_and_voicings(
    tmp_path, pattern, voicing, voice_lead
):
    path = _generate(
        tmp_path,
        "Imaj7 - vi7 - ii7 - V7",
        "C",
        pattern=pattern,
        voicing=voicing,
        voice_lead=voice_lead,
    )
    result = analyze_midi_file(path)
    assert result.key_center == "C"
    assert [c.numeral for c in result.chords] == ["Imaj7", "vi7", "ii7", "V7"]


@pytest.mark.parametrize("bass", ["root", "root_fifth", "octave", "walking", "pedal"])
def test_bass_and_melody_parts_do_not_change_the_chords(tmp_path, bass):
    chords = parse_progression_string("Imaj7 - vi7 - ii7 - V7")
    request = GenerationRequest(
        key_center="C",
        scale_type="major",
        bpm=100,
        chords=chords,
        seed=3,
        bass=bass,
        melody=True,
        filename=f"parts_{bass}",
    )
    path = generate(request, tmp_path).filepath
    result = analyze_midi_file(path)
    assert result.key_center == "C"
    assert [c.numeral for c in result.chords] == ["Imaj7", "vi7", "ii7", "V7"]
    assert any("single-line" in w for w in result.warnings)


def test_files_of_only_single_lines_are_still_analysed():
    # A bass line alone: no polyphonic part to prefer, so every note counts.
    notes = [
        NoteEvent(pitch=p, start=float(i), end=i + 1.0, part=1)
        for i, p in enumerate((36, 40, 43, 40))
    ]
    result = analyze_notes(notes)
    assert [c.numeral for c in result.chords] == ["I"]


def test_ii_v_i_progression_string(tmp_path):
    path = _generate(tmp_path, "ii7 - V7 - Imaj7")
    result = analyze_midi_file(path)
    assert result.progression == "ii7 - V7 - Imaj7"


def test_timing_is_reported_in_beats(tmp_path):
    path = _generate(tmp_path, "ii7:2 - V7:2 - Imaj7:4")
    result = analyze_midi_file(path)
    assert [(c.start_beat, c.duration_beats) for c in result.chords] == [
        (0.0, 2.0),
        (2.0, 2.0),
        (4.0, 4.0),
    ]
    assert result.bpm == pytest.approx(100, abs=0.5)


def test_off_grid_block_changes_are_found(tmp_path):
    path = _generate(tmp_path, "ii7:1.5 - V7:2.5 - Imaj7:4")
    result = analyze_midi_file(path)
    assert [c.numeral for c in result.chords] == ["ii7", "V7", "Imaj7"]
    assert [c.duration_beats for c in result.chords] == [1.5, 2.5, 4.0]


def test_repeated_chord_merges_into_one_entry(tmp_path):
    path = _generate(tmp_path, "Imaj7:4 - Imaj7:4 - V7:4")
    result = analyze_midi_file(path)
    assert [c.numeral for c in result.chords] == ["Imaj7", "V7"]
    assert result.chords[0].duration_beats == 8.0


def test_chord_names_are_lead_sheet_symbols(tmp_path):
    path = _generate(tmp_path, "ii7 - V7 - Imaj7 - viiø7", "Bb")
    result = analyze_midi_file(path)
    assert [c.chord_name for c in result.chords] == ["Cm7", "F7", "Bbmaj7", "Am7b5"]


def test_inversions_are_reported_and_valid_for_generation(tmp_path):
    path = _generate(tmp_path, "I - V6 - vi - IV64")
    result = analyze_midi_file(path)
    assert [c.numeral for c in result.chords] == ["I", "V", "vi", "IV"]
    assert [c.inversion for c in result.chords] == [0, 1, 0, 2]
    assert [c.bass for c in result.chords] == ["C", "B", "A", "C"]
    chords = result.to_dict()["chords"]
    assert chords[1]["inversion"] == 1


def test_output_feeds_suggest_next_chord(tmp_path):
    path = _generate(tmp_path, "ii7 - V7", "G")
    result = analyze_midi_file(path, key_center="G", scale_type="major")
    suggestions = suggest_next_chords(
        result.progression, key_center=result.key_center, scale_type=result.scale_type
    )
    assert any(s.numeral == "Imaj7" for s in suggestions)


def test_every_numeral_parses():
    notes = [NoteEvent(pitch=p, start=0.0, end=4.0) for p in (60, 64, 67, 70)] + [
        NoteEvent(pitch=p, start=4.0, end=8.0) for p in (65, 69, 72)
    ]
    result = analyze_notes(notes)
    for chord in result.chords:
        parse_roman_numeral(chord.numeral)


def test_key_can_be_forced():
    # A C major triad analysed in G major is IV.
    notes = [NoteEvent(pitch=p, start=0.0, end=4.0) for p in (60, 64, 67)]
    result = analyze_notes(notes, key_center="G", scale_type="major")
    assert result.key_center == "G"
    assert [c.numeral for c in result.chords] == ["IV"]


def test_forced_mode_other_than_major_minor():
    # D dorian: Dm7 - G7 is i7 - IV7.
    notes = [NoteEvent(pitch=p, start=0.0, end=4.0) for p in (62, 65, 69, 72)] + [
        NoteEvent(pitch=p, start=4.0, end=8.0) for p in (55, 59, 62, 65)
    ]
    result = analyze_notes(notes, key_center="D", scale_type="dorian")
    assert [c.numeral for c in result.chords] == ["i7", "IV7"]


def test_alternative_keys_are_ranked(tmp_path):
    path = _generate(tmp_path, "I - IV - V7 - I", "F")
    result = analyze_midi_file(path)
    payload = result.to_dict()
    assert payload["key_center"] == "F"
    assert 0.0 <= payload["key_confidence"] <= 1.0
    assert payload["alternative_keys"]
    assert all(
        {"key_center", "scale_type", "score"} <= set(k)
        for k in payload["alternative_keys"]
    )


def test_to_dict_chords_are_valid_generate_input(tmp_path):
    import jsonschema

    from midison.mcp_server import GENERATE_MIDI_PROGRESSION_SCHEMA

    path = _generate(tmp_path, "ii7 - V7 - Imaj7")
    payload = analyze_midi_file(path).to_dict()
    jsonschema.validate(
        {
            "key_center": payload["key_center"],
            "scale_type": payload["scale_type"],
            "bpm": 100,
            "chords": payload["chords"],
        },
        GENERATE_MIDI_PROGRESSION_SCHEMA,
    )


def test_drum_channel_is_ignored(tmp_path):
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    # C major triad on channel 0, a kick drum on channel 9 at the same time.
    for p in (60, 64, 67):
        track.append(mido.Message("note_on", note=p, velocity=80, time=0))
    track.append(mido.Message("note_on", channel=9, note=36, velocity=100, time=0))
    track.append(mido.Message("note_off", channel=9, note=36, velocity=0, time=240))
    for i, p in enumerate((60, 64, 67)):
        track.append(
            mido.Message("note_off", note=p, velocity=0, time=1680 if i == 0 else 0)
        )
    path = tmp_path / "drums.mid"
    mid.save(path)
    result = analyze_midi_file(path)
    assert [c.numeral for c in result.chords] == ["I"]


def test_empty_file_raises(tmp_path):
    mid = mido.MidiFile(ticks_per_beat=480)
    mid.tracks.append(mido.MidiTrack())
    path = tmp_path / "empty.mid"
    mid.save(path)
    with pytest.raises(ValueError, match="no notes"):
        analyze_midi_file(path)


def test_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        analyze_midi_file(tmp_path / "nope.mid")
