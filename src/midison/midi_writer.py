"""
MIDI file output + sidecar markdown.

The writer is deterministic given a seed; humanization is the only source
of randomness and is reproducible when seed is provided.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import mido

from midison.events import TimedNote, _calc_velocity, resolve_chords
from midison.grooves import get_groove, select_voices, tile_groove_pulses
from midison.parts import PARTS_OUTPUTS, Part, resolve_parts
from midison.theory import midi_note_name
from midison.voicings import VoicingName

TICKS_PER_BEAT = 480  # standard PPQN

PatternName = str  # 'block', 'strum', 'arpeggio_up', 'charleston', 'bossa', etc.


@dataclass
class ChordSpec:
    """Per-chord input to the writer."""

    numeral: str
    duration_beats: float
    inversion: int | None = None  # overrides parsed inversion if set
    voicing: VoicingName = "close"
    rootless: bool = False
    pattern: PatternName = "block"


@dataclass
class HumanizeSpec:
    velocity_range: int = 0  # max +/- deviation from base_velocity
    timing_ms: int = 0  # max +/- deviation in milliseconds
    base_velocity: int = 80


@dataclass
class GenerationRequest:
    key_center: str
    scale_type: str
    bpm: int
    chords: list[ChordSpec]
    octave: int = 3
    time_signature: str = "4/4"
    humanize: HumanizeSpec = field(default_factory=HumanizeSpec)
    seed: int | None = None
    voice_lead: bool = False
    filename: str | None = None
    prompt_context: str | None = None
    generation_notes: str | None = None
    max_octave: int = 5
    # Extra parts that follow the chords (see midison.parts). Off by default,
    # and when off the .mid bytes are exactly what they were before parts.
    bass: str | None = None  # 'root' | 'root_fifth' | 'octave' | 'walking' | 'pedal'
    melody: bool = False
    parts_output: str = "tracks"  # 'tracks' (same .mid) | 'files' (one .mid per part)


@dataclass
class GenerationResult:
    filepath: Path
    sidecar_path: Path
    resolved: list[dict]
    total_beats: float
    parts: list[dict] = field(default_factory=list)


def generate(request: GenerationRequest, output_dir: Path) -> GenerationResult:
    """
    Generate a .mid file and its .md sidecar in output_dir.
    Returns paths and resolved chord metadata.
    """
    output_dir = Path(output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now(UTC)

    if request.parts_output not in PARTS_OUTPUTS:
        raise ValueError(
            f"Invalid parts_output: {request.parts_output!r}. "
            f"Valid options: {list(PARTS_OUTPUTS)}"
        )

    rng = random.Random(request.seed) if request.seed is not None else random.Random()  # nosec B311

    resolved = resolve_chords(request)
    parts = resolve_parts(request, resolved)

    # Write the MIDI file.
    filename = request.filename or _auto_filename(request, generated_at)
    if not filename.endswith(".mid"):
        filename += ".mid"
    midi_path = output_dir / Path(filename).name

    mid = mido.MidiFile(ticks_per_beat=TICKS_PER_BEAT)
    track = mido.MidiTrack()
    mid.tracks.append(track)

    # Tempo + time signature meta-events.
    track.append(
        mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(request.bpm), time=0)
    )
    num, den = (int(x) for x in request.time_signature.split("/"))
    track.append(
        mido.MetaMessage(
            "time_signature",
            numerator=num,
            denominator=den,
            clocks_per_click=24,
            notated_32nd_notes_per_beat=8,
            time=0,
        )
    )

    # Emit MIDI events using absolute ticks, then convert to delta times.
    seconds_per_beat = 60.0 / request.bpm
    ticks_per_ms = TICKS_PER_BEAT / (seconds_per_beat * 1000.0)

    all_events: list[tuple[int, int, str, int, int]] = []
    # (abs_tick, ordering_key, type, note, velocity); ordering_key ensures
    # off-events at the same tick precede on-events.
    for vc in resolved.chords:
        spec, voiced = vc.spec, vc.notes
        duration_ticks = round(spec.duration_beats * TICKS_PER_BEAT)
        chord_start_tick = round(vc.start_beat * TICKS_PER_BEAT)

        pattern = spec.pattern
        if pattern == "strum" and len(voiced) > 1:
            strum_step_ticks = round(15.0 * ticks_per_ms)
            sorted_voiced = sorted(voiced)
            for idx, note in enumerate(sorted_voiced):
                note_start = chord_start_tick + idx * strum_step_ticks
                note_end = chord_start_tick + duration_ticks
                velocity = _calc_velocity(request.humanize, rng)
                timing_ticks = _calc_timing_offset(request.humanize, rng, ticks_per_ms)
                on_tick = max(0, note_start + timing_ticks)
                off_tick = max(on_tick + 1, note_end + timing_ticks)
                all_events.append((on_tick, 1, "on", note, velocity))
                all_events.append((off_tick, 0, "off", note, 0))

        elif pattern in ("arpeggio_up", "arpeggio_down") and len(voiced) > 0:
            notes_order = (
                sorted(voiced)
                if pattern == "arpeggio_up"
                else sorted(voiced, reverse=True)
            )
            step_ticks = duration_ticks / len(notes_order)
            for idx, note in enumerate(notes_order):
                note_start = chord_start_tick + round(idx * step_ticks)
                note_end = chord_start_tick + round((idx + 1) * step_ticks)
                velocity = _calc_velocity(request.humanize, rng)
                timing_ticks = _calc_timing_offset(request.humanize, rng, ticks_per_ms)
                on_tick = max(0, note_start + timing_ticks)
                off_tick = max(on_tick + 1, note_end + timing_ticks)
                all_events.append((on_tick, 1, "on", note, velocity))
                all_events.append((off_tick, 0, "off", note, 0))

        elif len(voiced) > 0:
            # Look up groove template and tile pulses across chord duration
            try:
                groove = get_groove(pattern)
            except ValueError:
                groove = get_groove("block")

            pulses = tile_groove_pulses(groove, spec.duration_beats)
            for pulse in pulses:
                p_start_tick = chord_start_tick + round(
                    pulse.beat_offset * TICKS_PER_BEAT
                )
                p_dur_ticks = round(pulse.duration_beats * TICKS_PER_BEAT)
                p_end_tick = min(
                    chord_start_tick + duration_ticks, p_start_tick + p_dur_ticks
                )
                target_notes = select_voices(voiced, pulse.voice_target)
                for note in target_notes:
                    velocity = _calc_velocity(
                        request.humanize, rng, velocity_scale=pulse.velocity_scale
                    )
                    timing_ticks = _calc_timing_offset(
                        request.humanize, rng, ticks_per_ms
                    )
                    on_tick = max(0, p_start_tick + timing_ticks)
                    off_tick = max(on_tick + 1, p_end_tick + timing_ticks)
                    all_events.append((on_tick, 1, "on", note, velocity))
                    all_events.append((off_tick, 0, "off", note, 0))

    all_events.sort(key=lambda e: (e[0], e[1]))

    prev_tick = 0
    for abs_tick, _ord, etype, note, vel in all_events:
        delta = abs_tick - prev_tick
        if etype == "on":
            track.append(mido.Message("note_on", note=note, velocity=vel, time=delta))
        else:
            track.append(mido.Message("note_off", note=note, velocity=0, time=delta))
        prev_tick = abs_tick

    part_info: list[dict] = []
    for part in parts:
        info = {
            "name": part.name,
            "style": part.style,
            "midi_channel": part.channel + 1,
            "notes": [midi_note_name(n.pitch) for n in part.notes],
        }
        part_track = _render_part_track(part, request, ticks_per_ms)
        if request.parts_output == "files":
            part_mid = mido.MidiFile(ticks_per_beat=TICKS_PER_BEAT)
            part_mid.tracks.append(_meta_track(request) + part_track)
            part_path = midi_path.with_name(f"{midi_path.stem}_{part.name}.mid")
            part_mid.save(part_path)
            info["file"] = str(part_path)
        else:
            mid.tracks.append(part_track)
            info["track"] = len(mid.tracks)  # 1-based, as a DAW shows it
        part_info.append(info)

    mid.save(midi_path)

    # Sidecar.
    sidecar_path = midi_path.with_suffix(".md")
    sidecar_path.write_text(
        _render_sidecar(
            request, resolved.metadata, midi_path.name, generated_at, part_info
        )
    )

    return GenerationResult(
        filepath=midi_path,
        sidecar_path=sidecar_path,
        resolved=resolved.metadata,
        total_beats=resolved.total_beats,
        parts=part_info,
    )


def _meta_track(request: GenerationRequest) -> mido.MidiTrack:
    """Tempo + time signature, for a part written to its own file."""
    num, den = (int(x) for x in request.time_signature.split("/"))
    return mido.MidiTrack(
        [
            mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(request.bpm), time=0),
            mido.MetaMessage(
                "time_signature",
                numerator=num,
                denominator=den,
                clocks_per_click=24,
                notated_32nd_notes_per_beat=8,
                time=0,
            ),
        ]
    )


def _render_part_track(
    part: Part, request: GenerationRequest, ticks_per_ms: float
) -> mido.MidiTrack:
    """Render a part's TimedNotes as a named track on the part's channel.

    Pitches, beats and velocities come straight from the part, exactly as the
    live outputs play them; only timing humanize is file-specific, drawn from
    the part's own seeded stream so it never shifts the chord track.
    """
    seed = request.seed
    timing_rng = (
        random.Random(f"{seed}:{part.name}:timing")  # nosec B311
        if seed is not None
        else random.Random()  # nosec B311
    )
    events: list[tuple[int, int, str, TimedNote]] = []
    for n in part.notes:
        offset = _calc_timing_offset(request.humanize, timing_rng, ticks_per_ms)
        on_tick = max(0, round(n.start_beat * TICKS_PER_BEAT) + offset)
        off_tick = max(
            on_tick + 1,
            round((n.start_beat + n.duration_beats) * TICKS_PER_BEAT) + offset,
        )
        events.append((on_tick, 1, "on", n))
        events.append((off_tick, 0, "off", n))
    events.sort(key=lambda e: (e[0], e[1]))

    track = mido.MidiTrack()
    track.append(mido.MetaMessage("track_name", name=part.name.capitalize(), time=0))
    prev_tick = 0
    for tick, _ord, etype, n in events:
        msg_type = "note_on" if etype == "on" else "note_off"
        velocity = n.velocity if etype == "on" else 0
        track.append(
            mido.Message(
                msg_type,
                channel=n.channel,
                note=n.pitch,
                velocity=velocity,
                time=tick - prev_tick,
            )
        )
        prev_tick = tick
    return track


def _calc_timing_offset(
    humanize: HumanizeSpec, rng: random.Random, ticks_per_ms: float
) -> int:
    if humanize.timing_ms > 0:
        offset_ms = rng.randint(-humanize.timing_ms, humanize.timing_ms)
        return round(offset_ms * ticks_per_ms)
    return 0


def _auto_filename(request: GenerationRequest, generated_at: datetime) -> str:
    """Generate a descriptive filename from the request."""
    key = request.key_center.replace("#", "s").replace("b", "f")
    progression = "-".join(_safe_numeral(c.numeral) for c in request.chords[:6])
    timestamp = generated_at.strftime("%Y%m%d-%H%M%S")
    return f"{key}_{request.scale_type}_{progression}_{timestamp}.mid"


def _safe_numeral(n: str) -> str:
    """Strip characters that aren't filesystem-friendly."""
    return (
        n.replace("/", "-of-")
        .replace("°", "o")
        .replace("ø", "h")
        .replace("#", "s")
        .replace("+", "aug")
    )


