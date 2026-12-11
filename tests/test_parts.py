"""
Bass and melody parts that follow the resolved chords.

The parts are derived from events.resolve_chords, so the .mid writer and the
live outputs render the same notes. These tests pin the musical rules; the
file/live parity lives in test_events_parity.py.
"""

from __future__ import annotations

import hashlib
import itertools

import mido
import pytest

from midison.events import resolve_chords, resolve_progression_notes
from midison.midi_writer import ChordSpec, GenerationRequest, HumanizeSpec, generate
from midison.parts import BASS_STYLES, resolve_parts
from midison.theory import scale_pitch_classes


def _request(numerals, beats=4, **kw) -> GenerationRequest:
    chords = [
        ChordSpec(n, b)
        for n, b in ((n, beats) if isinstance(n, str) else n for n in numerals)
    ]
    kw.setdefault("seed", 1)
    return GenerationRequest(
        key_center=kw.pop("key_center", "C"),
        scale_type=kw.pop("scale_type", "major"),
        bpm=120,
        chords=chords,
        **kw,
    )


def _part(request, name):
    parts = {p.name: p for p in resolve_progression_notes(request).parts}
    return parts[name]


def _notes_in_chord(notes, start, duration):
    return [n for n in notes if start <= n.start_beat < start + duration]


# ---------------------------------------------------------------------------
# Off by default
# ---------------------------------------------------------------------------


def test_no_parts_by_default():
    assert resolve_progression_notes(_request(["I", "IV"])).parts == []


# Hashes of these two seeded files taken from the code before parts existed.
# README promises reproducible bytes per seed, so they must never move while
# bass and melody are off.
GOLDEN = {
    "plain": (
        _request(["ii7", "V7", ("Imaj7", 8)], seed=7, filename="g"),
        "5ae3475df5c5b33cf8c04cbe0b92da75cd3b631743dcbe30dadb3401bfec4040",
    ),
    "humanized": (
        GenerationRequest(
            key_center="Eb",
            scale_type="minor",
            bpm=92,
            chords=[
                ChordSpec("i7", 4, pattern="charleston"),
                ChordSpec("iv7", 2, pattern="strum"),
                ChordSpec("V7b9", 2, pattern="arpeggio_up"),
                ChordSpec("IV/1", 4),
            ],
            seed=42,
            voice_lead=True,
            humanize=HumanizeSpec(12, 8, 90),
            filename="g",
        ),
        "3226a234a341e0cc0595ff8fe70a66be847357217d27f2777216db4791898381",
    ),
}


@pytest.mark.parametrize("case", sorted(GOLDEN))
def test_seeded_bytes_unchanged_when_parts_off(tmp_path, case):
    request, digest = GOLDEN[case]
    path = generate(request, tmp_path).filepath
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest


def test_chord_track_bytes_unchanged_when_parts_on(tmp_path):
    base = GOLDEN["humanized"][0]
    plain = generate(base, tmp_path / "a").filepath
    request = GenerationRequest(**{**base.__dict__, "bass": "walking", "melody": True})
    with_parts = generate(request, tmp_path / "b").filepath
    a, b = mido.MidiFile(plain), mido.MidiFile(with_parts)
    assert len(b.tracks) == 3
    assert list(a.tracks[0]) == list(b.tracks[0])


def test_unknown_bass_style_raises():
    request = _request(["I"], bass="slap")
    with pytest.raises(ValueError, match="bass"):
        resolve_parts(request, resolve_chords(request))


def test_bass_styles_listed():
    assert set(BASS_STYLES) == {"root", "root_fifth", "octave", "walking", "pedal"}


# ---------------------------------------------------------------------------
# Bass
# ---------------------------------------------------------------------------


def test_root_bass_plays_each_chord_root_per_bar_on_channel_two():
    request = _request(["ii7", "V7", ("Imaj7", 8)], bass="root")
    bass = _part(request, "bass")
    assert bass.channel == 1
    assert [(n.pitch % 12, n.start_beat, n.duration_beats) for n in bass.notes] == [
        (2, 0.0, 4.0),
        (7, 4.0, 4.0),
        (0, 8.0, 4.0),
        (0, 12.0, 4.0),
    ]


