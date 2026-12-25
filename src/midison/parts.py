"""
Bass and melody parts that follow the chords.

Both parts are derived from events.resolve_chords, the same voiced chords the
.mid writer and every live output render, so a bass line in the file is the
bass line in Ableton. They are deliberately rule-based sketches:

- Bass: root, root_fifth, octave, walking, or a tonic pedal. Every style
  except pedal plays the chord's bass note on its downbeat, so slash chords
  ('IV/1', 'V/B') and named inversions ('I6', 'V64') are honoured. Inversions
  chosen by voice leading only move the keyboard voicing, not the bass.
- Melody: a chord-tone topline. Strong beats take a chord tone close to the
  previous note; weak beats take a scale-wise passing tone toward the next
  strong-beat target, a neighbour tone, or hold.

Each part draws from its own seeded random streams (note choice, velocity,
file timing), so turning a part on never changes the chords, and turning
humanize on never changes which notes a part plays.
"""

from __future__ import annotations

import itertools
import math
import random
from dataclasses import dataclass
from typing import TYPE_CHECKING

from midison.events import TimedNote, _calc_velocity
from midison.theory import parse_pitch_class, scale_pitch_classes

if TYPE_CHECKING:
    from midison.events import ResolvedChords, VoicedChord
    from midison.midi_writer import GenerationRequest

BASS_STYLES = ("root", "root_fifth", "octave", "walking", "pedal")
PARTS_OUTPUTS = ("tracks", "files")

BASS_CHANNEL = 1  # MIDI channel 2
MELODY_CHANNEL = 2  # MIDI channel 3

# Bass roots sit in [root_low, root_low + 11]; 31..42 (G0..F#1 in Ableton's
# naming) is a comfortable electric/synth bass register. Walking lines roam
# a little wider around it.
_DEFAULT_ROOT_LOW = 31
_LOWEST_ROOT_LOW = 24
_WALK_BELOW = 3
_WALK_ABOVE = 21

# Melody register: G3..E5 in Ableton's naming, above default comping.
_MELODY_LOW = 67
_MELODY_HIGH = 88

_EPS = 1e-9


@dataclass(frozen=True)
class Part:
    """One extra instrument line rendered alongside the chords."""

    name: str  # 'bass' | 'melody'
    style: str  # bass style, or 'chord_tones' for the melody
    channel: int  # 0-indexed MIDI channel
    notes: list[TimedNote]


def resolve_parts(request: GenerationRequest, resolved: ResolvedChords) -> list[Part]:
    """Build the requested bass and melody parts from the voiced chords."""
    parts: list[Part] = []
    bass = getattr(request, "bass", None)
    if bass is not None:
        if bass not in BASS_STYLES:
            raise ValueError(
                f"Unknown bass style: {bass!r}. Valid options: {list(BASS_STYLES)}"
            )
        parts.append(_bass_part(request, resolved, bass))
    if getattr(request, "melody", False):
        parts.append(_melody_part(request, resolved))
    return parts


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _rng(seed: int | None, stream: str) -> random.Random:
    """An independent random stream per part and purpose."""
    if seed is None:
        return random.Random()  # nosec B311
    return random.Random(f"{seed}:{stream}")  # nosec B311


def _beats_per_bar(time_signature: str) -> float:
    num, den = (int(x) for x in time_signature.split("/"))
    return num * 4 / den


def _bar_lines(start: float, end: float, bar: float) -> list[float]:
    """Global bar lines strictly inside (start, end)."""
    first = math.floor(start / bar + _EPS) + 1
    lines = []
    b = first * bar
    while b < end - _EPS:
        lines.append(b)
        b += bar
    return lines


def _hits_to_notes(
    hits: list[tuple[int, float, float, float]],
    request: GenerationRequest,
    vel_rng: random.Random,
    channel: int,
) -> list[TimedNote]:
    """(pitch, start, duration, velocity_scale) -> TimedNotes."""
    return [
        TimedNote(
            pitch=pitch,
            start_beat=round(start, 4),
            duration_beats=round(dur, 4),
            velocity=_calc_velocity(request.humanize, vel_rng, velocity_scale=scale),
            channel=channel,
        )
        for pitch, start, dur, scale in hits
    ]


def _fit_ceiling(
    hits: list[tuple[int, float, float, float]], max_octave: int
) -> list[tuple[int, float, float, float]]:
    """Shift a whole line down by octaves so no note sounds above max_octave.

    Same Ableton convention as the chord clamp: octave N spans MIDI
    12*(N+2) .. 12*(N+3)-1. The line moves as a unit so its shape survives.
    """
    if not hits:
        return hits
    ceiling = 12 * (max_octave + 3)
    shift = 0
    top, bottom = max(h[0] for h in hits), min(h[0] for h in hits)
    while top - shift >= ceiling and bottom - shift - 12 >= 0:
        shift += 12
    return [(p - shift, s, d, v) for p, s, d, v in hits]