def _render_sidecar(
    request: GenerationRequest,
    resolved: list[dict],
    midi_filename: str,
    generated_at: datetime,
    parts: list[dict] | None = None,
) -> str:
    """Render the human-readable .md sidecar."""
    lines: list[str] = []
    lines.append(f"# {midi_filename}")
    lines.append("")
    lines.append(f"Generated: {generated_at.isoformat()}")
    lines.append("")

    if request.prompt_context:
        lines.append("## Prompt context")
        lines.append("")
        lines.append(request.prompt_context.strip())
        lines.append("")

    if request.generation_notes:
        lines.append("## Generation notes")
        lines.append("")
        lines.append(request.generation_notes.strip())
        lines.append("")

    lines.append("## Parameters")
    lines.append("")
    lines.append(f"- Key: {request.key_center} {request.scale_type}")
    lines.append(f"- Tempo: {request.bpm} BPM")
    lines.append(f"- Time signature: {request.time_signature}")
    lines.append(f"- Octave: {request.octave}")
    if request.seed is not None:
        lines.append(f"- Seed: {request.seed}")
    if request.humanize.velocity_range or request.humanize.timing_ms:
        lines.append(
            f"- Humanize: velocity ±{request.humanize.velocity_range}, "
            f"timing ±{request.humanize.timing_ms}ms, "
            f"base velocity {request.humanize.base_velocity}"
        )
    lines.append("")

    lines.append("## Resolved progression")
    lines.append("")
    lines.append("| # | Numeral | Beat | Duration | Voicing | Pattern | Notes |")
    lines.append("|---|---------|------|----------|---------|---------|-------|")
    for i, r in enumerate(resolved, 1):
        notes_str = " ".join(r["notes"])
        lines.append(
            f"| {i} | `{r['numeral']}` | {r['start_beat']} | "
            f"{r['duration_beats']} | {r['voicing']} | {r.get('pattern', 'block')} | {notes_str} |"
        )
    lines.append("")

    if parts:
        lines.append("## Parts")
        lines.append("")
        for p in parts:
            where = (
                f"file `{Path(p['file']).name}`"
                if "file" in p
                else f"track {p['track']}"
            )
            label = "Bass" if p["name"] == "bass" else "Melody"
            lines.append(
                f"- **{label}** ({p['style']}): {where}, channel {p['midi_channel']}, "
                f"{len(p['notes'])} notes"
            )
            lines.append(f"  - {' '.join(p['notes'])}")
        lines.append("")

    return "\n".join(lines)