def test_bass_sits_below_the_chords():
    request = _request(["ii7", "V7", "Imaj7", "vi7"], bass="root")
    resolved = resolve_progression_notes(request)
    lowest_chord = min(n.pitch for n in resolved.notes)
    bass = _part(request, "bass")
    assert max(n.pitch for n in bass.notes) < lowest_chord


@pytest.mark.parametrize(
    ("numeral", "bass_pc"),
    [
        ("I/3", 4),  # slash to the third
        ("IV/1", 0),  # pedal-style slash: F over C
        ("V/B", 11),  # letter bass
        ("I6", 4),  # figured first inversion
        ("V64", 2),  # cadential six-four: D in the bass
    ],
)
def test_bass_respects_slash_and_figured_bass(numeral, bass_pc):
    bass = _part(_request([numeral], bass="root"), "bass")
    assert {n.pitch % 12 for n in bass.notes} == {bass_pc}


def test_explicit_inversion_moves_the_bass_but_voice_leading_does_not():
    explicit = _request(["I"], bass="root")
    explicit.chords[0].inversion = 1
    assert {n.pitch % 12 for n in _part(explicit, "bass").notes} == {4}

    led = _request(["I", "IV", "V", "I"], bass="root", voice_lead=True)
    roots = [n.pitch % 12 for n in _part(led, "bass").notes]
    assert roots == [0, 5, 7, 0]


def test_root_fifth_alternates_on_beats_one_and_three():
    bass = _part(_request(["I", "V"], bass="root_fifth"), "bass")
    assert [(n.pitch % 12, n.start_beat) for n in bass.notes] == [
        (0, 0.0),
        (7, 2.0),
        (7, 4.0),
        (2, 6.0),
    ]


def test_root_fifth_over_slash_bass_alternates_with_the_chord_root():
    # F/C: the fifth of F is the bass note already, so swing to F instead.
    bass = _part(_request(["IV/1"], bass="root_fifth"), "bass")
    assert [n.pitch % 12 for n in bass.notes] == [0, 5]


def test_octave_bass_alternates_eighths_an_octave_apart():
    bass = _part(_request(["vi"], bass="octave"), "bass")
    assert len(bass.notes) == 8
    assert all(n.duration_beats == 0.5 for n in bass.notes)
    pitches = [n.pitch for n in bass.notes]
    assert pitches[0] % 12 == 9
    assert all(b - a == 12 for a, b in zip(pitches[::2], pitches[1::2], strict=True))


def test_pedal_holds_the_tonic_one_note_per_bar():
    bass = _part(_request(["I", "IV", "V", "IV"], bass="pedal", key_center="D"), "bass")
    assert [(n.pitch % 12, n.start_beat) for n in bass.notes] == [
        (2, 0.0),
        (2, 4.0),
        (2, 8.0),
        (2, 12.0),
    ]


WALK = ["ii7", "V7", "Imaj7", "vi7", "ii7", "V7", "iii7", "VI7", "ii7", "V7", "I6"]


@pytest.mark.parametrize("seed", range(12))
def test_walking_bass_lands_on_the_bass_note_and_approaches_the_next(seed):
    request = _request(WALK, bass="walking", seed=seed)
    resolved = resolve_chords(request)
    notes = _part(request, "bass").notes
    assert len(notes) == 4 * len(WALK)  # one note per beat
    for i, vc in enumerate(resolved.chords):
        segment = _notes_in_chord(notes, vc.start_beat, vc.spec.duration_beats)
        assert segment[0].pitch % 12 == vc.bass_pc  # strong beat = bass note
        nxt = resolved.chords[(i + 1) % len(resolved.chords)]
        if i + 1 < len(resolved.chords):
            following = _notes_in_chord(notes, nxt.start_beat, nxt.spec.duration_beats)[
                0
            ].pitch
            approach = abs(segment[-1].pitch - following)
            # chromatic, scale step, or dominant (fifth above/below)
            assert approach in (1, 2, 5, 7), (seed, i, segment, following)