def _place(pc: int, low: int) -> int:
    """The pitch with class pc in [low, low + 11]."""
    return low + (pc - low) % 12


def _beat_steps(duration: float) -> list[tuple[float, float]]:
    """Split a chord into one-beat steps (offset, length); the last may be short."""
    steps = []
    off = 0.0
    while off < duration - _EPS:
        steps.append((off, min(1.0, duration - off)))
        off += 1.0
    return steps


def _scale_tones(pcs: set[int], low: int, high: int) -> list[int]:
    return [p for p in range(low, high + 1) if p % 12 in pcs]


# ---------------------------------------------------------------------------
# Bass
# ---------------------------------------------------------------------------


def _bass_part(
    request: GenerationRequest, resolved: ResolvedChords, style: str
) -> Part:
    chords = resolved.chords
    rng = _rng(request.seed, "bass")
    vel_rng = _rng(request.seed, "bass:velocity")
    bar = _beats_per_bar(request.time_signature)

    # Keep the bass under the chords: roots sit at least a fifth or so below
    # the lowest chord note, but never lower than C0 (Ableton naming).
    lowest_chord = min((min(c.notes) for c in chords if c.notes), default=60)
    root_low = max(_LOWEST_ROOT_LOW, min(_DEFAULT_ROOT_LOW, lowest_chord - 17))
    low, high = root_low - _WALK_BELOW, root_low + _WALK_ABOVE

    hits: list[tuple[int, float, float, float]] = []
    if style == "pedal":
        tonic = _place(parse_pitch_class(request.key_center), root_low)
        start = 0.0
        for line in [*_bar_lines(0.0, resolved.total_beats, bar), resolved.total_beats]:
            hits.append((tonic, start, line - start, 1.0))
            start = line
    elif style == "walking":
        hits = _walking_bass(request, chords, rng, root_low, low, high)
    else:
        for vc in chords:
            hits.extend(_pattern_bass(vc, style, bar, root_low, low, high))

    hits = _fit_ceiling(hits, request.max_octave)
    return Part(
        name="bass",
        style=style,
        channel=BASS_CHANNEL,
        notes=_hits_to_notes(hits, request, vel_rng, BASS_CHANNEL),
    )


def _nearest(pc: int, target: int, low: int, high: int) -> int:
    """The pitch with class pc in [low, high] closest to target (lower on ties)."""
    options = [p for p in range(low, high + 1) if p % 12 == pc]
    return min(options, key=lambda p: (abs(p - target), p))


def _fifth_pc(vc: VoicedChord) -> int:
    tones = vc.chord_pcs
    return tones[2] if len(tones) >= 3 else (vc.root_pc + 7) % 12


def _pattern_bass(
    vc: VoicedChord, style: str, bar: float, root_low: int, low: int, high: int
) -> list[tuple[int, float, float, float]]:
    start, dur = vc.start_beat, vc.spec.duration_beats
    end = start + dur
    bass = _place(vc.bass_pc, root_low)

    if style == "root":
        # One note per bar, re-struck on every bar line the chord crosses.
        points = [start, *_bar_lines(start, end, bar), end]
        return [(bass, a, b - a, 1.0) for a, b in itertools.pairwise(points)]

    if style == "root_fifth":
        # Half notes alternating the bass note and the chord's fifth. When the
        # fifth already is the bass (F/C), swing to the chord root instead.
        alt_pc = _fifth_pc(vc)
        if alt_pc == vc.bass_pc:
            alt_pc = vc.root_pc
        alt = _nearest(alt_pc, bass, low, high)
        out = []
        off, i = 0.0, 0
        while off < dur - _EPS:
            pitch = bass if i % 2 == 0 else alt
            out.append(
                (pitch, start + off, min(2.0, dur - off), 1.0 if i % 2 == 0 else 0.92)
            )
            off += 2.0
            i += 1
        return out

    # octave: driving eighths, low then high.
    out = []
    off, i = 0.0, 0
    while off < dur - _EPS:
        pitch = bass if i % 2 == 0 else bass + 12
        out.append(
            (pitch, start + off, min(0.5, dur - off), 1.0 if i % 2 == 0 else 0.85)
        )
        off += 0.5
        i += 1
    return out


