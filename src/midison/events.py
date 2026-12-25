"""
Shared note event generator for Midison.

Translates high-level chord progression requests into deterministic,
timed MIDI note events (pitch, start_beat, duration_beats, velocity).
Shared across MIDI file writer, real-time virtual streaming,
AbletonOSC direct clip injection, and Max for Live MIDI Tools.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from midison.grooves import get_groove, select_voices, tile_groove_pulses
from midison.theory import (
    ParsedNumeral,
    build_chord,
    midi_note_name,
    parse_pitch_class,
    parse_roman_numeral,
)
from midison.voice_leading import build_candidates, choose_voicing_position
from midison.voicings import apply_voicing

if TYPE_CHECKING:
    from midison.midi_writer import ChordSpec, GenerationRequest, HumanizeSpec
    from midison.parts import Part


@dataclass(frozen=True)
class TimedNote:
    """A timed MIDI note event in musical beats."""

    pitch: int
    start_beat: float
    duration_beats: float
    velocity: int = 80
    channel: int = 0  # 0-indexed MIDI channel; chords 0, bass 1, melody 2


@dataclass(frozen=True)
class ResolvedProgression:
    """The complete harmonic and rhythmic resolution of a progression."""

    notes: list[TimedNote]
    resolved_metadata: list[dict]
    total_beats: float
    parts: list[Part] = field(default_factory=list)  # bass / melody, if requested


def _clamp_to_max_octave(notes: list[int], max_octave: int) -> list[int]:
    """Shift notes down by whole octaves until the lowest note is within max_octave.

    The chord moves as a unit so its voicing is preserved. Uses Ableton
    convention: C3 = MIDI 60, so octave N lowest note = 12*(N+2).
    """
    if not notes:
        return notes
    lowest_octave = (min(notes) // 12) - 2  # Ableton: C3=60 -> (60//12)-2 = 3
    if lowest_octave > max_octave:
        shift = (lowest_octave - max_octave) * 12
        return [n - shift for n in notes]
    return notes


def _calc_velocity(
    humanize: HumanizeSpec, rng: random.Random, velocity_scale: float = 1.0
) -> int:
    base = humanize.base_velocity * velocity_scale
    velocity = round(base)
    if humanize.velocity_range > 0:
        velocity += rng.randint(-humanize.velocity_range, humanize.velocity_range)
    return max(1, min(127, velocity))


@dataclass(frozen=True)
class VoicedChord:
    """One chord after voicing, voice leading, rootless and octave clamp."""

    spec: ChordSpec
    parsed: ParsedNumeral
    notes: list[int]
    start_beat: float
    root_pc: int
    bass_pc: int  # what a bass player plays: slash bass, named inversion, or root
    chord_pcs: tuple[int, ...]  # chord tones in order root, 3rd, 5th, ...


@dataclass(frozen=True)
class ResolvedChords:
    """Every chord of a request, voiced and placed on the beat grid."""

    chords: list[VoicedChord]
    metadata: list[dict]
    total_beats: float


def resolve_chords(request: GenerationRequest) -> ResolvedChords:
    """
    Voice every chord in a request. This is the single source of truth for
    which pitches each chord gets; the .mid writer and every live output
    (Ableton, streaming, Max for Live, songs) render from it.

    Pipeline per chord: parse, apply explicit inversion, voice (or voice-lead
    against the previous chord), strip the root if rootless, clamp to
    max_octave. Draws no random numbers, so callers' seeded RNG sequences
    are unaffected.
    """
    key_pc = parse_pitch_class(request.key_center)

    chords: list[VoicedChord] = []
    previous_voiced: list[int] | None = None
    beat = 0.0

    for spec in request.chords:
        parsed = parse_roman_numeral(spec.numeral)
        # Track explicitness BEFORE overriding so voice leading respects user
        # intent. spec.inversion=0 counts as explicit (user named root
        # deliberately); only None means the optimizer is free to pick.
        explicit_inversion = (
            parsed.inversion > 0
            or spec.inversion is not None
            or parsed.has_bass_override
        )
        if spec.inversion is not None:
            parsed.inversion = spec.inversion
        # The inversion the user named (in the numeral or the spec), before
        # voice leading may pick a different one for the keyboard voicing.
        named_inversion = parsed.inversion
        chord = build_chord(parsed, key_pc, request.scale_type, octave=request.octave)
        chord_pcs = chord.pitch_classes
        if chord.bass_pc is not None and chord_pcs[0] != chord.root_pc:
            chord_pcs = chord_pcs[1:]  # drop a slash bass that isn't a chord tone
        if chord.bass_pc is not None:
            bass_pc = chord.bass_pc
        elif named_inversion > 0:
            bass_pc = chord_pcs[min(named_inversion, len(chord_pcs) - 1)]
        else:
            bass_pc = chord.root_pc

        if request.voice_lead and previous_voiced is not None:
            candidates = build_candidates(
                parsed,
                key_pc,
                request.scale_type,
                request.octave,
                spec.voicing,
                explicit_inversion=explicit_inversion,
            )
            chosen_inv, voiced = choose_voicing_position(candidates, previous_voiced)
            # Report the inversion voice leading actually chose.
            parsed.inversion = chosen_inv
        else:
            voiced = apply_voicing(
                list(chord.midi_notes), spec.voicing, bass_pc=chord.bass_pc
            )

        # Rootless after voice leading, so voice leading sees the full chord.
        if spec.rootless:
            voiced = apply_voicing(
                voiced, "rootless", bass_pc=chord.bass_pc, root_pc=chord.root_pc
            )

        # max_octave is a hard ceiling, applied last.
        voiced = _clamp_to_max_octave(voiced, request.max_octave)

        chords.append(
            VoicedChord(
                spec=spec,
                parsed=parsed,
                notes=voiced,
                start_beat=beat,
                root_pc=chord.root_pc,
                bass_pc=bass_pc,
                chord_pcs=chord_pcs,
            )
        )
        previous_voiced = voiced
        beat += spec.duration_beats

    metadata = [
        {
            "numeral": c.spec.numeral,
            "notes": [midi_note_name(n) for n in c.notes],
            "midi": list(c.notes),
            "start_beat": c.start_beat,
            "duration_beats": c.spec.duration_beats,
            "voicing": c.spec.voicing,
            "inversion": c.parsed.inversion,
            "pattern": c.spec.pattern,
        }
        for c in chords
    ]
    return ResolvedChords(chords=chords, metadata=metadata, total_beats=beat)


def resolve_progression_notes(request: GenerationRequest) -> ResolvedProgression:
    """
    Resolves a GenerationRequest into timed MIDI note events and chord metadata.
    Fully accounts for key, mode, inversions, voice leading, voicings, rootless,
    octave limits, and groove pulse patterns.
    """
    rng = random.Random(request.seed) if request.seed is not None else random.Random()  # nosec B311
    resolved = resolve_chords(request)

    timed_notes: list[TimedNote] = []
    seconds_per_beat = 60.0 / request.bpm

    for vc in resolved.chords:
        spec, voiced = vc.spec, vc.notes
        chord_start_beat = vc.start_beat
        chord_duration = spec.duration_beats
        pattern = spec.pattern

        if pattern == "strum" and len(voiced) > 1:
            # 15ms converted to beats
            strum_step_beats = 0.015 / seconds_per_beat
            sorted_voiced = sorted(voiced)
            for idx, note in enumerate(sorted_voiced):
                note_start = chord_start_beat + idx * strum_step_beats
                note_dur = max(0.1, (chord_start_beat + chord_duration) - note_start)
                velocity = _calc_velocity(request.humanize, rng)
                timed_notes.append(
                    TimedNote(
                        pitch=note,
                        start_beat=round(note_start, 4),
                        duration_beats=round(note_dur, 4),
                        velocity=velocity,
                    )
                )

        elif pattern in ("arpeggio_up", "arpeggio_down") and len(voiced) > 0:
            notes_order = (
                sorted(voiced)
                if pattern == "arpeggio_up"
                else sorted(voiced, reverse=True)
            )
            step_beats = chord_duration / len(notes_order)
            for idx, note in enumerate(notes_order):
                note_start = chord_start_beat + idx * step_beats
                note_dur = step_beats
                velocity = _calc_velocity(request.humanize, rng)
                timed_notes.append(
                    TimedNote(
                        pitch=note,
                        start_beat=round(note_start, 4),
                        duration_beats=round(note_dur, 4),
                        velocity=velocity,
                    )
                )

        elif len(voiced) > 0:
            try:
                groove = get_groove(pattern)
            except ValueError:
                groove = get_groove("block")

            pulses = tile_groove_pulses(groove, spec.duration_beats)
            for pulse in pulses:
                pulse_start = chord_start_beat + pulse.beat_offset
                pulse_end = min(
                    chord_start_beat + chord_duration,
                    pulse_start + pulse.duration_beats,
                )
                pulse_dur = max(0.05, pulse_end - pulse_start)
                target_notes = select_voices(voiced, pulse.voice_target)
                for note in target_notes:
                    velocity = _calc_velocity(
                        request.humanize, rng, velocity_scale=pulse.velocity_scale
                    )
                    timed_notes.append(
                        TimedNote(
                            pitch=note,
                            start_beat=round(pulse_start, 4),
                            duration_beats=round(pulse_dur, 4),
                            velocity=velocity,
                        )
                    )

    # Sort notes by start_beat, then pitch
    timed_notes.sort(key=lambda n: (n.start_beat, n.pitch))

    from midison.parts import resolve_parts

    return ResolvedProgression(
        notes=timed_notes,
        resolved_metadata=resolved.metadata,
        total_beats=resolved.total_beats,
        parts=resolve_parts(request, resolved),
    )