@pytest.mark.parametrize("seed", range(12))
def test_walking_bass_stays_in_range_and_moves_smoothly(seed):
    notes = _part(_request(WALK, bass="walking", seed=seed), "bass").notes
    pitches = [n.pitch for n in notes]
    assert 26 <= min(pitches) and max(pitches) <= 55
    leaps = [abs(b - a) for a, b in itertools.pairwise(pitches)]
    assert max(leaps) <= 9
    # A walk keeps moving: no note repeated on consecutive beats.
    assert 0 not in leaps


def test_walking_bass_is_seeded():
    a = _part(_request(WALK, bass="walking", seed=3), "bass").notes
    b = _part(_request(WALK, bass="walking", seed=3), "bass").notes
    assert a == b
    others = {
        tuple(
            n.pitch for n in _part(_request(WALK, bass="walking", seed=s), "bass").notes
        )
        for s in range(8)
    }
    assert len(others) > 1


def test_walking_bass_handles_short_and_long_chords():
    request = _request([("ii7", 2), ("V7", 2), ("I", 8), ("V", 1)], bass="walking")
    notes = _part(request, "bass").notes
    assert [n.start_beat for n in notes] == [float(b) for b in range(13)]


def test_bass_obeys_max_octave():
    for style in BASS_STYLES:
        request = _request(WALK, bass=style, max_octave=0)
        ceiling = 12 * (0 + 3)  # first MIDI note of Ableton octave 1
        assert all(n.pitch < ceiling for n in _part(request, "bass").notes), style


def test_bass_humanize_is_seeded_and_varies():
    hum = HumanizeSpec(velocity_range=15, base_velocity=90)
    a = _part(_request(WALK, bass="walking", humanize=hum, seed=5), "bass").notes
    b = _part(_request(WALK, bass="walking", humanize=hum, seed=5), "bass").notes
    assert [n.velocity for n in a] == [n.velocity for n in b]
    assert len({n.velocity for n in a}) > 3
    assert all(60 <= n.velocity <= 105 for n in a)  # weak beats sit at 0.9


def test_bass_does_not_disturb_chord_humanize():
    hum = HumanizeSpec(velocity_range=15)
    plain = resolve_progression_notes(_request(WALK, humanize=hum)).notes
    with_bass = resolve_progression_notes(
        _request(WALK, humanize=hum, bass="walking", melody=True)
    ).notes
    assert plain == with_bass


# ---------------------------------------------------------------------------
# Melody
# ---------------------------------------------------------------------------

MELODY = ["I", "vi", "IV", "V", "ii7", "V7", ("Imaj7", 8)]


@pytest.mark.parametrize("seed", range(10))
def test_melody_puts_chord_tones_on_strong_beats(seed):
    request = _request(MELODY, melody=True, seed=seed)
    resolved = resolve_chords(request)
    melody = _part(request, "melody")
    assert melody.channel == 2
    for n in melody.notes:
        if n.start_beat % 2 == 0:  # beats 1 and 3 in 4/4
            vc = next(
                c
                for c in resolved.chords
                if c.start_beat <= n.start_beat < c.start_beat + c.spec.duration_beats
            )
            assert n.pitch % 12 in vc.chord_pcs, (seed, n)


@pytest.mark.parametrize("seed", range(10))
def test_melody_is_a_singable_monophonic_line(seed):
    request = _request(MELODY, melody=True, seed=seed)
    notes = _part(request, "melody").notes
    scale = set(scale_pitch_classes(0, "major"))
    assert notes[0].start_beat == 0.0
    for a, b in itertools.pairwise(notes):
        assert a.start_beat + a.duration_beats <= b.start_beat + 1e-9  # no overlap
        assert abs(b.pitch - a.pitch) <= 9
    assert all(n.pitch % 12 in scale for n in notes)
    total = sum(n.duration_beats for n in notes)
    assert total == pytest.approx(resolve_chords(request).total_beats)


