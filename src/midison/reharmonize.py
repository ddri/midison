"""
Reharmonization: alternative versions of a progression by named technique.

Each technique rewrites the progression in pitch space (root + chord type),
then renders the changed chords back into Midison numerals in the same key,
so every result is valid input to generate_midi_progression. Unchanged
chords keep the numeral exactly as written. Techniques that would not
change anything are left out of the results.

Durations are preserved: where a technique adds chords (ii-V insertion,
secondary dominants, the backdoor split, Coltrane cycles) it takes the time
from the chord(s) it replaces or precedes, so a 16-beat loop stays 16 beats.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from midison.chordtypes import (
    Chord,
    chord_from_numeral,
    chord_symbol,
    chord_type,
    numeral_for,
)
from midison.cli import parse_progression_string
from midison.theory import MODE_INTERVALS, parse_pitch_class, scale_pitch_classes


@dataclass
class _Slot:
    numeral: str | None  # original text, kept for unchanged chords
    chord: Chord | None  # None when the shape is outside the vocabulary
    duration: float
    changed: bool = False


@dataclass
class Reharmonization:
    technique: str
    title: str
    explanation: str
    mood_descriptor: str
    chords: list[dict]
    chord_names: list[str]
    changed: list[int]

    @property
    def progression(self) -> str:
        if all(c["duration_beats"] == 4.0 for c in self.chords):
            return " - ".join(c["numeral"] for c in self.chords)
        return " - ".join(
            f"{c['numeral']}:{_fmt(c['duration_beats'])}" for c in self.chords
        )

    def to_dict(self) -> dict:
        return {
            "technique": self.technique,
            "title": self.title,
            "explanation": self.explanation,
            "mood_descriptor": self.mood_descriptor,
            "progression": self.progression,
            "chords": self.chords,
            "chord_names": self.chord_names,
            "changed_indices": self.changed,
        }


def _fmt(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:g}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _new(root: int, type_name: str, duration: float) -> _Slot:
    return _Slot(None, Chord(root % 12, chord_type(type_name)), duration, True)


def _is_dominant_seventh(c: Chord | None) -> bool:
    return c is not None and c.type.dominant and c.type.has_seventh


def _resolves_down_fifth(a: Chord | None, b: Chord | None) -> bool:
    return a is not None and b is not None and (a.root - 7) % 12 == b.root


def _is_target(c: Chord | None, scale: tuple[int, ...]) -> bool:
    """A chord worth approaching: diatonic root, not diminished, not a V7."""
    return (
        c is not None
        and c.root in scale
        and c.type.quality != "d"
        and not _is_dominant_seventh(c)
    )


def _is_tonic(c: Chord | None, tonic: int, quality: str) -> bool:
    return c is not None and c.root == tonic and c.type.quality == quality


def _split(duration: float, parts: int) -> list[float] | None:
    """Split on a half-beat grid; the last part takes the remainder."""
    share = math.floor(duration / parts * 2) / 2
    if share < 0.5:
        return None
    return [share] * (parts - 1) + [duration - share * (parts - 1)]


# ---------------------------------------------------------------------------
# Techniques: each takes the slots and key, returns new slots (or the same)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Ctx:
    tonic: int
    scale: tuple[int, ...]
    tonic_quality: str  # 'M' or 'm'


def _is_dominant_of(a: Chord | None, b: Chord | None, ctx: _Ctx) -> bool:
    """Already a dominant approach: a V7 of b, or the key's own V into I."""
    if a is None or not a.type.dominant or not _resolves_down_fifth(a, b):
        return False
    return a.type.has_seventh or a.root == (ctx.tonic + 7) % 12


def _tritone_sub(slots: list[_Slot], ctx: _Ctx) -> list[_Slot]:
    out = list(slots)
    for i, s in enumerate(slots[:-1]):
        nxt = slots[i + 1].chord
        if _is_dominant_seventh(s.chord) and _resolves_down_fifth(s.chord, nxt):
            # Keep unaltered extensions (9, 13); altered dominants become 7.
            name = s.chord.type.name
            name = name if name in ("dom7", "dom9", "dom13") else "dom7"
            out[i] = _new(s.chord.root + 6, name, s.duration)
    return out


