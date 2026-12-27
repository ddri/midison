"""
Chord vocabulary shared by the analyser and the reharmonizer.

Each chord type maps a pitch-class shape (intervals above the root) to the
Roman-numeral suffix Midison's parser understands and a lead-sheet symbol
suffix. Rendering a chord back into a numeral is the inverse of
``theory.parse_roman_numeral`` + ``theory.build_chord``: whatever
``numeral_for`` returns, built in the same key, gives the same root and
pitch classes (bar the fully-diminished seventh; see below).
"""

from __future__ import annotations

from dataclasses import dataclass

from midison.theory import (
    MODE_INTERVALS,
    MODE_TRIAD_QUALITIES,
    NOTE_TO_PITCH_CLASS,
    build_chord,
    parse_pitch_class,
    parse_roman_numeral,
    scale_pitch_classes,
)

ROMANS = ("I", "II", "III", "IV", "V", "VI", "VII")
LETTERS = ("C", "D", "E", "F", "G", "A", "B")


@dataclass(frozen=True)
class ChordType:
    name: str
    intervals: frozenset[int]  # pitch classes above the root, 0 included
    quality: str  # 'M' | 'm' | 'd' | 'A': decides the numeral's case
    numeral_suffix: str
    symbol_suffix: str
    dominant: bool = False  # major third + minor seventh (or a plain major triad)

    @property
    def has_seventh(self) -> bool:
        return len(self.intervals) >= 4


def _ct(name, ivs, quality, numeral_suffix, symbol_suffix, dominant=False):
    return ChordType(
        name, frozenset(ivs), quality, numeral_suffix, symbol_suffix, dominant
    )


# Note: the parser has no fully-diminished seventh ('°7' builds a
# half-diminished chord), so a detected dim7 renders as '°7' and regenerates
# as half-diminished. Everything else round-trips exactly.
CHORD_TYPES: tuple[ChordType, ...] = (
    _ct("maj", (0, 4, 7), "M", "", "", dominant=True),
    _ct("min", (0, 3, 7), "m", "", "m"),
    _ct("dim", (0, 3, 6), "d", "°", "dim"),
    _ct("aug", (0, 4, 8), "A", "+", "aug"),
    _ct("maj7", (0, 4, 7, 11), "M", "maj7", "maj7"),
    _ct("dom7", (0, 4, 7, 10), "M", "7", "7", dominant=True),
    _ct("min7", (0, 3, 7, 10), "m", "7", "m7"),
    _ct("hdim7", (0, 3, 6, 10), "d", "ø7", "m7b5"),
    _ct("dim7", (0, 3, 6, 9), "d", "°7", "dim7"),
    _ct("minmaj7", (0, 3, 7, 11), "m", "maj7", "m(maj7)"),
    _ct("dom7b5", (0, 4, 6, 10), "M", "7b5", "7b5", dominant=True),
    _ct("dom7b9", (0, 4, 7, 10, 1), "M", "7b9", "7b9", dominant=True),
    _ct("dom7s9", (0, 4, 7, 10, 3), "M", "7#9", "7#9", dominant=True),
    _ct("dom7s11", (0, 4, 7, 10, 6), "M", "7#11", "7#11", dominant=True),
    _ct("dom7b13", (0, 4, 7, 10, 8), "M", "7b13", "7b13", dominant=True),
    _ct("maj9", (0, 4, 7, 11, 2), "M", "maj9", "maj9"),
    _ct("dom9", (0, 4, 7, 10, 2), "M", "9", "9", dominant=True),
    _ct("min9", (0, 3, 7, 10, 2), "m", "9", "m9"),
    _ct("dom11", (0, 4, 7, 10, 2, 5), "M", "11", "11", dominant=True),
    _ct("min11", (0, 3, 7, 10, 2, 5), "m", "11", "m11"),
    _ct("maj13", (0, 4, 7, 11, 2, 5, 9), "M", "maj13", "maj13"),
    _ct("dom13", (0, 4, 7, 10, 2, 5, 9), "M", "13", "13", dominant=True),
    _ct("min13", (0, 3, 7, 10, 2, 5, 9), "m", "13", "m13"),
)

CHORD_TYPES_BY_NAME = {t.name: t for t in CHORD_TYPES}
_BY_INTERVALS = {t.intervals: t for t in CHORD_TYPES}


def chord_type(name: str) -> ChordType:
    return CHORD_TYPES_BY_NAME[name]


def identify_intervals(intervals: frozenset[int]) -> ChordType | None:
    """Exact lookup of a chord shape (intervals above the root, 0 included)."""
    return _BY_INTERVALS.get(frozenset(i % 12 for i in intervals))


@dataclass(frozen=True)
class Chord:
    """A chord as a root pitch class plus a type: the unit both modules work in."""

    root: int
    type: ChordType

    @property
    def pitch_classes(self) -> frozenset[int]:
        return frozenset((self.root + i) % 12 for i in self.type.intervals)


