"""
Harmonic analysis of existing MIDI: key, chords with timing, Roman numerals.

The pipeline is deliberately small and built on theory.py's vocabulary so
that what it emits is exactly what Midison parses:

1. Read notes (mido), skipping the GM drum channel.
2. Cut time into windows on a beat grid plus any off-grid block attacks.
3. Segment the windows with dynamic programming: each candidate segment is
   scored by how well its duration-weighted pitch classes fit the best chord
   template, minus a per-chord cost, plus a bonus for boundaries on bar lines
   and on block attacks that change the chord. This handles block chords,
   strums, comping rhythms and one-note-at-a-time arpeggios alike.
4. Detect the key: Krumhansl-Kessler profile correlation, re-ranked by how
   diatonic the detected chords are and whether the progression starts or
   ends on that tonic.
5. Render each chord as a numeral in that key (chordtypes.numeral_for).
"""

from __future__ import annotations

import bisect
import itertools
import math
from dataclasses import dataclass, field
from pathlib import Path

import mido

from midison.chordtypes import (
    CHORD_TYPES,
    LETTERS,
    Chord,
    ChordType,
    chord_symbol,
    key_name,
    numeral_for,
)
from midison.theory import (
    MODE_INTERVALS,
    NOTE_TO_PITCH_CLASS,
    parse_pitch_class,
    pitch_class_name,
    scale_pitch_classes,
)

DRUM_CHANNEL = 9

# Krumhansl-Kessler key profiles.
_KK_MAJOR = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
_KK_MINOR = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)

# Segmentation tuning (units: beats of fit). See module docstring.
_CHORD_COST = 1.0
_BAR_BONUS = 0.3
_HALF_BAR_BONUS = 0.15
_BLOCK_CHANGE_BONUS = 1.0
_MAX_SEGMENT_WINDOWS = 16
_ONSET_CLUSTER_BEATS = 0.08
_SNAP_BEATS = 0.1


@dataclass(frozen=True)
class NoteEvent:
    pitch: int
    start: float  # beats
    end: float  # beats
    part: int = 0  # track/channel the note came from; see _chord_parts


@dataclass
class AnalyzedChord:
    numeral: str
    chord_name: str
    start_beat: float
    duration_beats: float
    inversion: int
    bass: str
    root: str
    quality: str  # chord type name, e.g. 'min7'
    pitch_classes: list[str]

    def to_dict(self) -> dict:
        return {
            "numeral": self.numeral,
            "chord_name": self.chord_name,
            "start_beat": self.start_beat,
            "duration_beats": self.duration_beats,
            "inversion": self.inversion,
            "bass": self.bass,
            "root": self.root,
            "quality": self.quality,
            "pitch_classes": self.pitch_classes,
        }


@dataclass
class AnalysisResult:
    key_center: str
    scale_type: str
    key_confidence: float
    alternative_keys: list[dict]
    chords: list[AnalyzedChord]
    bpm: float | None = None
    time_signature: str = "4/4"
    source: str | None = None
    notes_analyzed: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def progression(self) -> str:
        """Plain numerals joined with ' - ': ready for suggest_next_chord."""
        return " - ".join(c.numeral for c in self.chords)

    @property
    def progression_with_durations(self) -> str:
        return " - ".join(
            f"{c.numeral}:{_fmt_beats(c.duration_beats)}" for c in self.chords
        )

    def to_dict(self) -> dict:
        chords = []
        for c in self.chords:
            entry = {"numeral": c.numeral, "duration_beats": c.duration_beats}
            if c.inversion:
                entry["inversion"] = c.inversion
            chords.append(entry)
        return {
            "source": self.source,
            "key_center": self.key_center,
            "scale_type": self.scale_type,
            "key_confidence": round(self.key_confidence, 3),
            "alternative_keys": self.alternative_keys,
            "bpm": self.bpm,
            "time_signature": self.time_signature,
            "notes_analyzed": self.notes_analyzed,
            "progression": self.progression,
            "progression_with_durations": self.progression_with_durations,
            "chords": chords,
            "analysis": [c.to_dict() for c in self.chords],
            "warnings": self.warnings,
        }


def _fmt_beats(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:g}"


# ---------------------------------------------------------------------------
# MIDI input
# ---------------------------------------------------------------------------


@dataclass
class MidiContents:
    notes: list[NoteEvent]
    bpm: float | None
    time_signature: str


