"""
The .mid writer and the live path (Ableton, streaming, Max for Live, songs)
must voice every chord identically. They once carried separate copies of the
chord-resolution loop with different max_octave clamps, so the same request
produced different chords in Ableton than in the exported file.
"""

import itertools

import pytest

from midison.events import resolve_progression_notes
from midison.midi_writer import ChordSpec, GenerationRequest, generate

NUMERALS = ["I", "vi", "IV", "V7", "ii7", "Imaj9", "V13", "iii", "V/vi", "bVII"]


@pytest.mark.parametrize(
    ("voice_lead", "max_octave", "octave", "rootless"),
    list(itertools.product([False, True], [2, 3, 4, 5], [2, 3, 4, 5], [False, True])),
)
def test_file_and_live_paths_voice_chords_identically(
    tmp_path, voice_lead, max_octave, octave, rootless
):
    request = GenerationRequest(
        key_center="C",
        scale_type="major",
        bpm=120,
        chords=[
            ChordSpec(n, 4, rootless=rootless and n.endswith(("7", "9", "13")))
            for n in NUMERALS
        ],
        voice_lead=voice_lead,
        octave=octave,
        max_octave=max_octave,
        seed=1,
        filename="parity",
    )
    file_meta = generate(request, tmp_path).resolved
    live_meta = resolve_progression_notes(request).resolved_metadata
    assert file_meta == live_meta


def test_live_path_keeps_voicing_order_under_clamp():
    # V13 at octave 4 exceeds max_octave=5's ceiling. The whole chord must
    # shift as a unit; folding single notes down scrambles the voicing.
    request = GenerationRequest(
        key_center="C",
        scale_type="major",
        bpm=120,
        chords=[ChordSpec("V13", 4)],
        octave=4,
    )
    midi = resolve_progression_notes(request).resolved_metadata[0]["midi"]
    assert midi == sorted(midi)


def _file_part_notes(track):
    """Decode a part track into (channel, pitch, on_tick, off_tick, velocity)."""
    import mido  # noqa: F401  (messages come from mido)

    tick, sounding, out = 0, {}, []
    for msg in track:
        tick += msg.time
        if msg.type == "note_on" and msg.velocity > 0:
            sounding[(msg.channel, msg.note)] = (tick, msg.velocity)
        elif msg.type in ("note_off", "note_on"):
            start, vel = sounding.pop((msg.channel, msg.note))
            out.append((msg.channel, msg.note, start, tick, vel))
    return sorted(out, key=lambda e: (e[2], e[1]))


def _live_part_notes(part):
    notes = [
        (
            part.channel,
            n.pitch,
            round(n.start_beat * 480),
            round((n.start_beat + n.duration_beats) * 480),
            n.velocity,
        )
        for n in part.notes
    ]
    return sorted(notes, key=lambda e: (e[2], e[1]))


@pytest.mark.parametrize(
    ("bass", "melody", "voice_lead", "max_octave"),
    list(
        itertools.product(
            ["root", "root_fifth", "octave", "walking", "pedal", None],
            [False, True],
            [False, True],
            [0, 3, 5],
        )
    ),
)
def test_file_and_live_paths_render_identical_parts(
    tmp_path, bass, melody, voice_lead, max_octave
):
    import mido

    from midison.midi_writer import HumanizeSpec

    request = GenerationRequest(
        key_center="Bb",
        scale_type="major",
        bpm=96,
        chords=[
            ChordSpec(n, d) for n, d in zip(NUMERALS, [4, 4, 2, 2, 4, 8, 1, 3, 4, 4])
        ],
        voice_lead=voice_lead,
        max_octave=max_octave,
        humanize=HumanizeSpec(velocity_range=12),
        seed=3,
        filename="parity",
        bass=bass,
        melody=melody,
    )
    result = generate(request, tmp_path)
    live = resolve_progression_notes(request)
    assert result.resolved == live.resolved_metadata

    mid = mido.MidiFile(result.filepath)
    file_parts = [_file_part_notes(t) for t in mid.tracks[1:]]
    live_parts = [_live_part_notes(p) for p in live.parts]
    assert len(live_parts) == (bass is not None) + melody
    assert file_parts == live_parts