def chord_from_numeral(numeral: str, key_center: str, mode: str) -> Chord | None:
    """Resolve a numeral to a Chord, or None if its shape isn't in the vocabulary."""
    parsed = parse_roman_numeral(numeral)
    built = build_chord(parsed, parse_pitch_class(key_center), mode)
    ivs = frozenset((pc - built.root_pc) % 12 for pc in built.pitch_classes)
    ctype = identify_intervals(ivs)
    if ctype is None:
        return None
    return Chord(built.root_pc, ctype)


# ---------------------------------------------------------------------------
# Rendering: Chord + key -> Roman numeral and lead-sheet symbol
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RenderedNumeral:
    numeral: str
    degree: int  # 1..7 (of the secondary target's major scale when secondary)
    accidental: int
    secondary_of: int | None = None  # target degree in the home key


def _roman(degree: int, quality: str) -> str:
    r = ROMANS[degree - 1]
    return r if quality in ("M", "A") else r.lower()


def _diatonic_numeral(degree: int, mode: str) -> str:
    quality = MODE_TRIAD_QUALITIES[mode][degree - 1]
    return _roman(degree, quality)


def _degree_and_accidental(root: int, key_pc: int, mode: str, quality: str):
    scale = scale_pitch_classes(key_pc, mode)
    if root in scale:
        return scale.index(root) + 1, 0
    flat = (scale.index((root + 1) % 12) + 1, -1) if (root + 1) % 12 in scale else None
    sharp = (scale.index((root - 1) % 12) + 1, 1) if (root - 1) % 12 in scale else None
    if flat is None or sharp is None:
        return flat or sharp
    # Prefer the spelling that names the parallel-major degree: in C minor an
    # A root is #VI (the major-key sixth), not bVII; B is #vii°.
    major = scale_pitch_classes(key_pc, "major")
    for deg, acc in (sharp, flat):
        if major[deg - 1] == root:
            return deg, acc
    # Diminished chords read as raised leading tones (#iv°7); others as flats.
    return sharp if quality == "d" else flat


def numeral_for(
    chord: Chord,
    key_center: str,
    mode: str,
    next_root: int | None = None,
) -> RenderedNumeral:
    """
    Render a chord as a Roman numeral in Midison's grammar.

    A non-diatonic dominant-quality chord that resolves down a fifth to a
    diatonic, non-diminished degree other than the tonic reads as a
    secondary dominant ('V7/vi'); everything else reads relative to the key,
    with a b/# root accidental where needed ('bVII7', 'II7').
    """
    key_pc = parse_pitch_class(key_center)
    scale = scale_pitch_classes(key_pc, mode)
    ctype = chord.type

    if ctype.dominant:
        target = (chord.root + 5) % 12
        non_diatonic = not chord.pitch_classes <= set(scale)
        if target in scale and non_diatonic:
            target_degree = scale.index(target) + 1
            target_quality = MODE_TRIAD_QUALITIES[mode][target_degree - 1]
            resolves = next_root == target
            if target_degree != 1 and target_quality != "d" and resolves:
                head = "V" + ctype.numeral_suffix
                return RenderedNumeral(
                    f"{head}/{_diatonic_numeral(target_degree, mode)}",
                    degree=5,
                    accidental=0,
                    secondary_of=target_degree,
                )

    degree, accidental = _degree_and_accidental(chord.root, key_pc, mode, ctype.quality)
    prefix = {-1: "b", 0: "", 1: "#"}[accidental]
    numeral = prefix + _roman(degree, ctype.quality) + ctype.numeral_suffix
    return RenderedNumeral(numeral, degree=degree, accidental=accidental)


def spell_root(root: int, key_center: str, rendered: RenderedNumeral) -> str:
    """Letter-name a chord root from its numeral, so Db7 in C isn't C#7."""
    key_letter = LETTERS.index(key_center[0].upper())
    steps = rendered.degree - 1
    if rendered.secondary_of is not None:
        steps += rendered.secondary_of - 1
    letter = LETTERS[(key_letter + steps) % 7]
    diff = (root - NOTE_TO_PITCH_CLASS[letter] + 6) % 12 - 6
    acc = {0: "", 1: "#", -1: "b", 2: "##", -2: "bb"}.get(diff)
    if acc is None:  # pragma: no cover - only for exotic spellings
        return key_center
    return letter + acc


def chord_symbol(chord: Chord, key_center: str, rendered: RenderedNumeral) -> str:
    return spell_root(chord.root, key_center, rendered) + chord.type.symbol_suffix


# Major-key names prefer the common flat spellings; minor keys likewise.
MAJOR_KEY_NAMES = ("C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
MINOR_KEY_NAMES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "G#", "A", "Bb", "B")


def key_name(tonic_pc: int, mode: str) -> str:
    third = MODE_INTERVALS[mode][2]
    names = MINOR_KEY_NAMES if third == 3 else MAJOR_KEY_NAMES
    return names[tonic_pc % 12]