def read_midi_notes(path: str | Path) -> MidiContents:
    """Read every pitched note from a .mid file, in beats."""
    path = Path(path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"MIDI file not found: {path}")
    mid = mido.MidiFile(path)
    tpb = mid.ticks_per_beat
    bpm: float | None = None
    time_sig = "4/4"
    open_notes: dict[tuple[int, int], list[int]] = {}
    notes: list[NoteEvent] = []
    for track_index, track in enumerate(mid.tracks):
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.type == "set_tempo" and bpm is None:
                bpm = round(mido.tempo2bpm(msg.tempo), 3)
            elif msg.type == "time_signature" and tick == 0:
                time_sig = f"{msg.numerator}/{msg.denominator}"
            elif msg.type in ("note_on", "note_off"):
                if msg.channel == DRUM_CHANNEL:
                    continue
                k = (msg.channel, msg.note)
                if msg.type == "note_on" and msg.velocity > 0:
                    open_notes.setdefault(k, []).append(tick)
                elif open_notes.get(k):
                    start = open_notes[k].pop(0)
                    if tick > start:
                        notes.append(
                            NoteEvent(
                                msg.note,
                                start / tpb,
                                tick / tpb,
                                part=track_index * 16 + msg.channel,
                            )
                        )
    notes.sort(key=lambda n: (n.start, n.pitch))
    return MidiContents(notes=notes, bpm=bpm, time_signature=time_sig)


def _max_polyphony(notes: list[NoteEvent]) -> int:
    events = sorted([(n.start, 1) for n in notes] + [(n.end, -1) for n in notes])
    level = peak = 0
    for _, delta in events:  # ends sort before starts at the same time
        level += delta
        peak = max(peak, level)
    return peak


def _chord_parts(notes: list[NoteEvent]) -> tuple[list[NoteEvent], int]:
    """
    Keep the parts that play chords, dropping single-line parts.

    A bassline or a melody adds passing tones and pedal notes that blur the
    harmony, so when a file has at least one part that sounds three or more
    notes at once, only those parts are read for chords. A file made only of
    single lines is read whole. Returns the notes kept and how many parts
    were dropped.
    """
    by_part: dict[int, list[NoteEvent]] = {}
    for n in notes:
        by_part.setdefault(n.part, []).append(n)
    if len(by_part) < 2:
        return notes, 0
    chordal = {p for p, ns in by_part.items() if _max_polyphony(ns) >= 3}
    if not chordal or len(chordal) == len(by_part):
        return notes, 0
    kept = [n for n in notes if n.part in chordal]
    return kept, len(by_part) - len(chordal)


# ---------------------------------------------------------------------------
# Chord fitting
# ---------------------------------------------------------------------------

_MISSING_PENALTY = {0: 0.3, 3: 0.2, 4: 0.2, 7: 0.05}
_DEFAULT_MISSING = 0.15
_COMPLEXITY = 0.02
_BASS_ROOT_BONUS = 0.1
_PRESENT = 0.08  # share of a segment's weight below which a pc counts as absent


@dataclass(frozen=True)
class _Fit:
    score: float  # per beat, ~1.0 for a perfect fit
    chord: Chord | None


def _best_chord(weights: list[float], bass_pc: int | None, max_tones: int = 7) -> _Fit:
    total = sum(weights)
    if total <= 0:
        return _Fit(0.0, None)
    w = [x / total for x in weights]
    present = [pc for pc in range(12) if w[pc] >= _PRESENT]
    best = _Fit(-math.inf, None)
    for root in present:
        for ctype in CHORD_TYPES:
            if len(ctype.intervals) > max_tones:
                continue
            s = _template_score(w, root, ctype, bass_pc)
            if s > best.score:
                best = _Fit(s, Chord(root, ctype))
    return best


def _template_score(
    w: list[float], root: int, ctype: ChordType, bass_pc: int | None
) -> float:
    covered = 0.0
    missing = 0.0
    for iv in ctype.intervals:
        x = w[(root + iv) % 12]
        covered += x
        if x < _PRESENT:
            missing += _MISSING_PENALTY.get(iv, _DEFAULT_MISSING)
    score = covered - (1.0 - covered) - missing - _COMPLEXITY * len(ctype.intervals)
    if bass_pc == root:
        score += _BASS_ROOT_BONUS
    return score


# ---------------------------------------------------------------------------
# Segmentation
# ---------------------------------------------------------------------------