def _backdoor(slots: list[_Slot], ctx: _Ctx) -> list[_Slot]:
    if ctx.tonic_quality != "M":
        return slots
    out: list[_Slot] = []
    i = 0
    n = len(slots)
    iv7, bvii7 = ctx.tonic + 5, ctx.tonic + 10
    while i < n:
        s = slots[i]
        nxt = slots[i + 1].chord if i + 1 < n else None
        nxt2 = slots[i + 2].chord if i + 2 < n else None
        is_ii = s.chord is not None and (
            s.chord.root == (ctx.tonic + 2) % 12 and s.chord.type.quality == "m"
        )
        if (
            is_ii
            and i + 2 < n
            and slots[i + 1].chord is not None
            and slots[i + 1].chord.root == (ctx.tonic + 7) % 12
            and slots[i + 1].chord.type.dominant
            and _is_tonic(nxt2, ctx.tonic, "M")
        ):
            out += [
                _new(iv7, "min7", s.duration),
                _new(bvii7, "dom7", slots[i + 1].duration),
            ]
            i += 2
            continue
        if (
            s.chord is not None
            and s.chord.root == (ctx.tonic + 7) % 12
            and s.chord.type.dominant
            and _is_tonic(nxt, ctx.tonic, "M")
        ):
            halves = _split(s.duration, 2) if s.duration >= 2 else None
            if halves:
                out += [_new(iv7, "min7", halves[0]), _new(bvii7, "dom7", halves[1])]
            else:
                out.append(_new(bvii7, "dom7", s.duration))
            i += 1
            continue
        out.append(s)
        i += 1
    return out


def _approach(
    slots: list[_Slot],
    ctx: _Ctx,
    make: Callable[[Chord, float], list[_Slot]],
) -> list[_Slot]:
    """Give the back half of each chord before a target to `make`'s approach."""
    out: list[_Slot] = []
    for i, s in enumerate(slots):
        nxt = slots[i + 1].chord if i + 1 < len(slots) else None
        if (
            nxt is not None
            and _is_target(nxt, ctx.scale)
            and not _is_dominant_of(s.chord, nxt, ctx)
            and s.duration >= 2
        ):
            half = s.duration / 2
            out.append(_Slot(s.numeral, s.chord, half, s.changed))
            out += make(nxt, half)
        else:
            out.append(s)
    return out


def _ii_v_insertion(slots: list[_Slot], ctx: _Ctx) -> list[_Slot]:
    def make(target: Chord, time: float) -> list[_Slot]:
        ii = "hdim7" if target.type.quality == "m" else "min7"
        return [
            _new(target.root + 2, ii, time / 2),
            _new(target.root + 7, "dom7", time / 2),
        ]

    return _approach(slots, ctx, make)


def _secondary_dominants(slots: list[_Slot], ctx: _Ctx) -> list[_Slot]:
    # First turn chords that already fall a fifth onto a target into
    # dominants (vi -> ii becomes V7/ii -> ii), then approach the remaining
    # non-tonic targets from a dominant taking the back half of the chord
    # before them.
    converted = list(slots)
    for i, s in enumerate(slots[:-1]):
        nxt = slots[i + 1].chord
        if (
            s.chord is not None
            and _is_target(nxt, ctx.scale)
            and nxt.root != ctx.tonic
            and _resolves_down_fifth(s.chord, nxt)
            and not s.chord.type.dominant
        ):
            converted[i] = _new(s.chord.root, "dom7", s.duration)

    out: list[_Slot] = []
    for i, s in enumerate(converted):
        # Eligibility is judged on the original chord: a vi turned into V7/ii
        # is still a vi worth approaching.
        nxt = slots[i + 1].chord if i + 1 < len(slots) else None
        if (
            nxt is not None
            and _is_target(nxt, ctx.scale)
            and nxt.root != ctx.tonic
            and not _is_dominant_of(s.chord, nxt, ctx)
            and s.duration >= 2
        ):
            half = s.duration / 2
            out.append(_Slot(s.numeral, s.chord, half, s.changed))
            out.append(_new(nxt.root + 7, "dom7", half))
        else:
            out.append(s)
    return out