def test_melody_sits_above_the_chords_by_default():
    request = _request(MELODY, melody=True)
    resolved = resolve_progression_notes(request)
    melody = _part(request, "melody")
    assert min(n.pitch for n in melody.notes) >= 64
    assert max(n.pitch for n in melody.notes) <= 91
    assert sum(n.pitch for n in melody.notes) / len(melody.notes) > max(
        n.pitch for n in resolved.notes
    )


def test_melody_passing_tones_move_by_step():
    # Weak-beat notes that change pitch should be scale steps from the
    # previous note (passing or neighbour tones), not leaps.
    for seed in range(10):
        notes = _part(_request(MELODY, melody=True, seed=seed), "melody").notes
        for a, b in itertools.pairwise(notes):
            if b.start_beat % 2 == 1:
                assert abs(b.pitch - a.pitch) <= 2, (seed, a, b)


def test_melody_is_seeded():
    a = _part(_request(MELODY, melody=True, seed=11), "melody").notes
    assert a == _part(_request(MELODY, melody=True, seed=11), "melody").notes
    variants = {
        tuple(
            n.pitch
            for n in _part(_request(MELODY, melody=True, seed=s), "melody").notes
        )
        for s in range(8)
    }
    assert len(variants) > 1


def test_melody_obeys_max_octave():
    notes = _part(_request(MELODY, melody=True, max_octave=3), "melody").notes
    assert max(n.pitch for n in notes) < 12 * (3 + 3)


def test_melody_in_three_four_uses_the_downbeat():
    request = _request(["i", "iv", "V", "i"], beats=3, melody=True, scale_type="minor")
    request.time_signature = "3/4"
    resolved = resolve_chords(request)
    for vc, n in zip(
        resolved.chords,
        [n for n in _part(request, "melody").notes if n.start_beat % 3 == 0],
    ):
        assert n.pitch % 12 in vc.chord_pcs


# ---------------------------------------------------------------------------
# File output
# ---------------------------------------------------------------------------


def _track_notes(track):
    tick, on, out = 0, {}, []
    for msg in track:
        tick += msg.time
        if msg.type == "note_on" and msg.velocity > 0:
            on[(msg.channel, msg.note)] = (tick, msg.velocity)
        elif msg.type in ("note_off", "note_on"):
            start, vel = on.pop((msg.channel, msg.note))
            out.append((msg.channel, msg.note, start, tick, vel))
    return sorted(out, key=lambda e: (e[2], e[1]))


def test_file_gets_named_bass_and_melody_tracks(tmp_path):
    request = _request(["ii7", "V7", ("Imaj7", 8)], bass="walking", melody=True)
    result = generate(request, tmp_path)
    mid = mido.MidiFile(result.filepath)
    assert len(mid.tracks) == 3
    names = [
        next((m.name for m in t if m.type == "track_name"), None) for t in mid.tracks
    ]
    assert names[1:] == ["Bass", "Melody"]
    assert {c for c, *_ in _track_notes(mid.tracks[1])} == {1}
    assert {c for c, *_ in _track_notes(mid.tracks[2])} == {2}
    assert [p["name"] for p in result.parts] == ["bass", "melody"]


def test_parts_as_separate_files(tmp_path):
    base = _request(["ii7", "V7", ("Imaj7", 8)], filename="sketch")
    plain = generate(base, tmp_path / "plain").filepath.read_bytes()

    request = _request(
        ["ii7", "V7", ("Imaj7", 8)],
        filename="sketch",
        bass="root_fifth",
        melody=True,
        parts_output="files",
    )
    result = generate(request, tmp_path / "split")
    assert result.filepath.read_bytes() == plain
    bass_file = tmp_path / "split" / "sketch_bass.mid"
    melody_file = tmp_path / "split" / "sketch_melody.mid"
    assert [p["file"] for p in result.parts] == [str(bass_file), str(melody_file)]
    for f in (bass_file, melody_file):
        mid = mido.MidiFile(f)
        assert len(mid.tracks) == 1
        types = [m.type for m in mid.tracks[0]]
        assert "set_tempo" in types and "note_on" in types