def _block_attacks(notes: list[NoteEvent]) -> list[tuple[float, frozenset[int]]]:
    """Times where three or more notes start together (strums included)."""
    attacks: list[tuple[float, frozenset[int]]] = []
    group: list[NoteEvent] = []
    for n in sorted(notes, key=lambda n: n.start):
        if group and n.start - group[-1].start > _ONSET_CLUSTER_BEATS:
            if len({g.pitch for g in group}) >= 3:
                attacks.append((group[0].start, frozenset(g.pitch % 12 for g in group)))
            group = []
        group.append(n)
    if len({g.pitch for g in group}) >= 3:
        attacks.append((group[0].start, frozenset(g.pitch % 12 for g in group)))
    return attacks


def _boundaries(
    notes: list[NoteEvent],
    attacks: list[tuple[float, frozenset[int]]],
    resolution: float,
) -> list[float]:
    start = min(n.start for n in notes)
    end = max(n.end for n in notes)
    first = math.floor(start / resolution + 1e-9) * resolution
    points = set()
    t = first
    while t < end - 1e-9:
        points.add(round(t, 6))
        t += resolution
    for at, _ in attacks:
        nearest = round(at / resolution) * resolution
        if abs(at - nearest) > _SNAP_BEATS:
            points.add(round(at, 6))
    points.add(round(end, 6))
    return sorted(points)


def _segment(
    notes: list[NoteEvent], resolution: float, bar_beats: float
) -> list[tuple[float, float, Chord, int | None]]:
    attacks = _block_attacks(notes)
    bounds = _boundaries(notes, attacks, resolution)
    n_win = len(bounds) - 1

    # Per-window pitch-class weights, lowest pitch, and the most pitch
    # classes sounding at once. Extended chords (five or more tones) are only
    # considered where at least four tones sound together; otherwise a long
    # arpeggio would read as one 13th chord.
    win_w = [[0.0] * 12 for _ in range(n_win)]
    win_low: list[int | None] = [None] * n_win
    win_notes: list[list[NoteEvent]] = [[] for _ in range(n_win)]
    for note in notes:
        first = max(0, bisect.bisect_right(bounds, note.start) - 1)
        for i in range(first, n_win):
            a, b = bounds[i], bounds[i + 1]
            if a >= note.end:
                break
            overlap = min(note.end, b) - max(note.start, a)
            if overlap <= 0:
                continue
            win_w[i][note.pitch % 12] += overlap
            win_notes[i].append(note)
            if overlap >= min(0.25, (b - a) * 0.5) and (
                win_low[i] is None or note.pitch < win_low[i]
            ):
                win_low[i] = note.pitch
    win_simul = [
        max(
            (
                len({m.pitch % 12 for m in ns if m.start <= t < m.end})
                for t in {max(bounds[i], n.start) for n in ns}
            ),
            default=0,
        )
        for i, ns in enumerate(win_notes)
    ]

    # Boundary bonuses: bar lines, half bars, and block attacks that change
    # the chord (not repeats of the previous attack, as in a comping groove).
    bonus = [0.0] * len(bounds)
    attack_sets: dict[int, frozenset[int]] = {}
    for at, pcs in attacks:
        idx = min(range(len(bounds)), key=lambda i: abs(bounds[i] - at))
        if abs(bounds[idx] - at) <= _SNAP_BEATS:
            attack_sets.setdefault(idx, pcs)
    prev_set: frozenset[int] | None = None
    for i in range(len(bounds)):
        t = bounds[i]
        if _on_grid(t, bar_beats):
            bonus[i] += _BAR_BONUS
        elif _on_grid(t, bar_beats / 2):
            bonus[i] += _HALF_BAR_BONUS
        if i in attack_sets:
            if prev_set is not None and attack_sets[i] != prev_set:
                bonus[i] += _BLOCK_CHANGE_BONUS
            prev_set = attack_sets[i]

    # DP over windows.
    best = [-math.inf] * (n_win + 1)
    back = [0] * (n_win + 1)
    fits: dict[tuple[int, int], tuple[_Fit, int | None]] = {}
    best[0] = 0.0
    for j in range(1, n_win + 1):
        weights = [0.0] * 12
        low: int | None = None
        simul = 0
        for i in range(j - 1, max(-1, j - 1 - _MAX_SEGMENT_WINDOWS), -1):
            for pc in range(12):
                weights[pc] += win_w[i][pc]
            if win_low[i] is not None and (low is None or win_low[i] < low):
                low = win_low[i]
            simul = max(simul, win_simul[i])
            fit = _best_chord(
                weights, None if low is None else low % 12, 7 if simul >= 4 else 4
            )
            dur = bounds[j] - bounds[i]
            seg = (fit.score if fit.chord else 0.0) * dur - _CHORD_COST
            total = best[i] + seg + (bonus[i] if i > 0 else 0.0)
            if total > best[j]:
                best[j] = total
                back[j] = i
                fits[(i, j)] = (fit, low)

    segments: list[tuple[float, float, Chord, int | None]] = []
    j = n_win
    while j > 0:
        i = back[j]
        fit, low = fits[(i, j)]
        if fit.chord is not None:  # silent stretches are absorbed below
            segments.append((bounds[i], bounds[j], fit.chord, low))
        j = i
    segments.reverse()

    # Merge silences and repeats: each chord lasts until the next one starts.
    merged: list[list] = []
    for start, end, chord, low in segments:
        if merged and merged[-1][2] == chord:
            merged[-1][1] = end
            continue
        if merged:
            merged[-1][1] = start
        merged.append([start, end, chord, low])
    return [tuple(m) for m in merged]


