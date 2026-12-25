"""
Command-line interface for midison: generate MIDI chord progressions directly.

Usage:
    midison "ii7 - V7 - Imaj7"
    midison "ii7:2 - V7:2 - Imaj7:4" -k G --bpm 100 --pattern arpeggio_up --voice-lead
    midison analyze sketch.mid
    midison reharmonize "ii7 - V7 - Imaj7" -k C --technique coltrane
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from midison import config
from midison.ableton import AbletonClient, install_ableton_osc
from midison.grooves import list_grooves
from midison.midi_writer import (
    ChordSpec,
    GenerationRequest,
    HumanizeSpec,
    PatternName,
    generate,
)
from midison.miditool import install_m4l_device, to_miditool_dict
from midison.parts import BASS_STYLES, PARTS_OUTPUTS
from midison.stream import stream_progression
from midison.theory import MODE_INTERVALS, parse_pitch_class, parse_roman_numeral
from midison.voicings import VoicingName

VALID_VOICINGS: tuple[VoicingName, ...] = (
    "close",
    "drop2",
    "drop3",
    "drop2and4",
    "spread",
)
VALID_PATTERNS: tuple[PatternName, ...] = tuple(list_grooves())
# Mirrors midison.reharmonize.TECHNIQUES (which imports this module).
REHARMONIZE_TECHNIQUES = (
    "tritone_sub",
    "backdoor",
    "ii_v_insertion",
    "modal_interchange",
    "secondary_dominants",
    "coltrane",
)


def parse_progression_string(
    prog_str: str,
    default_beats: float = 4.0,
    default_voicing: VoicingName = "close",
    default_pattern: PatternName = "block",
    default_rootless: bool = False,
) -> list[ChordSpec]:
    """
    Parse a progression string into a list of ChordSpecs.

    Tokens can be separated by whitespace, dashes ('-'), or commas (',').
    Each token may specify duration in beats using a colon suffix (e.g. 'ii7:2' or 'V7:2.5').
    """
    s = prog_str.strip()
    if not s:
        raise ValueError("Progression string cannot be empty")

    # Split on commas, dashes (outside of secondary chords like V/vi or accidentals like bVII), or whitespace
    # Replace comma or dash with space when used as a delimiter
    cleaned = re.sub(r"\s*,\s*|\s+-\s+|\s+", " ", s).strip()
    tokens = [t.strip() for t in cleaned.split(" ") if t.strip()]

    if not tokens:
        raise ValueError("No chord tokens found in progression")

    chords: list[ChordSpec] = []
    for i, tok in enumerate(tokens):
        if ":" in tok:
            numeral, dur_str = tok.rsplit(":", 1)
            try:
                duration = float(dur_str)
                if duration <= 0:
                    raise ValueError
            except ValueError:
                raise ValueError(f"Invalid duration '{dur_str}' in token '{tok}'")
        else:
            numeral = tok
            duration = default_beats

        # Validate Roman numeral syntax early
        try:
            parse_roman_numeral(numeral)
        except Exception as e:
            raise ValueError(f"Invalid Roman numeral '{numeral}' at chord {i + 1}: {e}")

        chords.append(
            ChordSpec(
                numeral=numeral,
                duration_beats=duration,
                voicing=default_voicing,
                rootless=default_rootless,
                pattern=default_pattern,
            )
        )

    return chords


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="midison",
        description="Generate MIDI chord progressions from Roman numeral analysis.",
    )
    parser.add_argument(
        "progression",
        nargs="?",
        default=None,
        help="Roman numeral progression string, e.g. 'ii7 - V7 - Imaj7' or 'ii7:2 - V7:2 - Imaj7:4'",
    )
    parser.add_argument(
        "-k",
        "--key",
        default="C",
        help="Tonic note name, e.g. C, F#, Bb, Eb (default: C)",
    )
    parser.add_argument(
        "-m",
        "--mode",
        dest="scale_type",
        default="major",
        choices=sorted(MODE_INTERVALS.keys()),
        help="Mode/scale of the key (default: major)",
    )
    parser.add_argument(
        "-b",
        "--bpm",
        type=int,
        default=None,
        help="Tempo in beats per minute (default: 120, or auto-synced from Ableton Live session)",
    )
    parser.add_argument(
        "-d",
        "--beats",
        type=float,
        default=4.0,
        help="Default duration in beats per chord when not specified via :beats (default: 4.0)",
    )
    parser.add_argument(
        "-v",
        "--voicing",
        default="close",
        choices=VALID_VOICINGS,
        help="Voicing transformation applied to chords (default: close)",
    )
    parser.add_argument(
        "-p",
        "--pattern",
        default="block",
        choices=VALID_PATTERNS,
        help="Playback rhythm pattern (default: block)",
    )
    parser.add_argument(
        "-r",
        "--rootless",
        action="store_true",
        help="Omit the root note from generated chords",
    )
    parser.add_argument(
        "-vl",
        "--voice-lead",
        action="store_true",
        help="Jointly optimize inversion and octave to minimize voice movement",
    )
    parser.add_argument(
        "-o",
        "--octave",
        type=int,
        default=3,
        help="Root octave register (default: 3)",
    )
    parser.add_argument(
        "--max-octave",
        type=int,
        default=5,
        help="Hard ceiling on chord register (default: 5)",
    )
    parser.add_argument(
        "--bass",
        choices=BASS_STYLES,
        default=None,
        help=(
            "Add a bassline that follows the chords (MIDI channel 2): root, root_fifth, "
            "octave, walking, or pedal (tonic held under every chord)"
        ),
    )
    parser.add_argument(
        "--melody",
        action="store_true",
        help="Add a simple seeded chord-tone topline (MIDI channel 3)",
    )
    parser.add_argument(
        "--parts-output",
        choices=PARTS_OUTPUTS,
        default="tracks",
        help=(
            "Write bass/melody as extra tracks in the same .mid (default) "
            "or as separate <name>_bass.mid / <name>_melody.mid files"
        ),
    )
    parser.add_argument(
        "--humanize",
        action="store_true",
        help="Apply default velocity and timing humanization",
    )
    parser.add_argument(
        "--velocity-range",
        type=int,
        default=0,
        help="Velocity deviation +/- range (default: 0)",
    )
    parser.add_argument(
        "--timing-ms",
        type=int,
        default=0,
        help="Timing deviation +/- in milliseconds (default: 0)",
    )
    parser.add_argument(
        "--base-velocity",
        type=int,
        default=80,
        help="Center velocity (default: 80)",
    )
    parser.add_argument(
        "-s",
        "--seed",
        type=int,
        help="Random seed for reproducible humanization",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Output directory (defaults to ~/.midison/config.json or ~/Music/midison/)",
    )
    parser.add_argument(
        "--play",
        "--stream",
        dest="stream",
        action="store_true",
        help="Stream notes in real-time to macOS virtual MIDI port ('Midison') or specified --port",
    )
    parser.add_argument(
        "--port",
        default="Midison",
        help="Target MIDI port for --play/--stream (default: 'Midison')",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Loop real-time playback continuously until Ctrl+C",
    )
    parser.add_argument(
        "--to-ableton",
        action="store_true",
        help="Inject clip directly into Ableton Live via AbletonOSC (zero drag-and-drop)",
    )
    parser.add_argument(
        "--track",
        type=int,
        default=None,
        help="Ableton Live track index for --to-ableton (default: active track in Live, or 0)",
    )
    parser.add_argument(
        "--clip",
        type=int,
        default=None,
        help="Ableton Live clip slot index for --to-ableton (default: active clip slot in Live, or 0)",
    )
    parser.add_argument(
        "--bass-track",
        type=int,
        default=None,
        help="Ableton track index for the bass part with --to-ableton (bass is not injected without it)",
    )
    parser.add_argument(
        "--melody-track",
        type=int,
        default=None,
        help="Ableton track index for the melody part with --to-ableton (melody is not injected without it)",
    )
    parser.add_argument(
        "--no-fire",
        dest="fire",
        action="store_false",
        default=True,
        help="Do not auto-play/fire the clip in Ableton after injection",
    )
    parser.add_argument(
        "--miditool-dict",
        action="store_true",
        help="Print Ableton Live 12 native live.miditool.out JSON note dictionary to stdout",
    )
    parser.add_argument(
        "--install-ableton-osc",
        action="store_true",
        help="Install AbletonOSC into Ableton's User Remote Scripts directory",
    )
    parser.add_argument(
        "--install-m4l",
        action="store_true",
        help="Install Midison Generator.amxd into Ableton Live 12 MIDI Tools",
    )
    parser.add_argument(
        "--suggest",
        action="store_true",
        help="Harmonic Navigator: suggest musically compelling next chords from current progression",
    )
    parser.add_argument(
        "--vibe",
        help="Generate progression from an emotional or genre vibe (e.g. 'melancholy_city_pop', 'dreamy_lofi_nostalgia')",
    )
    parser.add_argument(
        "--list-vibes",
        action="store_true",
        help="List all available emotional and genre vibes",
    )
    parser.add_argument(
        "--song",
        help="Generate a multi-section song arrangement by template ID (e.g. 'neo_soul', 'pop_anthem', 'city_pop')",
    )
    parser.add_argument(
        "--list-songs",
        action="store_true",
        help="List all available multi-section song templates",
    )
    parser.add_argument(
        "--analyze",
        metavar="MIDI_FILE",
        type=Path,
        help="Analyse a .mid file: key, chords with timing, and Roman numerals (key detected unless -k/-m given)",
    )
    parser.add_argument(
        "--resolution",
        type=float,
        default=1.0,
        help="Chord-change grid in beats for --analyze (default: 1.0)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print --analyze results as JSON",
    )
    parser.add_argument(
        "--reharmonize",
        action="store_true",
        help="Reharmonize the progression with named techniques (tritone sub, backdoor, Coltrane, ...)",
    )
    parser.add_argument(
        "--technique",
        action="append",
        choices=REHARMONIZE_TECHNIQUES,
        help="Limit --reharmonize to this technique (repeatable)",
    )
    parser.add_argument(
        "-f",
        "--filename",
        help="Output filename without .mid extension",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    raw_args = list(argv if argv is not None else sys.argv[1:])
    # Support positional subcommands seamlessly:
    # midison suggest "ii7 - V7" -> midison "ii7 - V7" --suggest
    # midison song neo_soul -> midison --song neo_soul
    # midison vibe melancholy_city_pop -> midison --vibe melancholy_city_pop
    if raw_args:
        subcmd = raw_args[0].lower()
        if subcmd == "suggest":
            raw_args = raw_args[1:] + ["--suggest"]
        elif subcmd == "song":
            raw_args = ["--song"] + raw_args[1:]
        elif subcmd == "vibe":
            raw_args = ["--vibe"] + raw_args[1:]
        elif subcmd in ("analyze", "analyse"):
            raw_args = ["--analyze"] + raw_args[1:]
        elif subcmd in ("reharmonize", "reharmonise", "reharm"):
            raw_args = raw_args[1:] + ["--reharmonize"]

    parser = build_parser()
    args = parser.parse_args(raw_args)

    if args.install_ableton_osc:
        try:
            installed_path = install_ableton_osc()
            print("\n✓ Installed AbletonOSC successfully to:")
            print(f"  {installed_path}")
            print("\nNext step in Ableton Live:")
            print("  1. Open Preferences / Settings (Cmd + ,)")
            print("  2. Go to 'Link, Tempo & MIDI'")
            print(
                "  3. Under 'Control Surface', select 'AbletonOSC' from the dropdown."
            )
            return 0
        except Exception as e:
            print(f"Error installing AbletonOSC: {e}", file=sys.stderr)
            return 1

    if args.install_m4l:
        try:
            installed_path = install_m4l_device()
            print("\n✓ Installed Midison Generator.amxd successfully to:")
            print(f"  {installed_path}")
            print("\nNext step in Ableton Live 12:")
            print("  1. Open the Piano Roll / Clip View on any MIDI clip.")
            print("  2. Click the 'Generators' tab.")
            print(
                "  3. Select 'Midison Generator' to compose chords and grooves directly inside Live!"
            )
            return 0
        except Exception as e:
            print(f"Error installing Max for Live MIDI tool: {e}", file=sys.stderr)
            return 1

    if args.list_vibes:
        from midison.vibes import list_all_vibes

        vibes = list_all_vibes()
        print("\n✨ Available Midison Emotion & Genre Vibes:")
        for v in vibes:
            tags = ", ".join(v.mood_tags)
            print(f"\n  • {v.title} [{v.vibe_id}]")
            print(f"    Mood:        {tags}")
            print(f"    Progression: {v.progression}")
            print(f"    Context:     {v.harmonic_context}")
            print(
                f"    Suggested:   {v.suggested_key} {v.suggested_scale} @ {v.suggested_bpm} BPM | Voicing: {v.suggested_voicing} | Groove: {v.suggested_groove}"
            )
        print()
        return 0

    if args.list_songs:
        from midison.song import list_song_templates

        templates = list_song_templates()
        print("\n🎵 Available Midison Multi-Section Song Templates:")
        for t in templates:
            print(
                f"\n  • {t.name} [{t.template_id}] - {t.recommended_bpm} BPM ({t.recommended_key} {t.recommended_scale})"
            )
            print(f"    {t.description}")
            for sec in t.sections:
                print(
                    f"      - {sec.name.replace('_', ' ').title():<12} {sec.progression} ({sec.voicing}, {sec.pattern})"
                )
        print()
        return 0

    if args.song:
        from midison.song import generate_song_arrangement, inject_song_into_ableton

        output_dir = args.output_dir or config.get_output_directory()
        try:
            custom_key = (
                args.key if any(k in raw_args for k in ("-k", "--key")) else None
            )
            custom_mode = (
                args.scale_type
                if any(m in raw_args for m in ("-m", "--mode"))
                else None
            )
            arrangement = generate_song_arrangement(
                template_id=args.song,
                key_center=custom_key,
                scale_type=custom_mode,
                bpm=args.bpm,
                output_dir=output_dir,
            )
        except Exception as e:
            print(f"Error generating song arrangement: {e}", file=sys.stderr)
            return 1

        print(f"\n🎵 Generated Song Arrangement: {arrangement.template.name}")
        print(
            f"  Key: {arrangement.key_center} {arrangement.scale_type} | Tempo: {arrangement.bpm} BPM | Total Beats: {arrangement.total_beats:.1f}\n"
        )
        for sec in arrangement.sections:
            plan = sec.section_plan
            print(f"  • {plan.name.replace('_', ' ').title():<12} {plan.progression}")
            print(
                f"    Notes: {sec.notes_count} | Beats: {sec.total_beats:.1f} | Voicing: {plan.voicing} | Groove: {plan.pattern}"
            )
            if sec.midi_path:
                print(f"    MIDI:  {sec.midi_path}")

        if args.to_ableton:
            client = AbletonClient()
            track_idx = args.track if args.track is not None else 0
            try:
                injected = inject_song_into_ableton(
                    arrangement, client=client, track_index=track_idx
                )
                print(
                    f"\n✓ Injected {len(injected)} sections directly into Ableton Live on Track {track_idx + 1}:"
                )
                for s in injected:
                    print(
                        f"  Scene {s['scene_index'] + 1} ({s['section_name'].title()}): {s['notes_count']} notes, {s['total_beats']:.1f} beats"
                    )
            except Exception as e:
                print(f"Error injecting song into Ableton Live: {e}", file=sys.stderr)
                return 1
        print()
        return 0

    key_given = any(k in raw_args for k in ("-k", "--key"))
    mode_given = any(m in raw_args for m in ("-m", "--mode"))

    if args.analyze:
        return _run_analyze(args, key_given, mode_given)

    if args.reharmonize:
        return _run_reharmonize(args)

    if args.suggest:
        if not args.progression:
            print(
                "Error: Progression required to suggest next chords. E.g. midison 'ii7 - V7' --suggest",
                file=sys.stderr,
            )
            return 1
        from midison.suggest import suggest_next_chords

        try:
            suggestions = suggest_next_chords(
                args.progression, key_center=args.key, scale_type=args.scale_type
            )
        except Exception as e:
            print(f"Error analyzing progression: {e}", file=sys.stderr)
            return 1

        print(
            f"\n🧭 Harmonic Navigator: Next Chord Suggestions for '{args.progression}' ({args.key} {args.scale_type}):\n"
        )
        header = f"  {'#':<3} {'Numeral':<10} {'Chord':<8} {'Pathway':<20} {'Mood':<26} {'Explanation'}"
        print(header)
        print("  " + "-" * 105)
        for i, s in enumerate(suggestions, 1):
            print(
                f"  {i:<3} {s.numeral:<10} {s.chord_name:<8} {s.pathway:<20} {s.mood_descriptor:<26} {s.explanation}"
            )
        print()
        return 0

    if args.vibe:
        from midison.vibes import find_vibes, get_vibe

        try:
            vibe_obj = get_vibe(args.vibe)
        except Exception:
            matches = find_vibes(args.vibe)
            if not matches:
                print(
                    f"Error: No vibe matching '{args.vibe}' found. Use --list-vibes to see options.",
                    file=sys.stderr,
                )
                return 1
            vibe_obj = matches[0]

        print(f"\n✨ Applying Vibe: {vibe_obj.title} ({vibe_obj.harmonic_context})")
        if not args.progression:
            args.progression = vibe_obj.progression
        if not any(k in raw_args for k in ("-k", "--key")):
            args.key = vibe_obj.suggested_key
        if not any(m in raw_args for m in ("-m", "--mode")):
            args.scale_type = vibe_obj.suggested_scale
        if args.bpm is None:
            args.bpm = vibe_obj.suggested_bpm
        if not any(v in raw_args for v in ("-v", "--voicing")):
            args.voicing = vibe_obj.suggested_voicing
        if not any(p in raw_args for p in ("-p", "--pattern")):
            args.pattern = vibe_obj.suggested_groove
        if not any(o in raw_args for o in ("-o", "--octave")):
            args.octave = vibe_obj.suggested_octave

    if not args.progression:
        parser.print_help()
        return 1

    try:
        parse_pitch_class(args.key)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    if args.voicing == "spread" and args.rootless:
        print(
            "Error: rootless cannot be combined with voicing: spread (spread requires a bass root).",
            file=sys.stderr,
        )
        return 1

    try:
        chords = parse_progression_string(
            args.progression,
            default_beats=args.beats,
            default_voicing=args.voicing,
            default_pattern=args.pattern,
            default_rootless=args.rootless,
        )
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    velocity_range = args.velocity_range
    timing_ms = args.timing_ms
    if args.humanize:
        if velocity_range == 0:
            velocity_range = 10
        if timing_ms == 0:
            timing_ms = 6

    humanize = HumanizeSpec(
        velocity_range=velocity_range,
        timing_ms=timing_ms,
        base_velocity=args.base_velocity,
    )

    bpm = args.bpm
    target_track = args.track
    target_clip = args.clip

    if args.to_ableton:
        client = AbletonClient()
        session_state = client.query_session_state()
        if getattr(session_state, "connected", False) is True:
            if target_track is None:
                target_track = session_state.selected_track
            if target_clip is None:
                target_clip = session_state.selected_scene
            if bpm is None:
                bpm = round(session_state.tempo)
            key_info = (
                f" | Live Key: {session_state.key_name} {session_state.scale_name}"
                if session_state.key_name
                else ""
            )
            print(
                f"\n⚡ Synced with Ableton Live: {session_state.tempo:.1f} BPM ({session_state.time_signature}){key_info}"
            )
            print(
                f"  Target: Track {target_track + 1} (idx {target_track}), Clip Slot {target_clip + 1} (idx {target_clip})"
            )
        else:
            if target_track is None:
                target_track = 0
            if target_clip is None:
                target_clip = 0
            if bpm is None:
                bpm = 120
            print(
                f"\nℹ Ableton Live session sync offline (using Track {target_track + 1} [idx {target_track}], Clip Slot {target_clip + 1} [idx {target_clip}])"
            )
    elif bpm is None:
        bpm = 120

    request = GenerationRequest(
        key_center=args.key,
        scale_type=args.scale_type,
        bpm=bpm,
        chords=chords,
        octave=args.octave,
        max_octave=args.max_octave,
        humanize=humanize,
        seed=args.seed,
        voice_lead=args.voice_lead,
        filename=args.filename,
        bass=args.bass,
        melody=args.melody,
        parts_output=args.parts_output,
    )

    if args.miditool_dict:
        import json

        payload = to_miditool_dict(request)
        print(json.dumps(payload, indent=2))
        return 0

    if args.to_ableton:
        client = AbletonClient()
        try:
            injected = client.inject_progression(
                request,
                track_index=target_track,
                clip_index=target_clip,
                fire=args.fire,
                sync_session=False,
                part_tracks={
                    name: track
                    for name, track in (
                        ("bass", args.bass_track),
                        ("melody", args.melody_track),
                    )
                    if track is not None
                },
            )
            print("\n✓ Injected directly into Ableton Live:")
            print(f"  Track:        Track {target_track + 1} (idx {target_track})")
            print(f"  Clip Slot:    Clip Slot {target_clip + 1} (idx {target_clip})")
            print(f"  Total Notes:  {injected['notes_count']}")
            print(f"  Duration:     {injected['total_beats']:.1f} beats")
            print(f"  Launched:     {'Yes' if args.fire else 'No'}")
            for name, track in injected.get("parts", {}).items():
                print(
                    f"  {name.capitalize() + ':':<13} Track {track + 1} (idx {track})"
                )
            for name in injected.get("parts_not_injected", []):
                print(
                    f"  {name.capitalize() + ':':<13} file only "
                    f"(pass --{name}-track to inject it)"
                )
        except Exception as e:
            print(f"Error injecting into Ableton Live: {e}", file=sys.stderr)
            return 1

    if args.stream:
        print(f"\n▶ Streaming live to MIDI port '{args.port}' ({request.bpm} BPM)...")
        if args.loop:
            print("  Looping continuously. Press Ctrl+C to stop.")
        try:
            stream_progression(request, port_name=args.port, loop=args.loop)
            print("✓ Finished streaming.")
        except KeyboardInterrupt:
            print("\n⏹ Stream stopped by user.")
        except Exception as e:
            print(f"Error streaming MIDI: {e}", file=sys.stderr)
            return 1

    output_dir = args.output_dir or config.get_output_directory()

    try:
        result = generate(request, output_dir)
    except Exception as e:
        print(f"Error generating MIDI: {e}", file=sys.stderr)
        return 1

    print("\n✓ Generated MIDI progression:")
    print(f"  File:     {result.filepath}")
    print(f"  Sidecar:  {result.sidecar_path}")
    print(
        f"  Details:  {args.key} {args.scale_type} | {request.bpm} BPM | {result.total_beats:.1f} beats total\n"
    )

    header = f"  {'#':<3} {'Numeral':<10} {'Start':<7} {'Dur':<6} {'Voicing':<10} {'Pattern':<12} {'Notes'}"
    print(header)
    print("  " + "-" * (len(header) + 10))
    for i, r in enumerate(result.resolved, 1):
        notes_str = " ".join(r["notes"])
        print(
            f"  {i:<3} {r['numeral']:<10} {r['start_beat']:<7.1f} {r['duration_beats']:<6.1f} "
            f"{r['voicing']:<10} {r.get('pattern', 'block'):<12} {notes_str}"
        )
    print()
    for part in result.parts:
        where = f"file {part['file']}" if "file" in part else f"track {part['track']}"
        print(
            f"  {part['name'].capitalize()} ({part['style']}, {where}, "
            f"channel {part['midi_channel']}): {' '.join(part['notes'])}"
        )
    if result.parts:
        print()
    return 0


def _run_analyze(args: argparse.Namespace, key_given: bool, mode_given: bool) -> int:
    from midison.analyze import analyze_midi_file

    try:
        result = analyze_midi_file(
            args.analyze,
            key_center=args.key if key_given else None,
            scale_type=args.scale_type if mode_given else None,
            resolution_beats=args.resolution,
        )
    except Exception as e:
        print(f"Error analysing MIDI: {e}", file=sys.stderr)
        return 1

    if args.json:
        import json

        print(json.dumps(result.to_dict(), indent=2))
        return 0

    tempo = f" | {result.bpm:g} BPM" if result.bpm else ""
    detected = "" if key_given else f" (confidence {result.key_confidence:.2f})"
    print(f"\n🔎 Analysis of {args.analyze}")
    print(
        f"  Key: {result.key_center} {result.scale_type}{detected}{tempo} | {result.time_signature}"
    )
    if result.alternative_keys and not key_given:
        alts = ", ".join(
            f"{k['key_center']} {k['scale_type']}" for k in result.alternative_keys
        )
        print(f"  Also plausible: {alts}")
    print(f"\n  Progression: {result.progression}\n")
    header = f"  {'#':<3} {'Numeral':<10} {'Chord':<10} {'Start':<7} {'Dur':<6} {'Bass':<5} {'Notes'}"
    print(header)
    print("  " + "-" * 60)
    for i, c in enumerate(result.chords, 1):
        print(
            f"  {i:<3} {c.numeral:<10} {c.chord_name:<10} {c.start_beat:<7g} "
            f"{c.duration_beats:<6g} {c.bass:<5} {' '.join(c.pitch_classes)}"
        )
    for w in result.warnings:
        print(f"\n  Note: {w}")
    print(
        f'\n  Next: midison suggest "{result.progression}" -k {result.key_center} -m {result.scale_type}\n'
    )
    return 0


def _run_reharmonize(args: argparse.Namespace) -> int:
    from midison.reharmonize import reharmonize

    if not args.progression:
        print(
            "Error: Progression required. E.g. midison reharmonize 'ii7 - V7 - Imaj7' -k C",
            file=sys.stderr,
        )
        return 1
    try:
        parse_pitch_class(args.key)
        results = reharmonize(
            args.progression,
            key_center=args.key,
            scale_type=args.scale_type,
            techniques=args.technique,
        )
    except Exception as e:
        print(f"Error reharmonizing progression: {e}", file=sys.stderr)
        return 1

    print(
        f"\n🎷 Reharmonizations of '{args.progression}' ({args.key} {args.scale_type}):"
    )
    if not results:
        print("\n  No technique applies to this progression.\n")
        return 0
    for r in results:
        print(f"\n  • {r.title} [{r.technique}] - {r.mood_descriptor}")
        print(f"    {r.progression}")
        print(f"    {' - '.join(r.chord_names)}")
        print(f"    {r.explanation}")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