def test_invalid_parts_output_raises(tmp_path):
    request = _request(["I"], bass="root", parts_output="stems")
    with pytest.raises(ValueError, match="parts_output"):
        generate(request, tmp_path)


def test_sidecar_lists_the_parts(tmp_path):
    request = _request(["ii7", "V7", ("Imaj7", 8)], bass="walking", melody=True)
    text = generate(request, tmp_path).sidecar_path.read_text()
    assert "## Parts" in text
    assert "Bass" in text and "walking" in text
    assert "Melody" in text
    assert "channel 2" in text and "channel 3" in text


def test_sidecar_has_no_parts_section_when_off(tmp_path):
    text = generate(_request(["I"]), tmp_path).sidecar_path.read_text()
    assert "## Parts" not in text


def test_file_humanize_timing_applies_to_parts(tmp_path):
    request = _request(
        WALK, bass="walking", humanize=HumanizeSpec(timing_ms=10), seed=9
    )
    mid = mido.MidiFile(generate(request, tmp_path).filepath)
    starts = [s for *_, s, _e, _v in _track_notes(mid.tracks[1])]
    assert any(s % 480 for s in starts)  # some notes pushed off the grid


# ---------------------------------------------------------------------------
# Live outputs, MCP and CLI
# ---------------------------------------------------------------------------


def test_stream_sends_each_part_on_its_channel():
    from unittest.mock import MagicMock, patch

    from midison.stream import stream_progression

    port = MagicMock()
    request = _request(["I"], beats=0.5, bass="root", melody=True)
    request.bpm = 6000
    with patch("midison.stream.open_midi_output", return_value=port):
        stream_progression(request, port_name="Mock")
    on_channels = {
        c.args[0].channel
        for c in port.send.call_args_list
        if c.args[0].type == "note_on"
    }
    assert on_channels == {0, 1, 2}
    panic_channels = {
        c.args[0].channel
        for c in port.send.call_args_list
        if c.args[0].type == "control_change"
    }
    assert panic_channels == {0, 1, 2}


def test_ableton_injects_parts_only_onto_tracks_it_was_given():
    from unittest.mock import MagicMock, patch

    from midison.ableton import AbletonClient

    udp = MagicMock()
    request = _request(["ii7", "V7"], bass="walking", melody=True)
    with patch("pythonosc.udp_client.SimpleUDPClient", return_value=udp):
        res = AbletonClient().inject_progression(
            request, track_index=0, clip_index=1, fire=False, part_tracks={"bass": 4}
        )
    created = [
        c.args[1][:2]
        for c in udp.send_message.call_args_list
        if c.args[0] == "/live/clip_slot/create_clip"
    ]
    assert created == [[0, 1], [4, 1]] or created == [(0, 1), (4, 1)]
    assert res["parts"] == {"bass": 4}
    assert res["parts_not_injected"] == ["melody"]
    bass_notes = [
        c
        for c in udp.send_message.call_args_list
        if c.args[0] == "/live/clip/add/notes" and c.args[1][0] == 4
    ]
    assert len(bass_notes) == 8  # walking: a note per beat


def test_mcp_schema_offers_parts():
    from midison import mcp_server

    props = mcp_server.GENERATE_MIDI_PROGRESSION_SCHEMA["properties"]
    assert props["bass"]["enum"] == list(BASS_STYLES)
    assert props["melody"]["type"] == "boolean"
    assert props["parts_output"]["enum"] == ["tracks", "files"]
    for schema in (
        mcp_server.SEND_TO_ABLETON_SCHEMA,
        mcp_server.STREAM_TO_MIDI_PORT_SCHEMA,
    ):
        assert "bass" in schema["properties"] and "melody" in schema["properties"]
    ableton = mcp_server.SEND_TO_ABLETON_SCHEMA["properties"]
    assert ableton["bass_track_index"]["type"] == "integer"
    assert ableton["melody_track_index"]["type"] == "integer"