_MAJOR_BORROWS = {
    # (root offset, type) -> (new root offset, new type): from parallel minor
    (5, "maj"): (5, "min"),
    (5, "maj7"): (5, "min7"),
    (5, "maj9"): (5, "min9"),
    (5, "dom7"): (5, "min7"),
    (2, "min"): (2, "dim"),
    (2, "min7"): (2, "hdim7"),
    (2, "min9"): (2, "hdim7"),
    (9, "min"): (8, "maj"),
    (9, "min7"): (8, "maj7"),
    (9, "min9"): (8, "maj9"),
    (4, "min"): (3, "maj"),
    (4, "min7"): (3, "maj7"),
}
_MINOR_BORROWS = {
    # from Dorian (IV, ii) and harmonic minor (V)
    (5, "min"): (5, "maj"),
    (5, "min7"): (5, "dom7"),
    (5, "min9"): (5, "dom9"),
    (7, "min"): (7, "maj"),
    (7, "min7"): (7, "dom7"),
    (2, "dim"): (2, "min"),
    (2, "hdim7"): (2, "min7"),
}


def _modal_interchange(slots: list[_Slot], ctx: _Ctx) -> list[_Slot]:
    table = _MAJOR_BORROWS if ctx.tonic_quality == "M" else _MINOR_BORROWS
    out = list(slots)
    for i, s in enumerate(slots):
        if s.chord is None:
            continue
        key = ((s.chord.root - ctx.tonic) % 12, s.chord.type.name)
        if key in table:
            off, name = table[key]
            out[i] = _new(ctx.tonic + off, name, s.duration)
    return out


def _coltrane(slots: list[_Slot], ctx: _Ctx) -> list[_Slot]:
    if ctx.tonic_quality != "M":
        return slots
    t = ctx.tonic
    out: list[_Slot] = []
    i = 0
    n = len(slots)

    def cycle(durations: list[float]) -> list[_Slot]:
        # V7/bVI - bVImaj7 - V7/III - IIImaj7 - V7: tonal centres a major
        # third apart (bVI, III, I), each reached by its own dominant.
        shapes = [
            (t + 3, "dom7"),
            (t + 8, "maj7"),
            (t + 11, "dom7"),
            (t + 4, "maj7"),
            (t + 7, "dom7"),
        ]
        return [
            _new(r, name, d) for (r, name), d in zip(shapes, durations, strict=True)
        ]

    while i < n:
        s = slots[i]
        nxt = slots[i + 1] if i + 1 < n else None
        nxt2 = slots[i + 2] if i + 2 < n else None

        def is_v(slot: _Slot | None) -> bool:
            return (
                slot is not None
                and slot.chord is not None
                and slot.chord.root == (t + 7) % 12
                and slot.chord.type.dominant
            )

        is_ii = s.chord is not None and (
            s.chord.root == (t + 2) % 12 and s.chord.type.quality == "m"
        )
        if (
            is_ii
            and is_v(nxt)
            and nxt2 is not None
            and _is_tonic(nxt2.chord, t, "M")
            and s.duration >= 1
            and nxt.duration >= 2
        ):
            v_parts = _split(nxt.duration, 4)
            if v_parts:
                half = s.duration / 2
                out.append(_Slot(s.numeral, s.chord, half, s.changed))
                out += cycle([half, *v_parts])
                i += 2
                continue
        if is_v(s) and nxt is not None and _is_tonic(nxt.chord, t, "M"):
            parts = _split(s.duration, 5)
            if parts:
                out += cycle(parts)
                i += 1
                continue
        out.append(s)
        i += 1
    return out


@dataclass(frozen=True)
class _Technique:
    fn: Callable[[list[_Slot], _Ctx], list[_Slot]]
    title: str
    explanation: str
    mood: str