def _walking_bass(
    request: GenerationRequest,
    chords: list[VoicedChord],
    rng: random.Random,
    root_low: int,
    low: int,
    high: int,
) -> list[tuple[int, float, float, float]]:
    """Quarter-note walk: bass note on the downbeat, chord and scale tones in
    between, and an approach note (chromatic, scale step, or dominant) into
    the next chord. The last chord walks back to the first so loops flow."""
    key_scale = set(
        scale_pitch_classes(parse_pitch_class(request.key_center), request.scale_type)
    )
    center = (low + high) / 2
    hits: list[tuple[int, float, float, float]] = []
    current = _place(chords[0].bass_pc, root_low)

    for i, vc in enumerate(chords):
        steps = _beat_steps(vc.spec.duration_beats)
        nxt = chords[(i + 1) % len(chords)]
        target = _plan_next(current, nxt.bass_pc, len(steps), low, high, center)

        line = [current]
        if len(steps) >= 3:
            chord_set = set(vc.chord_pcs)
            passing = key_scale | chord_set
            k = len(steps)
            for j in range(1, k - 1):
                ideal = current + (target - current) * j / (k - 1)
                line.append(
                    _walk_tone(line[-1], ideal, chord_set, passing, rng, low, high)
                )
        if len(steps) >= 2:
            line.append(_approach(line[-1], target, key_scale, rng, low, high))

        for idx, ((off, length), pitch) in enumerate(zip(steps, line)):
            hits.append((pitch, vc.start_beat + off, length, 1.0 if idx == 0 else 0.9))
        current = target

    return hits


def _plan_next(
    current: int, next_pc: int, steps: int, low: int, high: int, center: float
) -> int:
    """Where the next chord's bass note lands, as close as possible to here."""
    lo, hi = low + 2, high - 2
    if next_pc == current % 12 and steps >= 3:
        # Same bass note again: walk the octave instead of circling in place.
        for cand in sorted((current + 12, current - 12), key=lambda p: abs(p - center)):
            if lo <= cand <= hi:
                return cand
        return current
    options = [p for p in range(lo, hi + 1) if p % 12 == next_pc]
    return min(options, key=lambda p: (abs(p - current), abs(p - center)))


def _walk_tone(
    prev: int,
    ideal: float,
    chord_set: set[int],
    passing: set[int],
    rng: random.Random,
    low: int,
    high: int,
) -> int:
    best, best_cost = prev, math.inf
    for p in _scale_tones(passing, low, high):
        if p == prev or abs(p - prev) > 7:
            continue
        cost = abs(p - ideal) + (0.0 if p % 12 in chord_set else 1.2) + rng.random()
        if cost < best_cost:
            best, best_cost = p, cost
    return best


def _approach(
    prev: int,
    target: int,
    key_scale: set[int],
    rng: random.Random,
    low: int,
    high: int,
) -> int:
    """Pick the note before the next downbeat: chromatic, scale step, or the
    target's fifth, preferring to arrive from the side the line is on."""
    below_scale = next(
        (p for p in range(target - 1, target - 3, -1) if p % 12 in key_scale), None
    )
    above_scale = next(
        (p for p in range(target + 1, target + 3) if p % 12 in key_scale), None
    )
    from_below = prev < target or (prev == target and rng.random() < 0.5)

    weighted: dict[int, float] = {}

    def add(p: int | None, w: float) -> None:
        if p is not None:
            weighted[p] = max(weighted.get(p, 0.0), w)

    add(target - 1, 3.0 if from_below else 1.0)
    add(target + 1, 1.0 if from_below else 3.0)
    add(below_scale, 2.0 if from_below else 0.7)
    add(above_scale, 0.7 if from_below else 2.0)
    add(target + 7, 0.8)
    add(target - 5, 0.8)

    def usable(max_leap: int) -> list[tuple[int, float]]:
        return [
            (p, w)
            for p, w in sorted(weighted.items())
            if p != prev and low <= p <= high and abs(p - prev) <= max_leap
        ]

    options = usable(7) or usable(9) or usable(24)
    pitches, weights = zip(*options)
    return rng.choices(pitches, weights=weights)[0]


# ---------------------------------------------------------------------------
# Melody
# ---------------------------------------------------------------------------


