"""
MCP server wrapping midison's MIDI generator.

Transport: stdio (for use from Claude Desktop or any MCP host).

Exposes:
  - generate_midi_progression: render a Roman numeral progression to MIDI.
  - set_output_directory: persist the output directory to ~/.midison/config.json.
  - analyze_midi: detect key, chords and Roman numerals in an existing .mid file.
  - reharmonize: alternative versions of a progression by named technique.
  (plus the Ableton, streaming, Harmonic Navigator, song and vibe tools below)
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from typing import Any

import jsonschema
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)

from midison import __version__, config
from midison.ableton import AbletonClient, install_ableton_osc
from midison.grooves import list_grooves
from midison.midi_writer import (
    ChordSpec,
    GenerationRequest,
    HumanizeSpec,
    generate,
)
from midison.miditool import install_m4l_device
from midison.parts import BASS_STYLES, PARTS_OUTPUTS
from midison.reharmonize import TECHNIQUE_INFO, TECHNIQUES
from midison.stream import stream_progression
from midison.theory import MODE_INTERVALS, parse_pitch_class

logger = logging.getLogger("midison.mcp")


# ---------------------------------------------------------------------------
# Tool schemas
# ---------------------------------------------------------------------------

GENERATE_MIDI_PROGRESSION_SCHEMA = {
    "type": "object",
    "required": ["key_center", "scale_type", "bpm", "chords"],
    "properties": {
        "key_center": {
            "type": "string",
            "description": "Tonic note name. Examples: 'C', 'F#', 'Bb', 'Eb'.",
        },
        "scale_type": {
            "type": "string",
            "enum": sorted(MODE_INTERVALS.keys()),
            "description": "Mode/scale of the key.",
        },
        "bpm": {
            "type": "integer",
            "minimum": 1,
            "maximum": 999,
            "description": "Tempo in beats per minute.",
        },
        "chords": {
            "type": "array",
            "minItems": 1,
            "description": (
                "Ordered list of chords. Each chord is a Roman numeral plus "
                "duration in beats. See the README for the supported numeral grammar."
            ),
            "items": {
                "type": "object",
                "required": ["numeral", "duration_beats"],
                "properties": {
                    "numeral": {
                        "type": "string",
                        "description": (
                            "Roman numeral with optional extensions/alterations/inversions. "
                            "Examples: 'I', 'ii7', 'V13', 'V7b9', 'V7/vi', 'iiø', 'bVII', "
                            "'vii°', 'III+', 'V64'."
                        ),
                    },
                    "duration_beats": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "description": "Duration of this chord in beats.",
                    },
                    "inversion": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 3,
                        "description": (
                            "Override inversion. 0 = root, 1 = first, 2 = second, "
                            "3 = third (only valid for seventh chords). Optional — if "
                            "the numeral itself encodes an inversion (e.g. 'V64'), "
                            "omit this."
                        ),
                    },
                    "voicing": {
                        "type": "string",
                        "enum": ["close", "drop2", "drop3", "drop2and4", "spread"],
                        "default": "close",
                        "description": (
                            "Voicing transformation applied to the chord. "
                            "'close' — stacked thirds, compact and clear. "
                            "'drop2' — second-from-top voice dropped an octave, slightly warmer. "
                            "'drop3' — third-from-top voice dropped an octave, fuller spread. "
                            "'drop2and4' — second and fourth from top dropped an octave, wide and open. "
                            "'spread' — root dropped an octave below the upper structure."
                        ),
                    },
                    "rootless": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Omit the root note from the chord. Only use this when a separate "
                            "bass instrument is playing the root — not appropriate for solo piano "
                            "or standalone DAW clips. Cannot be combined with voicing: spread."
                        ),
                    },
                    "pattern": {
                        "type": "string",
                        "enum": sorted(list_grooves()),
                        "default": "block",
                        "description": (
                            "Rhythmic playback pattern / comping groove for the chord notes. "
                            "'block' — all notes hit simultaneously and hold for full duration. "
                            "'strum' — notes onset with a slight staggered delay from bottom to top. "
                            "'arpeggio_up' / 'arpeggio_down' — sequential ascending / descending notes. "
                            "'charleston' — classic dotted-quarter (beat 1) + eighth stab (and-of-2) (Jazz, Neo-soul, House). "
                            "'four_on_floor' — quarter-note pulses with alternating accents (Indie rock, House piano). "
                            "'bossa' — Brazilian Bossa Nova syncopation with bass and offbeat stabs. "
                            "'tresillo' — 3+3+2 syncopation (Afrobeats, Latin, Pop). "
                            "'reggae_skank' — upbeat offbeat chops on the 'and' of the beat. "
                            "'waltz' — 3/4 meter groove: bass on 1, chord chops on 2 & 3. "
                            "'comp_syncopated' — syncopated pulses on beats 0.0, 1.5, 3.0."
                        ),
                    },
                },
            },
        },
        "octave": {
            "type": "integer",
            "minimum": 0,
            "maximum": 9,
            "default": 3,
            "description": (
                "Root octave in the theory engine's numbering: octave 4 = Ableton C3 "
                "(MIDI 60, middle C). Default 3 places the root one octave below middle C — "
                "a comfortable comping register below melody range. "
                "For most songwriting, stay between 2 and 4. "
                "Above 5 puts chords in melody territory."
            ),
        },
        "time_signature": {
            "type": "string",
            "default": "4/4",
            "description": "Time signature as 'N/D'. Examples: '4/4', '3/4', '6/8'.",
        },
        "humanize": {
            "type": "object",
            "description": "Optional velocity/timing humanization for a played-in feel.",
            "properties": {
                "velocity_range": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 127,
                    "default": 0,
                    "description": "Max +/- deviation from base_velocity per note.",
                },
                "timing_ms": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Max +/- timing deviation per note in milliseconds.",
                },
                "base_velocity": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 127,
                    "default": 80,
                    "description": "Center velocity. 80 is a comfortable mezzo-forte default.",
                },
            },
        },
        "seed": {
            "type": "integer",
            "description": (
                "Random seed for reproducible humanization. Omit for non-deterministic. "
                "Always set this when iterating on a request — same seed = same MIDI bytes."
            ),
        },
        "voice_lead": {
            "type": "boolean",
            "default": False,
            "description": (
                "When true, after each chord is built and voiced, the chord's "
                "inversion and octave register are jointly chosen to minimize "
                "voice motion from the previous chord. Preserves the per-chord "
                "voicing (drop2 stays drop2, etc.). Respects explicit inversions "
                "(e.g. 'V64' or inversion=2) — those are pinned and only the "
                "octave shift is optimized. Off by default; enabling it makes "
                "consecutive chords flow smoothly instead of jumping registers."
            ),
        },
        "max_octave": {
            "type": "integer",
            "minimum": 0,
            "maximum": 9,
            "default": 5,
            "description": (
                "Hard ceiling on chord register (Ableton convention). "
                "Any chord whose lowest note falls above this octave is shifted down "
                "by whole octaves until it is at or below max_octave. "
                "Applied after voice leading. Default 5 prevents runaway high voicings."
            ),
        },
        "filename": {
            "type": "string",
            "description": (
                "Output filename without the .mid extension. Auto-generated from "
                "key + progression + timestamp if omitted."
            ),
        },
        "prompt_context": {
            "type": "string",
            "description": (
                "Free-text description of what the user asked for. Written verbatim "
                "into the .md sidecar so the file is self-documenting in a DAW project."
            ),
        },
        "generation_notes": {
            "type": "string",
            "description": (
                "Free-text musical/harmonic notes about the choices made (voicing rationale, "
                "stylistic references, etc). Written verbatim into the .md sidecar."
            ),
        },
        "vibe": {
            "type": "string",
            "description": (
                "Optional emotion or genre vibe ID or search query (e.g. 'melancholy_city_pop', 'dreamy_lofi_nostalgia', 'dark_cinematic_tension'). "
                "When provided, automatically resolves the progression, scale, BPM, and groove if omitted."
            ),
        },
        "bass": {
            "type": "string",
            "enum": list(BASS_STYLES),
            "description": (
                "Add a bassline that follows the chords, on MIDI channel 2. Omit for no bass. "
                "'root' — the chord's bass note once per bar. "
                "'root_fifth' — half notes alternating bass note and fifth. "
                "'octave' — driving eighths jumping an octave (disco, house). "
                "'walking' — a note per beat with chord tones and an approach note "
                "(chromatic, scale step or dominant) into the next chord (jazz, swing). "
                "'pedal' — the key's tonic held under every chord. "
                "Every style except pedal plays slash basses ('IV/1', 'V/B') and named "
                "inversions ('I6', 'V64') on the downbeat. Pairs well with rootless: true."
            ),
        },
        "melody": {
            "type": "boolean",
            "default": False,
            "description": (
                "Add a simple sketch topline on MIDI channel 3: chord tones on strong "
                "beats, scale-wise passing or neighbour tones on weak beats. Seeded, "
                "so the same seed gives the same line. A starting idea, not a finished melody."
            ),
        },
        "parts_output": {
            "type": "string",
            "enum": list(PARTS_OUTPUTS),
            "default": "tracks",
            "description": (
                "Where bass/melody go in the file output: 'tracks' adds named tracks to the "
                "same .mid; 'files' writes '<name>_bass.mid' and '<name>_melody.mid' next to "
                "an unchanged chords .mid."
            ),
        },
    },
}

SUGGEST_NEXT_CHORD_SCHEMA = {
    "type": "object",
    "required": ["current_progression"],
    "properties": {
        "current_progression": {
            "type": "string",
            "description": "Current Roman numeral chord progression string, e.g. 'ii7 - V7' or 'Imaj7 - vi7'.",
        },
        "key_center": {
            "type": "string",
            "default": "C",
            "description": "Tonic note name, e.g. 'C', 'Eb', 'F#'.",
        },
        "scale_type": {
            "type": "string",
            "enum": sorted(MODE_INTERVALS.keys()),
            "default": "major",
            "description": "Scale/mode of the key.",
        },
    },
}

GENERATE_SONG_STRUCTURE_SCHEMA = {
    "type": "object",
    "required": ["template_id"],
    "properties": {
        "template_id": {
            "type": "string",
            "enum": [
                "neo_soul",
                "pop_anthem",
                "lofi_chill",
                "cinematic_minor",
                "city_pop",
            ],
            "description": "Curated multi-section song architecture template ID.",
        },
        "key_center": {
            "type": "string",
            "description": "Optional key center override (defaults to template's recommended key).",
        },
        "scale_type": {
            "type": "string",
            "enum": sorted(MODE_INTERVALS.keys()),
            "description": "Optional mode/scale override (defaults to template's recommended scale).",
        },
        "bpm": {
            "type": "integer",
            "minimum": 1,
            "maximum": 999,
            "description": "Optional tempo in BPM (defaults to template's recommended BPM).",
        },
        "to_ableton": {
            "type": "boolean",
            "default": False,
            "description": "Inject all sections directly into Ableton Live scenes (Scene 0=Verse, Scene 1=Pre, Scene 2=Chorus, Scene 3=Bridge).",
        },
        "track_index": {
            "type": "integer",
            "default": 0,
            "description": "Target Ableton Live track index for injection (default: 0).",
        },
    },
}

LIST_VIBES_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "Optional mood, genre, or keyword search query (e.g. 'city pop', 'lofi', 'dark', 'uplifting').",
        },
    },
}

SET_OUTPUT_DIRECTORY_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": (
                "Absolute or ~-prefixed directory path. Created on first write. "
                "Persisted to ~/.midison/config.json across server restarts."
            ),
        },
    },
    "required": ["path"],
}

GET_ABLETON_SESSION_STATE_SCHEMA = {
    "type": "object",
    "properties": {
        "timeout": {
            "type": "number",
            "default": 0.3,
            "description": "Timeout in seconds to wait for Ableton Live OSC response (default: 0.3).",
        },
    },
}

SEND_TO_ABLETON_SCHEMA = {
    "type": "object",
    "required": ["key_center", "scale_type", "chords"],
    "properties": {
        **GENERATE_MIDI_PROGRESSION_SCHEMA["properties"],
        "track_index": {
            "type": "integer",
            "minimum": 0,
            "description": (
                "Ableton Live track index (0-indexed). Defaults to currently selected track "
                "in Live if session sync is active, or 0."
            ),
        },
        "clip_index": {
            "type": "integer",
            "minimum": 0,
            "description": (
                "Ableton Live clip slot index (0-indexed). Defaults to currently selected clip slot "
                "in Live if session sync is active, or 0."
            ),
        },
        "fire": {
            "type": "boolean",
            "default": True,
            "description": "Whether to immediately launch/play the clip in Ableton after injecting.",
        },
        "bass_track_index": {
            "type": "integer",
            "minimum": 0,
            "description": (
                "Ableton track (0-indexed) for the bass part, in the same clip slot. "
                "Without it the bass is written to the .mid backup only, never to Live."
            ),
        },
        "melody_track_index": {
            "type": "integer",
            "minimum": 0,
            "description": (
                "Ableton track (0-indexed) for the melody part, in the same clip slot. "
                "Without it the melody is written to the .mid backup only, never to Live."
            ),
        },
        "auto_sync": {
            "type": "boolean",
            "default": True,
            "description": (
                "When true, automatically synchronizes tempo, time signature, track, and clip slot "
                "from the active Ableton Live session when those parameters are omitted."
            ),
        },
    },
}

STREAM_TO_MIDI_PORT_SCHEMA = {
    "type": "object",
    "required": ["key_center", "scale_type", "bpm", "chords"],
    "properties": {
        **GENERATE_MIDI_PROGRESSION_SCHEMA["properties"],
        "port_name": {
            "type": "string",
            "default": "Midison",
            "description": "Name of the macOS virtual or hardware MIDI output port (defaults to 'Midison').",
        },
        "loop": {
            "type": "boolean",
            "default": False,
            "description": "Whether to loop playback continuously.",
        },
    },
}

INSTALL_ABLETON_INTEGRATIONS_SCHEMA = {
    "type": "object",
    "properties": {
        "install_ableton_osc": {
            "type": "boolean",
            "default": True,
            "description": "Install AbletonOSC Remote Script for direct zero-drag clip injection.",
        },
        "install_max_generator": {
            "type": "boolean",
            "default": True,
            "description": "Install Midison Generator.amxd into Live 12 MIDI Tools / Max Generators.",
        },
    },
}

ANALYZE_MIDI_SCHEMA = {
    "type": "object",
    "required": ["file_path"],
    "properties": {
        "file_path": {
            "type": "string",
            "description": (
                "Absolute or ~-prefixed path to a .mid file (a chord part, a piano "
                "sketch, or a file Midison generated). Drum channel 10 is ignored."
            ),
        },
        "key_center": {
            "type": "string",
            "description": (
                "Optional tonic to analyse against, e.g. 'C', 'Eb', 'F#'. Omit to "
                "detect the key (Krumhansl-Kessler profiles re-ranked by harmony)."
            ),
        },
        "scale_type": {
            "type": "string",
            "enum": sorted(MODE_INTERVALS.keys()),
            "description": (
                "Optional mode to analyse against. Omit to choose between major "
                "and minor automatically."
            ),
        },
        "resolution_beats": {
            "type": "number",
            "exclusiveMinimum": 0,
            "default": 1.0,
            "description": (
                "Grid for chord changes in beats (default 1). Off-grid block "
                "chord attacks are found regardless; use 0.5 for fast changes."
            ),
        },
    },
}

REHARMONIZE_SCHEMA = {
    "type": "object",
    "required": ["progression"],
    "properties": {
        "progression": {
            "type": "string",
            "description": (
                "Roman numeral progression, optionally with beats per chord: "
                "'ii7 - V7 - Imaj7' or 'ii7:2 - V7:2 - Imaj7:4' (default 4 beats)."
            ),
        },
        "key_center": {
            "type": "string",
            "default": "C",
            "description": "Tonic note name, e.g. 'C', 'Eb', 'F#'.",
        },
        "scale_type": {
            "type": "string",
            "enum": sorted(MODE_INTERVALS.keys()),
            "default": "major",
            "description": "Scale/mode of the key.",
        },
        "techniques": {
            "type": "array",
            "items": {"type": "string", "enum": list(TECHNIQUES)},
            "uniqueItems": True,
            "description": (
                "Optional subset of techniques; all by default. "
                + " ".join(f"'{k}': {v.title}." for k, v in TECHNIQUE_INFO.items())
            ),
        },
    },
}


async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="generate_midi_progression",
            description=(
                "Generate a MIDI chord progression for a solo producer or songwriter "
                "to load into a DAW. Chords are self-contained — the root is always "
                "included unless rootless is explicitly set to true. "
                "Returns the MIDI file path, sidecar markdown path, resolved chord "
                "metadata (per-chord pitches, voicing, inversion), and total duration. "
                "Handles secondary dominants, modal mixture, half-diminished chords, "
                "alterations, and five voicing styles — see the inputSchema for the full grammar. "
                "Default octave 3 and max_octave 5 keep chords in a comfortable piano register. "
                "Optionally adds a bassline (bass) and a sketch melody (melody) that follow "
                "the chords, as extra tracks or separate files."
            ),
            inputSchema=GENERATE_MIDI_PROGRESSION_SCHEMA,
        ),
        Tool(
            name="get_ableton_session_state",
            description=(
                "Query active Ableton Live session state via AbletonOSC. Returns connection status, "
                "current tempo (BPM), time signature, active/selected track index, active/selected "
                "clip slot (scene) index, and session key/scale if configured in Live."
            ),
            inputSchema=GET_ABLETON_SESSION_STATE_SCHEMA,
        ),
        Tool(
            name="send_to_ableton",
            description=(
                "Directly inject a MIDI chord progression and groove into an active Ableton Live "
                "track and clip slot using AbletonOSC. Eliminates manual file exports and drag-and-drop. "
                "Automatically synchronizes with the active session tempo and currently selected track/slot "
                "when omitted. Creates the clip, writes all voice-led notes, and optionally triggers playback."
            ),
            inputSchema=SEND_TO_ABLETON_SCHEMA,
        ),
        Tool(
            name="stream_to_midi_port",
            description=(
                "Stream notes in real-time to a macOS CoreMIDI virtual port ('Midison') or hardware port. "
                "Allows auditioning progressions through an armed Ableton Live VST track live with zero latency."
            ),
            inputSchema=STREAM_TO_MIDI_PORT_SCHEMA,
        ),
        Tool(
            name="install_ableton_integrations",
            description=(
                "Automatically install AbletonOSC and the Live 12 Max Generator device "
                "into Ableton Live's User Library and Remote Scripts folders."
            ),
            inputSchema=INSTALL_ABLETON_INTEGRATIONS_SCHEMA,
        ),
        Tool(
            name="set_output_directory",
            description=(
                "Set the directory where generated MIDI files are written. "
                "The setting is persisted to ~/.midison/config.json across "
                "Claude Desktop restarts."
            ),
            inputSchema=SET_OUTPUT_DIRECTORY_SCHEMA,
        ),
        Tool(
            name="suggest_next_chord",
            description=(
                "Intelligent Harmonic Navigator: recommend musically compelling next chords from "
                "a given Roman numeral chord progression. Analyzes the current chord and returns "
                "4-6 diverse recommendations covering diatonic cadential motion, secondary dominants, "
                "modal mixture borrows, tritone substitutions, and chromatic passing chords."
            ),
            inputSchema=SUGGEST_NEXT_CHORD_SCHEMA,
        ),
        Tool(
            name="generate_song_structure",
            description=(
                "Generate a complete multi-section song architecture (Verse, Pre-Chorus, Chorus, Bridge) "
                "using curated songwriting templates ('neo_soul', 'pop_anthem', 'lofi_chill', 'cinematic_minor', 'city_pop'). "
                "Optionally injects all sections directly into Ableton Live scenes 0..3."
            ),
            inputSchema=GENERATE_SONG_STRUCTURE_SCHEMA,
        ),
        Tool(
            name="list_vibes",
            description=(
                "Explore the Emotion & Genre Vibe catalog. Search by mood tags, title, or musical description "
                "(e.g. 'city pop', 'lofi', 'dark', 'euphoric', 'sad') to find curated progressions with matching "
                "voicing, tempo, and groove recommendations."
            ),
            inputSchema=LIST_VIBES_SCHEMA,
        ),
        Tool(
            name="analyze_midi",
            description=(
                "Analyse an existing .mid file: detect the key and mode, the chord "
                "sequence with start beat and duration, lead-sheet chord names, "
                "inversions, and Roman numerals in Midison's grammar. 'progression' "
                "can be passed straight to suggest_next_chord (with key_center and "
                "scale_type) or reharmonize, and 'chords' straight to "
                "generate_midi_progression."
            ),
            inputSchema=ANALYZE_MIDI_SCHEMA,
        ),
        Tool(
            name="reharmonize",
            description=(
                "Reharmonize a Roman numeral progression with named techniques: "
                "tritone substitution, backdoor ii-V, ii-V insertion, modal "
                "interchange, secondary dominants and Coltrane substitutions. Returns "
                "one version per technique that applies, each with a one-line "
                "explanation, chord names, and a 'chords' list that is valid input "
                "to generate_midi_progression. Total length is preserved."
            ),
            inputSchema=REHARMONIZE_SCHEMA,
        ),
    ]


# ---------------------------------------------------------------------------
# Tool handlers (pure functions on dicts — testable without transport)
# ---------------------------------------------------------------------------


def handle_set_output_directory(arguments: dict) -> dict:
    """Validate args, persist the directory, return a confirmation payload."""
    if "path" not in arguments:
        raise ValueError("Missing required argument: path")
    path = arguments["path"]
    if not isinstance(path, str):
        raise ValueError(f"path must be a string, got {type(path).__name__}")
    if not path.strip():
        raise ValueError("path must not be empty")

    resolved = config.set_output_directory(path)
    logger.info("output directory set to %s", resolved)
    return {"output_directory": str(resolved)}


def handle_generate_midi_progression(arguments: dict) -> dict:
    """Validate args, build a GenerationRequest, generate the MIDI file, return payload."""
    request = _build_generation_request(arguments)
    output_dir = config.get_output_directory()
    result = generate(request, output_dir)
    logger.info(
        "generated %s (%d chords, %.1f beats) in %s",
        result.filepath.name,
        len(result.resolved),
        result.total_beats,
        output_dir,
    )
    return {
        "filepath": str(result.filepath),
        "sidecar_path": str(result.sidecar_path),
        "resolved": result.resolved,
        "total_beats": result.total_beats,
        **({"parts": result.parts} if result.parts else {}),
    }


def _build_generation_request(arguments: dict) -> GenerationRequest:
    """Translate the MCP arguments dict into a GenerationRequest dataclass."""
    arguments = dict(arguments)
    if "vibe" in arguments and ("chords" not in arguments or not arguments["chords"]):
        from midison.cli import parse_progression_string
        from midison.vibes import find_vibes, get_vibe

        vibe_str = str(arguments["vibe"])
        try:
            vibe_obj = get_vibe(vibe_str)
        except Exception:
            matches = find_vibes(vibe_str)
            if not matches:
                raise ValueError(f"No vibe matching {vibe_str!r} found.")
            vibe_obj = matches[0]
        if "key_center" not in arguments or arguments["key_center"] is None:
            arguments["key_center"] = vibe_obj.suggested_key
        if "scale_type" not in arguments or arguments["scale_type"] is None:
            arguments["scale_type"] = vibe_obj.suggested_scale
        if "bpm" not in arguments or arguments["bpm"] is None:
            arguments["bpm"] = vibe_obj.suggested_bpm
        chord_specs = parse_progression_string(
            vibe_obj.progression,
            default_voicing=vibe_obj.suggested_voicing,
            default_pattern=vibe_obj.suggested_groove,
        )
        arguments["chords"] = [
            {
                "numeral": c.numeral,
                "duration_beats": c.duration_beats,
                "voicing": c.voicing,
                "pattern": c.pattern,
            }
            for c in chord_specs
        ]

    for required in ("key_center", "scale_type", "bpm", "chords"):
        if required not in arguments:
            raise ValueError(f"Missing required argument: {required}")

    try:
        parse_pitch_class(arguments["key_center"])
    except ValueError:
        raise ValueError(f"Invalid key_center: {arguments['key_center']!r}")

    if arguments["scale_type"] not in MODE_INTERVALS:
        raise ValueError(
            f"Invalid scale_type: {arguments['scale_type']!r}. "
            f"Valid options: {sorted(MODE_INTERVALS.keys())}"
        )

    chords_raw = arguments["chords"]
    if not isinstance(chords_raw, list) or not chords_raw:
        raise ValueError("chords must be a non-empty list")

    chord_specs: list[ChordSpec] = []
    for i, c in enumerate(chords_raw):
        if not isinstance(c, dict):
            raise ValueError(f"chords[{i}] must be an object")
        if "numeral" not in c or "duration_beats" not in c:
            raise ValueError(f"chords[{i}] requires 'numeral' and 'duration_beats'")

        voicing = c.get("voicing", "close")
        # Migration guard: rootless was removed from the voicing enum.
        if voicing == "rootless":
            raise ValueError(
                f"chords[{i}]: 'rootless' is no longer a voicing option — "
                "pass rootless: true alongside your chosen voicing "
                "(e.g. voicing: 'close', rootless: true)."
            )

        rootless = bool(c.get("rootless", False))
        if voicing == "spread" and rootless:
            raise ValueError(
                f"chords[{i}]: rootless: true cannot be combined with "
                "voicing: spread — spread is defined by its bass root."
            )

        pattern = c.get("pattern", "block")
        valid_patterns = set(list_grooves())
        if pattern not in valid_patterns:
            raise ValueError(
                f"chords[{i}]: Invalid pattern: {pattern!r}. Valid options: {sorted(valid_patterns)}"
            )

        chord_specs.append(
            ChordSpec(
                numeral=c["numeral"],
                duration_beats=float(c["duration_beats"]),
                inversion=c.get("inversion"),
                voicing=voicing,
                rootless=rootless,
                pattern=pattern,
            )
        )

    bass = arguments.get("bass")
    if bass is not None and bass not in BASS_STYLES:
        raise ValueError(f"Invalid bass: {bass!r}. Valid options: {list(BASS_STYLES)}")
    parts_output = arguments.get("parts_output", "tracks")
    if parts_output not in PARTS_OUTPUTS:
        raise ValueError(
            f"Invalid parts_output: {parts_output!r}. Valid options: {list(PARTS_OUTPUTS)}"
        )

    humanize_raw = arguments.get("humanize") or {}
    humanize = HumanizeSpec(
        velocity_range=int(humanize_raw.get("velocity_range", 0)),
        timing_ms=int(humanize_raw.get("timing_ms", 0)),
        base_velocity=int(humanize_raw.get("base_velocity", 80)),
    )

    return GenerationRequest(
        key_center=arguments["key_center"],
        scale_type=arguments["scale_type"],
        bpm=int(arguments["bpm"]),
        chords=chord_specs,
        octave=int(arguments.get("octave", 3)),
        time_signature=arguments.get("time_signature", "4/4"),
        humanize=humanize,
        seed=arguments.get("seed"),
        voice_lead=bool(arguments.get("voice_lead", False)),
        max_octave=int(arguments.get("max_octave", 5)),
        filename=arguments.get("filename"),
        prompt_context=arguments.get("prompt_context"),
        generation_notes=arguments.get("generation_notes"),
        bass=bass,
        melody=bool(arguments.get("melody", False)),
        parts_output=parts_output,
    )


def handle_get_ableton_session_state(arguments: dict) -> dict:
    """Query live session state and return structured context."""
    timeout = float(arguments.get("timeout", 0.3))
    client = AbletonClient()
    state = client.query_session_state(timeout=timeout)
    return {
        "connected": state.connected,
        "tempo": state.tempo,
        "time_signature": state.time_signature,
        "signature_numerator": state.signature_numerator,
        "signature_denominator": state.signature_denominator,
        "selected_track": state.selected_track,
        "selected_scene": state.selected_scene,
        "root_note": state.root_note,
        "scale_name": state.scale_name,
        "key_name": state.key_name,
    }


def handle_send_to_ableton(arguments: dict) -> dict:
    """Inject a progression directly into Ableton Live via AbletonOSC."""
    client = AbletonClient()
    auto_sync = bool(arguments.get("auto_sync", True))
    session_synced = False
    session_state = None

    if auto_sync and (
        "bpm" not in arguments
        or arguments.get("bpm") is None
        or "track_index" not in arguments
        or arguments.get("track_index") is None
        or "clip_index" not in arguments
        or arguments.get("clip_index") is None
    ):
        session_state = client.query_session_state()
        if getattr(session_state, "connected", False) is True:
            session_synced = True
            if "bpm" not in arguments or arguments["bpm"] is None:
                arguments["bpm"] = round(session_state.tempo)
            if "time_signature" not in arguments or arguments["time_signature"] is None:
                arguments["time_signature"] = session_state.time_signature
            if "track_index" not in arguments or arguments["track_index"] is None:
                arguments["track_index"] = session_state.selected_track
            if "clip_index" not in arguments or arguments["clip_index"] is None:
                arguments["clip_index"] = session_state.selected_scene

    # Defaults if still unassigned
    if "bpm" not in arguments or arguments["bpm"] is None:
        arguments["bpm"] = 120
    track_index = int(arguments.get("track_index", 0))
    clip_index = int(arguments.get("clip_index", 0))
    fire = bool(arguments.get("fire", True))

    request = _build_generation_request(arguments)
    part_tracks = {
        name: int(arguments[f"{name}_track_index"])
        for name in ("bass", "melody")
        if arguments.get(f"{name}_track_index") is not None
    }

    result = client.inject_progression(
        request,
        track_index=track_index,
        clip_index=clip_index,
        fire=fire,
        sync_session=False,
        part_tracks=part_tracks,
    )
    result["session_synced"] = session_synced
    if session_state and getattr(session_state, "connected", False) is True:
        result["session_tempo"] = session_state.tempo
        result["session_time_signature"] = session_state.time_signature

    # Also generate the file to disk so user has the sidecar/backup
    output_dir = config.get_output_directory()
    gen_result = generate(request, output_dir)
    result["file_path"] = str(gen_result.filepath)
    result["sidecar_path"] = str(gen_result.sidecar_path)
    return result


def handle_stream_to_midi_port(arguments: dict) -> dict:
    """Stream notes in real-time to a macOS virtual MIDI port or hardware port."""
    request = _build_generation_request(arguments)
    port_name = str(arguments.get("port_name", "Midison"))
    loop = bool(arguments.get("loop", False))

    resolved = stream_progression(request, port_name=port_name, loop=loop)
    return {
        "status": "success",
        "port": port_name,
        "bpm": request.bpm,
        "notes_streamed": len(resolved.notes)
        + sum(len(p.notes) for p in resolved.parts),
        **(
            {"parts": {p.name: f"channel {p.channel + 1}" for p in resolved.parts}}
            if resolved.parts
            else {}
        ),
        "total_beats": resolved.total_beats,
        "chords": [m["numeral"] for m in resolved.resolved_metadata],
    }


def handle_install_ableton_integrations(arguments: dict) -> dict:
    """Install AbletonOSC and/or Midison Generator into Ableton user directories."""
    installed: dict[str, str] = {}
    if arguments.get("install_ableton_osc", True):
        osc_path = install_ableton_osc()
        installed["ableton_osc"] = str(osc_path)
    if arguments.get("install_max_generator", True):
        m4l_path = install_m4l_device()
        installed["max_generator"] = str(m4l_path)
    return {
        "status": "success",
        "installed_paths": installed,
        "instructions": (
            "1. In Ableton Live Settings > Link/Tempo/MIDI > Control Surface, select 'AbletonOSC'. "
            "2. In Live 12 Piano Roll, click 'Generators' tab to use 'Midison Generator'."
        ),
    }


def handle_suggest_next_chord(arguments: dict) -> dict:
    """Recommend musically compelling next chords across 5 harmonic pathways."""
    from midison.suggest import suggest_next_chords

    if "current_progression" not in arguments:
        raise ValueError("Missing required argument: current_progression")
    prog = str(arguments["current_progression"])
    key = str(arguments.get("key_center", "C"))
    scale = str(arguments.get("scale_type", "major"))
    suggestions = suggest_next_chords(prog, key_center=key, scale_type=scale)
    return {
        "status": "success",
        "current_progression": prog,
        "key_center": key,
        "scale_type": scale,
        "suggestions": [
            {
                "numeral": s.numeral,
                "chord_name": s.chord_name,
                "pathway": s.pathway,
                "mood_descriptor": s.mood_descriptor,
                "explanation": s.explanation,
            }
            for s in suggestions
        ],
    }


def handle_generate_song_structure(arguments: dict) -> dict:
    """Generate a multi-section song arrangement and optionally inject to Ableton Live."""
    from midison.song import generate_song_arrangement, inject_song_into_ableton

    if "template_id" not in arguments:
        raise ValueError("Missing required argument: template_id")
    template_id = str(arguments["template_id"])
    key_center = arguments.get("key_center")
    scale_type = arguments.get("scale_type")
    bpm = arguments.get("bpm")
    to_ableton = bool(arguments.get("to_ableton", False))
    track_index = int(arguments.get("track_index", 0))

    output_dir = config.get_output_directory()
    arrangement = generate_song_arrangement(
        template_id=template_id,
        key_center=key_center,
        scale_type=scale_type,
        bpm=bpm,
        output_dir=output_dir,
    )
    res: dict[str, Any] = {
        "status": "success",
        "template_id": template_id,
        "template_name": arrangement.template.name,
        "key_center": arrangement.key_center,
        "scale_type": arrangement.scale_type,
        "bpm": arrangement.bpm,
        "total_beats": arrangement.total_beats,
        "sections": [
            {
                "name": s.section_plan.name,
                "progression": s.section_plan.progression,
                "voicing": s.section_plan.voicing,
                "pattern": s.section_plan.pattern,
                "notes_count": s.notes_count,
                "total_beats": s.total_beats,
                "midi_path": str(s.midi_path) if s.midi_path else None,
            }
            for s in arrangement.sections
        ],
    }
    if to_ableton:
        client = AbletonClient()
        injected = inject_song_into_ableton(
            arrangement, client=client, track_index=track_index
        )
        res["ableton_injected"] = injected
    return res


def handle_list_vibes(arguments: dict) -> dict:
    """List or search the Emotion & Genre Vibe catalog."""
    from midison.vibes import find_vibes, list_all_vibes

    query = arguments.get("query")
    if query:
        vibes = find_vibes(str(query))
    else:
        vibes = list_all_vibes()
    return {
        "status": "success",
        "count": len(vibes),
        "vibes": [
            {
                "vibe_id": v.vibe_id,
                "title": v.title,
                "mood_tags": v.mood_tags,
                "description": v.description,
                "progression": v.progression,
                "harmonic_context": v.harmonic_context,
                "suggested_key": v.suggested_key,
                "suggested_scale": v.suggested_scale,
                "suggested_bpm": v.suggested_bpm,
                "suggested_voicing": v.suggested_voicing,
                "suggested_groove": v.suggested_groove,
            }
            for v in vibes
        ],
    }


def handle_analyze_midi(arguments: dict) -> dict:
    """Detect key, chords and Roman numerals in a .mid file."""
    from midison.analyze import analyze_midi_file

    if not arguments.get("file_path"):
        raise ValueError("Missing required argument: file_path")
    key = arguments.get("key_center")
    if key is not None:
        try:
            parse_pitch_class(key)
        except ValueError:
            raise ValueError(f"Invalid key_center: {key!r}")
    result = analyze_midi_file(
        str(arguments["file_path"]),
        key_center=key,
        scale_type=arguments.get("scale_type"),
        resolution_beats=float(arguments.get("resolution_beats", 1.0)),
    )
    return {"status": "success", **result.to_dict()}


def handle_reharmonize(arguments: dict) -> dict:
    """Return alternative versions of a progression by named technique."""
    from midison.reharmonize import reharmonize

    if "progression" not in arguments:
        raise ValueError("Missing required argument: progression")
    prog = str(arguments["progression"])
    key = str(arguments.get("key_center", "C"))
    scale = str(arguments.get("scale_type", "major"))
    try:
        parse_pitch_class(key)
    except ValueError:
        raise ValueError(f"Invalid key_center: {key!r}")
    results = reharmonize(
        prog, key_center=key, scale_type=scale, techniques=arguments.get("techniques")
    )
    payload: dict[str, Any] = {
        "status": "success",
        "progression": prog,
        "key_center": key,
        "scale_type": scale,
        "reharmonizations": [r.to_dict() for r in results],
    }
    if not results:
        payload["message"] = (
            "None of the requested techniques applies to this progression "
            "(they need dominants resolving by fifth, ii-V-I cadences, or chord "
            "changes to approach)."
        )
    return payload


# ---------------------------------------------------------------------------
# MCP dispatcher
# ---------------------------------------------------------------------------


async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    logger.info("tool call: %s args=%s", name, list(arguments.keys()))
    if name == "generate_midi_progression":
        result = handle_generate_midi_progression(arguments)
    elif name == "get_ableton_session_state":
        result = handle_get_ableton_session_state(arguments)
    elif name == "set_output_directory":
        result = handle_set_output_directory(arguments)
    elif name == "send_to_ableton":
        result = handle_send_to_ableton(arguments)
    elif name == "stream_to_midi_port":
        result = handle_stream_to_midi_port(arguments)
    elif name == "install_ableton_integrations":
        result = handle_install_ableton_integrations(arguments)
    elif name == "suggest_next_chord":
        result = handle_suggest_next_chord(arguments)
    elif name == "generate_song_structure":
        result = handle_generate_song_structure(arguments)
    elif name == "list_vibes":
        result = handle_list_vibes(arguments)
    elif name == "analyze_midi":
        result = handle_analyze_midi(arguments)
    elif name == "reharmonize":
        result = handle_reharmonize(arguments)
    else:
        raise ValueError(f"Unknown tool: {name}")
    return [TextContent(type="text", text=json.dumps(result, indent=2))]


# ---------------------------------------------------------------------------
# MCP SDK adapter
#
# list_tools and call_tool above are SDK-agnostic. The 2.x low-level Server
# takes (ctx, params) handlers and, unlike the 1.x decorators, neither
# validates tool input against inputSchema nor turns handler exceptions into
# tool errors. Both matter: a bad argument or a ValueError from the theory
# engine must reach the model as an isError result it can read and correct,
# not as a JSON-RPC protocol error.
# ---------------------------------------------------------------------------


def _tool_error(message: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=message)], is_error=True
    )


async def _on_list_tools(
    ctx: ServerRequestContext, params: PaginatedRequestParams | None
) -> ListToolsResult:
    return ListToolsResult(tools=await list_tools())


async def _on_call_tool(
    ctx: ServerRequestContext, params: CallToolRequestParams
) -> CallToolResult:
    arguments = params.arguments or {}
    schemas = {t.name: t.input_schema for t in await list_tools()}
    schema = schemas.get(params.name)
    if schema is not None:
        try:
            jsonschema.validate(instance=arguments, schema=schema)
        except jsonschema.ValidationError as e:
            return _tool_error(f"Input validation error: {e.message}")
    try:
        content = await call_tool(params.name, arguments)
    except Exception as e:
        logger.warning("tool %s failed: %s", params.name, e)
        return _tool_error(str(e))
    return CallToolResult(content=content, is_error=False)


server: Server = Server(
    "midison",
    version=__version__,
    on_list_tools=_on_list_tools,
    on_call_tool=_on_call_tool,
)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


async def _run() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream, write_stream, server.create_initialization_options()
        )


def main() -> None:
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(_run())


if __name__ == "__main__":
    main()