def _on_grid(t: float, step: float) -> bool:
    if step <= 0:
        return False
    q = t / step
    return abs(q - round(q)) < 1e-6


# ---------------------------------------------------------------------------
# Key detection
# ---------------------------------------------------------------------------


def _correlation(a: list[float], b: tuple[float, ...]) -> float:
    ma = sum(a) / 12
    mb = sum(b) / 12
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True))
    da = math.sqrt(sum((x - ma) ** 2 for x in a))
    db = math.sqrt(sum((y - mb) ** 2 for y in b))
    if da == 0 or db == 0:
        return 0.0
    return num / (da * db)


def _mode_profile(mode: str) -> tuple[float, ...]:
    if mode in ("major", "ionian"):
        return _KK_MAJOR
    if mode in ("minor", "aeolian"):
        return _KK_MINOR
    scale = MODE_INTERVALS[mode]
    prof = [1.0] * 12
    for iv in scale:
        prof[iv] = 3.0
    prof[0] = 6.0
    prof[scale[4]] = 4.5
    return tuple(prof)


def _key_scores(
    hist: list[float],
    segments: list[tuple[float, float, Chord, int | None]],
    candidates: list[tuple[int, str]],
) -> list[tuple[float, float, int, str]]:
    """Return (score, profile correlation, tonic, mode), best first."""
    total = sum(e - s for s, e, _, _ in segments) or 1.0
    scored = []
    for tonic, mode in candidates:
        prof = _mode_profile(mode)
        rotated = [prof[(pc - tonic) % 12] for pc in range(12)]
        corr = _correlation(hist, tuple(rotated))
        scale = set(scale_pitch_classes(tonic, mode))
        if mode in ("minor", "aeolian"):
            scale.add((tonic + 11) % 12)  # harmonic-minor leading tone
        diatonic = (
            sum(e - s for s, e, c, _ in segments if c.pitch_classes <= scale) / total
        )
        tonic_quality = "m" if MODE_INTERVALS[mode][2] == 3 else "M"

        def is_tonic(c: Chord, tonic=tonic, tq=tonic_quality) -> bool:
            return c.root == tonic and c.type.quality == tq

        first, last = segments[0][2], segments[-1][2]
        score = corr + 0.5 * diatonic
        score += 0.4 * is_tonic(first) + 0.3 * is_tonic(last)
        for (_, _, a, _), (_, _, b, _) in itertools.pairwise(segments):
            if a.root == (tonic + 7) % 12 and a.type.dominant and is_tonic(b):
                score += 0.15
        scored.append((score, corr, tonic, mode))
    scored.sort(key=lambda x: -x[0])
    return scored


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def analyze_notes(
    notes: list[NoteEvent],
    key_center: str | None = None,
    scale_type: str | None = None,
    resolution_beats: float = 1.0,
    time_signature: str = "4/4",
) -> AnalysisResult:
    """Analyse a list of notes (times in beats)."""
    notes = [n for n in notes if n.end > n.start]
    if not notes:
        raise ValueError("Nothing to analyse: no notes found")
    if resolution_beats <= 0:
        raise ValueError("resolution_beats must be positive")
    if scale_type is not None and scale_type not in MODE_INTERVALS:
        raise ValueError(
            f"Invalid scale_type: {scale_type!r}. Valid options: {sorted(MODE_INTERVALS)}"
        )
    tonic_forced = parse_pitch_class(key_center) if key_center is not None else None
    notes_in = len(notes)
    notes, dropped_parts = _chord_parts(notes)

    num, den = (int(x) for x in time_signature.split("/"))
    bar_beats = num * 4 / den

    segments = _segment(notes, resolution_beats, bar_beats)

    hist = [0.0] * 12
    for n in notes:
        hist[n.pitch % 12] += n.end - n.start

    tonics = [tonic_forced] if tonic_forced is not None else list(range(12))
    modes = [scale_type] if scale_type is not None else ["major", "minor"]
    ranked = _key_scores(hist, segments, [(t, m) for t in tonics for m in modes])
    _, corr, tonic, mode = ranked[0]
    if key_center is not None:
        key = key_center[0].upper() + key_center[1:]
    else:
        key = key_name(tonic, mode)

    chords: list[AnalyzedChord] = []
    for idx, (start, end, chord, low) in enumerate(segments):
        next_root = segments[idx + 1][2].root if idx + 1 < len(segments) else None
        rendered = numeral_for(chord, key, mode, next_root=next_root)
        bass_pc = low % 12 if low is not None else chord.root
        chords.append(
            AnalyzedChord(
                numeral=rendered.numeral,
                chord_name=chord_symbol(chord, key, rendered),
                start_beat=round(start, 4),
                duration_beats=round(end - start, 4),
                inversion=_inversion(chord, bass_pc),
                bass=_spell_pc(bass_pc, key, mode),
                root=_spell_pc(chord.root, key, mode),
                quality=chord.type.name,
                pitch_classes=[
                    _spell_pc((chord.root + iv) % 12, key, mode)
                    for iv in sorted(chord.type.intervals)
                ],
            )
        )

    alternatives = [
        {
            "key_center": key_name(t, m),
            "scale_type": m,
            "score": round(s, 3),
        }
        for s, _, t, m in ranked[1:4]
    ]
    warnings = []
    if dropped_parts:
        warnings.append(
            f"Read chords from the chord part(s) only; ignored {dropped_parts} "
            "single-line part(s) such as a bassline or melody."
        )
    if any(c.quality == "dim7" for c in chords):
        warnings.append(
            "Fully-diminished sevenths are written '°7', which Midison generates "
            "as half-diminished."
        )
    return AnalysisResult(
        key_center=key,
        scale_type=mode,
        key_confidence=max(0.0, min(1.0, corr)),
        alternative_keys=alternatives,
        chords=chords,
        time_signature=time_signature,
        notes_analyzed=notes_in,
        warnings=warnings,
    )