def _chord_scale(key_scale: tuple[int, ...], vc: VoicedChord) -> set[int]:
    """The key's scale bent to fit the chord: a chromatic chord tone replaces
    the scale tone it alters (G# replaces G over E7, Bb replaces B over C7)."""
    pcs = set(key_scale)
    for t in vc.chord_pcs[:4]:
        if t in pcs:
            continue
        interval = (t - vc.root_pc) % 12
        if interval in (1, 3, 6, 8, 10):
            lowered = True
        elif interval in (0, 5, 7):
            lowered = vc.parsed.accidental < 0
        else:
            lowered = False
        pcs.discard((t + 1) % 12 if lowered else (t - 1) % 12)
        pcs.add(t)
    return pcs


def _melody_part(request: GenerationRequest, resolved: ResolvedChords) -> Part:
    chords = resolved.chords
    total = resolved.total_beats
    rng = _rng(request.seed, "melody")
    vel_rng = _rng(request.seed, "melody:velocity")
    key_scale = scale_pitch_classes(
        parse_pitch_class(request.key_center), request.scale_type
    )
    bar = _beats_per_bar(request.time_signature)
    num = int(request.time_signature.split("/")[0])
    strong_offsets = [0.0]
    if num % 2 == 0 and num >= 4 and float(bar / 2).is_integer():
        strong_offsets.append(bar / 2)

    # Slots: every whole beat plus every chord change.
    bounds = sorted(
        {float(b) for b in range(math.ceil(total - _EPS))}
        | {c.start_beat for c in chords}
    )
    bounds = [b for b in bounds if b < total - _EPS]
    slots = []
    for idx, b in enumerate(bounds):
        end = bounds[idx + 1] if idx + 1 < len(bounds) else total
        vc = next(c for c in reversed(chords) if c.start_beat <= b + _EPS)
        in_bar = b % bar
        strong = abs(b - vc.start_beat) < _EPS or any(
            abs(in_bar - s) < _EPS for s in strong_offsets
        )
        slots.append((b, end - b, vc, strong))

    # 1. Skeleton: a chord tone on every strong slot, close to the last one.
    center = (_MELODY_LOW + _MELODY_HIGH) / 2
    pitch_at: dict[int, int] = {}
    prev: int | None = None
    repeats = 0
    for idx, (_b, _d, vc, strong) in enumerate(slots):
        if not strong:
            continue
        tones = set(vc.chord_pcs[:4])
        cands = _scale_tones(tones, _MELODY_LOW, _MELODY_HIGH)
        if prev is None:
            ranked = sorted(cands, key=lambda p: abs(p - center))
        else:
            ranked = sorted(cands, key=lambda p: abs(p - prev) + 0.15 * abs(p - center))
            if repeats >= 1:
                ranked = [p for p in ranked if p != prev] or ranked
        pick = rng.choices(ranked[:3], weights=[0.55, 0.3, 0.15][: len(ranked[:3])])[0]
        repeats = repeats + 1 if pick == prev else 0
        pitch_at[idx] = pick
        prev = pick

    # 2. Fill weak slots: passing tones toward the next strong note,
    #    a neighbour tone, or a hold (tie) of the previous note.
    line: list[list] = []  # [pitch, start, dur, velocity_scale]
    strong_idx = sorted(pitch_at)
    for idx, (b, d, vc, strong) in enumerate(slots):
        if strong:
            line.append([pitch_at[idx], b, d, 1.0])
            continue
        if not line:  # cannot happen: slot 0 is a chord start
            continue
        p = line[-1][0]
        later = [s for s in strong_idx if s > idx]
        if not later:
            line[-1][2] += d
            continue
        q = pitch_at[later[0]]
        scale_pcs = _chord_scale(key_scale, vc)
        if abs(q - p) >= 3:
            step = _scale_step(p, 1 if q > p else -1, scale_pcs)
            if step is not None and (q - step) * (q - p) > 0:
                line.append([step, b, d, 0.85])
            else:
                line[-1][2] += d
        elif rng.random() < 0.5:
            direction = rng.choice((1, -1))
            step = _scale_step(p, direction, scale_pcs)
            if step is None or step == q:
                step = _scale_step(p, -direction, scale_pcs)
            if step is not None and step != q:
                line.append([step, b, d, 0.85])
            else:
                line[-1][2] += d
        else:
            line[-1][2] += d

    hits = _fit_ceiling([tuple(h) for h in line], request.max_octave)
    return Part(
        name="melody",
        style="chord_tones",
        channel=MELODY_CHANNEL,
        notes=_hits_to_notes(hits, request, vel_rng, MELODY_CHANNEL),
    )


def _scale_step(pitch: int, direction: int, scale_pcs: set[int]) -> int | None:
    """The next scale tone up (direction=1) or down (-1), within a whole tone."""
    for delta in (1, 2):
        cand = pitch + direction * delta
        if cand % 12 in scale_pcs:
            return cand
    return None