TECHNIQUE_INFO: dict[str, _Technique] = {
    "tritone_sub": _Technique(
        _tritone_sub,
        "Tritone substitution",
        "Each resolving dominant is swapped for the dominant a tritone away, which "
        "shares its tritone and slides into the target by half step (V7 -> bII7).",
        "Sleek / Sophisticated",
    ),
    "backdoor": _Technique(
        _backdoor,
        "Backdoor ii-V",
        "The ii-V into the tonic becomes iv7 - bVII7, borrowed from the parallel "
        "minor, so the tonic arrives from a whole step below instead of a fifth above.",
        "Warm / Soulful",
    ),
    "ii_v_insertion": _Technique(
        _ii_v_insertion,
        "ii-V insertion",
        "Each arrival is prepared by its own ii-V (half-diminished before minor "
        "targets), taking the back half of the chord before it.",
        "Flowing / Jazz",
    ),
    "modal_interchange": _Technique(
        _modal_interchange,
        "Modal interchange",
        "Diatonic chords are swapped for their parallel-mode versions: in major, "
        "iv, iiø7, bIII and bVI from minor; in minor, Dorian IV and ii and the "
        "harmonic-minor V.",
        "Bittersweet / Cinematic",
    ),
    "secondary_dominants": _Technique(
        _secondary_dominants,
        "Secondary dominants",
        "Chords that fall a fifth become dominant sevenths, and other non-tonic "
        "arrivals get their own V7 in the back half of the chord before, "
        "briefly tonicizing each one.",
        "Bright / Driving",
    ),
    "coltrane": _Technique(
        _coltrane,
        "Coltrane substitution",
        "The dominant approach to the tonic is replaced by a cycle of key centres "
        "a major third apart (bVI, III, I), each with its own dominant, as in "
        "'Countdown' and 'Giant Steps'.",
        "Restless / Virtuosic",
    ),
}

TECHNIQUES: tuple[str, ...] = tuple(TECHNIQUE_INFO)


def reharmonize(
    progression: str,
    key_center: str = "C",
    scale_type: str = "major",
    techniques: Iterable[str] | None = None,
) -> list[Reharmonization]:
    """
    Return reharmonized versions of a progression, one per technique that applies.

    progression uses the CLI/suggest_next_chord syntax, e.g. 'ii7 - V7 - Imaj7'
    or 'ii7:2 - V7:2 - Imaj7:4'.
    """
    if scale_type not in MODE_INTERVALS:
        raise ValueError(
            f"Invalid scale_type: {scale_type!r}. Valid options: {sorted(MODE_INTERVALS)}"
        )
    tonic = parse_pitch_class(key_center)
    key = key_center[0].upper() + key_center[1:]
    selected = list(techniques) if techniques is not None else list(TECHNIQUES)
    for name in selected:
        if name not in TECHNIQUE_INFO:
            raise ValueError(
                f"Unknown technique: {name!r}. Valid options: {list(TECHNIQUES)}"
            )

    specs = parse_progression_string(progression)
    slots = [
        _Slot(
            s.numeral, chord_from_numeral(s.numeral, key, scale_type), s.duration_beats
        )
        for s in specs
    ]
    ctx = _Ctx(
        tonic=tonic,
        scale=scale_pitch_classes(tonic, scale_type),
        tonic_quality="m" if MODE_INTERVALS[scale_type][2] == 3 else "M",
    )

    results: list[Reharmonization] = []
    for name in selected:
        info = TECHNIQUE_INFO[name]
        new_slots = info.fn(slots, ctx)
        if not any(s.changed for s in new_slots):
            continue
        results.append(_render(name, info, new_slots, key, scale_type))
    return results


def _render(
    name: str,
    info: _Technique,
    new: list[_Slot],
    key: str,
    mode: str,
) -> Reharmonization:
    chords: list[dict] = []
    names: list[str] = []
    changed: list[int] = []
    for i, s in enumerate(new):
        nxt = new[i + 1].chord if i + 1 < len(new) else None
        if s.chord is not None:
            next_root = nxt.root if nxt is not None else None
            rendered = numeral_for(s.chord, key, mode, next_root=next_root)
            numeral = s.numeral if not s.changed else rendered.numeral
            names.append(chord_symbol(s.chord, key, rendered))
        else:
            numeral = s.numeral
            names.append(s.numeral)
        if s.changed:
            changed.append(i)
        chords.append({"numeral": numeral, "duration_beats": s.duration})
    return Reharmonization(
        technique=name,
        title=info.title,
        explanation=info.explanation,
        mood_descriptor=info.mood,
        chords=chords,
        chord_names=names,
        changed=changed,
    )