def analyze_midi_file(
    path: str | Path,
    key_center: str | None = None,
    scale_type: str | None = None,
    resolution_beats: float = 1.0,
) -> AnalysisResult:
    """Analyse a .mid file: key, chords with timing, and Roman numerals."""
    contents = read_midi_notes(path)
    if not contents.notes:
        raise ValueError(f"Nothing to analyse: no notes found in {path}")
    result = analyze_notes(
        contents.notes,
        key_center=key_center,
        scale_type=scale_type,
        resolution_beats=resolution_beats,
        time_signature=contents.time_signature,
    )
    result.bpm = contents.bpm
    result.source = str(Path(path).expanduser())
    return result


def _inversion(chord: Chord, bass_pc: int) -> int:
    iv = (bass_pc - chord.root) % 12
    if iv == 0:
        return 0
    if iv in (3, 4):
        return 1
    if iv in (6, 7, 8):
        return 2
    if iv in (9, 10, 11) and chord.type.has_seventh:
        return 3
    return 0


def _spell_pc(pc: int, key: str, mode: str) -> str:
    key_letter = LETTERS.index(key[0].upper())
    scale = scale_pitch_classes(parse_pitch_class(key), mode)
    if pc in scale:
        letter = LETTERS[(key_letter + scale.index(pc)) % 7]
        diff = (pc - NOTE_TO_PITCH_CLASS[letter] + 6) % 12 - 6
        acc = {0: "", 1: "#", -1: "b"}.get(diff)
        if acc is not None:
            return letter + acc
    flats = "b" in key or key in ("F",) or mode in ("minor", "aeolian", "dorian")
    return pitch_class_name(pc, prefer_flats=flats)