def test_mcp_generate_returns_parts(tmp_path, monkeypatch):
    from midison import config, mcp_server

    monkeypatch.setattr(config, "get_output_directory", lambda: tmp_path)
    result = mcp_server.handle_generate_midi_progression(
        {
            "key_center": "F",
            "scale_type": "major",
            "bpm": 140,
            "seed": 4,
            "bass": "walking",
            "melody": True,
            "chords": [
                {"numeral": "ii7", "duration_beats": 4},
                {"numeral": "V7", "duration_beats": 4},
                {"numeral": "Imaj7", "duration_beats": 8},
            ],
        }
    )
    assert [p["name"] for p in result["parts"]] == ["bass", "melody"]
    assert result["parts"][0]["style"] == "walking"
    assert len(mido.MidiFile(result["filepath"]).tracks) == 3


def test_mcp_rejects_unknown_bass_style():
    from midison import mcp_server

    with pytest.raises(ValueError, match="bass"):
        mcp_server._build_generation_request(
            {
                "key_center": "C",
                "scale_type": "major",
                "bpm": 120,
                "bass": "slap",
                "chords": [{"numeral": "I", "duration_beats": 4}],
            }
        )


def test_mcp_send_to_ableton_passes_part_tracks(tmp_path, monkeypatch):
    from unittest.mock import MagicMock, patch

    from midison import config, mcp_server

    monkeypatch.setattr(config, "get_output_directory", lambda: tmp_path)
    client = MagicMock()
    client.inject_progression.return_value = {"status": "success"}
    with patch("midison.mcp_server.AbletonClient", return_value=client):
        mcp_server.handle_send_to_ableton(
            {
                "key_center": "C",
                "scale_type": "major",
                "bpm": 120,
                "track_index": 0,
                "clip_index": 0,
                "bass": "root",
                "bass_track_index": 1,
                "chords": [{"numeral": "I", "duration_beats": 4}],
            }
        )
    kwargs = client.inject_progression.call_args.kwargs
    assert kwargs["part_tracks"] == {"bass": 1}


def test_cli_bass_and_melody_flags(tmp_path, capsys):
    from midison.cli import main

    code = main(
        [
            "ii7 - V7 - Imaj7:8",
            "--bass",
            "walking",
            "--melody",
            "--seed",
            "3",
            "-f",
            "cli_parts",
            "--output-dir",
            str(tmp_path),
        ]
    )
    assert code == 0
    assert len(mido.MidiFile(tmp_path / "cli_parts.mid").tracks) == 3
    out = capsys.readouterr().out
    assert "Bass" in out and "Melody" in out


def test_cli_parts_output_files(tmp_path):
    from midison.cli import main

    code = main(
        [
            "I - IV",
            "--bass",
            "pedal",
            "--parts-output",
            "files",
            "-f",
            "split",
            "--output-dir",
            str(tmp_path),
        ]
    )
    assert code == 0
    assert (tmp_path / "split_bass.mid").exists()
    assert len(mido.MidiFile(tmp_path / "split.mid").tracks) == 1


def test_cli_rejects_unknown_bass_style(capsys):
    from midison.cli import main

    with pytest.raises(SystemExit):
        main(["I - IV", "--bass", "slap"])


@pytest.mark.parametrize("name", ["bass", "melody"])
def test_humanize_never_changes_which_notes_a_part_plays(name):
    def pitches(humanize):
        request = _request(WALK, bass="walking", melody=True, humanize=humanize)
        return [(n.pitch, n.start_beat) for n in _part(request, name).notes]

    assert pitches(HumanizeSpec()) == pitches(HumanizeSpec(velocity_range=20))
