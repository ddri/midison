# Midison

An intelligent MIDI chord progression and groove generator for songwriters and producers. You describe what you want (such as a mood, a reference artist, or a harmonic idea) and Midison produces rich, voice-led MIDI directly in your DAW or files.

It runs as an MCP server, which means your AI assistant (Claude Desktop, Cursor, or any MCP-compatible host) becomes your composition co-producer. You talk to Claude, Claude calls Midison, and voice-led clips appear directly in your active Ableton session or your music folder alongside a `.md` harmonic analysis document.

It is not a bloated plugin. It generates self-contained, voice-led MIDI clips with the root anchored in the chord and notes placed in comfortable mixing registers.

## Install

Midison needs Python 3.11 or newer. The quickest way to run it is with [uv](https://docs.astral.sh/uv/), which needs no separate install step:

```bash
uvx midison --help
```

To install the commands permanently:

```bash
uv tool install midison
```

Or with pip:

```bash
pip install midison
```

The main commands are `midison` (the CLI), `midison-mcp` (the MCP server) and `midison-corpus`. The older `banjo`, `banjo-mcp` and `banjo-corpus` names still work as aliases.

**Linux on Python 3.13:** `python-rtmidi` has no prebuilt package for 3.13 yet, so it compiles during install. Install the ALSA headers first, for example `sudo apt-get install libasound2-dev`. macOS, and Python 3.11 or 3.12, need nothing extra.

## Development

```bash
git clone https://github.com/ddri/midison.git
cd midison
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"
```

## Run the test suite

```bash
uv run pytest
```

Tests cover the parser, slash chords, chord builder, voicings, voice leading, grooves, harmonic suggestions, MIDI analysis (including generate-then-analyse round trips), reharmonization, multi-section song architectures, vibes, virtual MIDI streaming, AbletonOSC injection, Live 12 MIDI Tools, MIDI writer, config, CLI, and MCP server.

## Command-line interface

Render progressions directly to MIDI files, navigate harmonic next chords, build multi-section songs, stream them live into your DAW, or inject clips directly:

```bash
# Basic progression (C major, 120 BPM, 4 beats per chord)
midison "ii7 - V7 - Imaj7"

# Harmonic Navigator: recommend next chords from a progression
midison suggest "ii7 - V7" -k C

# Analyse an existing .mid file: key, chords with timing, Roman numerals
midison analyze ~/Music/sketch.mid
midison analyze ~/Music/sketch.mid -k Eb --json   # force the key, machine-readable

# Reharmonize: tritone subs, backdoor ii-V, ii-V insertion, modal interchange,
# secondary dominants, Coltrane substitutions
midison reharmonize "ii7 - V7 - Imaj7" -k C
midison reharmonize "Imaj7 - vi7 - ii7 - V7" -k F --technique coltrane

# Emotion & Genre Vibe translation: generate from a musical vibe or mood
midison vibe melancholy_city_pop
midison --list-vibes

# Multi-Section Song Architecture: generate Verse, Pre-Chorus, Chorus, Bridge
midison song city_pop
midison song neo_soul --to-ableton  # Injects Scenes 0..3 directly into Ableton!
midison --list-songs

# Slash chords & stepwise descending basslines
midison "I - V/7 - vi - I/5 - IV - I/3 - ii7 - V7" -k C --voice-lead

# Pedal points (chord over tonic bass)
midison "I - IV/1 - I - V/1 - I" -k C

# Walking bass + sketch melody under rootless jazz voicings
midison "ii7 - V7 - Imaj7 - vi7" -k F --rootless --bass walking --melody --seed 7

# Bass and melody as separate .mid files next to the chords
midison "i - VI - III - VII" -k A -m minor --bass octave --melody --parts-output files

# Stream live into your armed Ableton synth via virtual MIDI port 'Midison'
midison "ii7 - V7 - Imaj7" -k Eb -v drop2 -p bossa --play

# Continuous jam loop (Ctrl+C to stop)
midison "i7 - iv7 - v7 - i7" -k C -m minor -p charleston --play --loop

# Inject directly into Ableton Live Track 1, Clip 1 via AbletonOSC (zero drag-and-drop)
midison "Imaj9 - vi9 - ii9 - V13" -k Eb --to-ableton --track 0 --clip 0

# Install the Live 12 Piano Roll Generator directly into Ableton
midison --install-m4l

# Install AbletonOSC into your Ableton User Remote Scripts
midison --install-ableton-osc

# Per-chord duration using numeral:beats syntax
midison "ii7:2 - V7:2 - Imaj7:4" -k G --bpm 105 --pattern strum
```

Files land in `~/Music/midison/` by default alongside `.md` sidecars.

## Generate the audition corpus

```bash
midison-corpus
# or: uv run python -m midison.corpus
```

Writes 12 `.mid` files plus `.md` sidecars to `./output/` by default. Drag them into your DAW to hear what the theory engine produces across different styles and voicings.

```bash
midison-corpus --output-dir ~/Music/midison-test
```

| # | What it demonstrates |
|---|----------------------|
| 01 | ii-V-I in C major, close voicings — sanity check |
| 02 | Neo-soul in F with rootless voicing |
| 03 | Neo-soul in Eb with secondary dominant (V7/vi), drop-2 |
| 04 | I-bVII-IV-I in G — modal mixture (mixolydian borrow) |
| 05 | D dorian i9-IV9 vamp — modal harmony |
| 06 | A minor with V7/iv — secondary dominant in minor |
| 07 | ii-V7b9-I in C — altered dominant |
| 08 | Spread voicing in C |
| 09 | E mixolydian funk — modal + extensions |
| 10 | Dm7 - Em7b5 - A7b9 - Dm7 — half-diminished |
| 11 | Drop-2-and-4 in Bb |
| 12 | C - Eb - Ab - Db — heavy chromatic modal mixture |

## MCP server

`midison-mcp` is a stdio-transport MCP server. Point your MCP host at it and the tools become available to your AI assistant.

### Connecting

**Claude Desktop**: add this to `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "midison": {
      "command": "uvx",
      "args": ["--from", "midison", "midison-mcp"]
    }
  }
}
```

Claude Desktop doesn't always inherit your shell's `PATH`. If the server doesn't start, replace `"uvx"` with the full path that `which uvx` prints.

**Claude Code**: register it from the terminal:

```bash
claude mcp add midison -- uvx --from midison midison-mcp
```

**Cursor and other MCP hosts**: use the same `command` and `args` as the Claude Desktop example.

If you installed with `uv tool install` or pip, you can use `"command": "midison-mcp"` with no `args` instead.

**Running from a source checkout**: point the host at the checkout's virtual environment:

```json
{
  "mcpServers": {
    "midison": {
      "command": "/absolute/path/to/midison/.venv/bin/midison-mcp"
    }
  }
}
```

Restart your MCP host after configuring. The eleven tools will appear.

### Tools

* **`generate_midi_progression`**: Generates a `.mid` file and `.md` sidecar from a Roman numeral progression or an emotional vibe.
* **`suggest_next_chord`**: Harmonic Navigator: suggests 4-6 musically compelling next chords across 5 pathways (diatonic, secondary dominants, modal mixture, tritone substitution, chromatic passing) with explanations.
* **`analyze_midi`**: Reads an existing `.mid` file and returns the detected key and mode (with confidence and runner-up keys), the chord sequence with start beat and duration, chord names, inversions, and Roman numerals in Midison's grammar. `progression` feeds straight into `suggest_next_chord` or `reharmonize`; `chords` feeds straight into `generate_midi_progression`.
* **`reharmonize`**: Rewrites a Roman numeral progression with named techniques (tritone substitution, backdoor ii-V, ii-V insertion, modal interchange, secondary dominants, Coltrane substitutions), each with a one-line explanation. Every result is valid `generate_midi_progression` input and keeps the original length.
* **`generate_song_structure`**: Generates a complete multi-section song arrangement (Verse, Pre-Chorus, Chorus, Bridge) from curated templates, with optional scene injection into Ableton Live.
* **`list_vibes`**: Explores and searches the Emotion & Genre Vibe catalog (City Pop, Lofi, Neo-Soul, Dark Cinematic, Gospel, etc.).
* **`get_ableton_session_state`**: Queries active Ableton Live session tempo, time signature, selected track, and clip slot.
* **`send_to_ableton`**: Directly injects a progression into an active Ableton Live track and clip slot via AbletonOSC (zero drag-and-drop).
* **`stream_to_midi_port`**: Streams notes in real-time to a macOS CoreMIDI virtual port (`"Midison"`) to audition through armed VST instruments live.
* **`install_ableton_integrations`**: Automatically installs AbletonOSC and the Live 12 Max Generator into your Ableton User Library.
* **`set_output_directory`**: Sets where MIDI files are written (persisted to `~/.midison/config.json`).

#### `generate_midi_progression` & `send_to_ableton` Parameters

Required fields: `key_center`, `scale_type`, `bpm`, `chords`.

Top-level optional fields:

| Field | Default | Description |
|-------|---------|-------------|
| `track_index` | `0` | *(send_to_ableton only)* Target Ableton track index (0 = Track 1). |
| `clip_index` | `0` | *(send_to_ableton only)* Target Ableton clip slot index (0 = Slot 1). |
| `fire` | `true` | *(send_to_ableton only)* Automatically launch/play the clip in Ableton after injection. |
| `bass_track_index` / `melody_track_index` | — | *(send_to_ableton only)* Ableton track for the bass / melody clip, in the same slot. A part without a track index goes to the `.mid` backup only, never into Live. |
| `octave` | `3` | Root octave. Octave 4 = Ableton's C3 (MIDI 60, middle C). Default 3 places roots one octave below middle C — a comfortable comping register. |
| `max_octave` | `5` | Hard ceiling on chord register. Any chord whose lowest note sits above this octave is shifted down by whole octaves. Applied after voice leading. |
| `time_signature` | `"4/4"` | Time signature as `"N/D"`. |
| `voice_lead` | `false` | When true, each chord's inversion and octave are chosen to minimise voice motion from the previous chord. |
| `humanize` | off | Velocity and timing randomisation. Fields: `velocity_range`, `timing_ms`, `base_velocity` (default 80). |
| `seed` | — | Integer seed for reproducible humanization. Set this when iterating on a progression so you get identical MIDI bytes. |
| `filename` | auto | Output filename without `.mid`. Auto-generated from key + progression + timestamp if omitted. |
| `prompt_context` | — | Written verbatim into the `.md` sidecar. Records what you asked for. |
| `generation_notes` | — | Harmonic or stylistic notes about the choices made. Also written into the sidecar. |
| `bass` | — | Add a bassline that follows the chords: `root`, `root_fifth`, `octave`, `walking` or `pedal`. See [Bass and melody](#bass-and-melody). |
| `melody` | `false` | Add a seeded sketch topline built from chord tones and passing tones. |
| `parts_output` | `"tracks"` | `"tracks"` adds Bass/Melody tracks to the same `.mid`; `"files"` writes `<name>_bass.mid` / `<name>_melody.mid` beside it. |

Per-chord fields (inside the `chords` array):

| Field | Default | Description |
|-------|---------|-------------|
| `numeral` | required | Roman numeral — see grammar below. |
| `duration_beats` | required | Duration in beats. |
| `voicing` | `"close"` | How chord tones are arranged. See voicings below. |
| `rootless` | `false` | Omit the root note. Use this when a separate bass track covers the root. Not valid with `voicing: "spread"`. |
| `pattern` | `"block"` | Playback rhythm pattern / comping groove — see grooves below. |
| `inversion` | — | Override inversion: 0 = root, 1 = first, 2 = second, 3 = third. |

## Zero-Friction Ableton Live Workflows

No more exporting files to a folder and dragging clips into your DAW. Midison supports three native, zero-drag workflows:

### 1. Real-time Virtual MIDI Streaming
Streams voice-led progressions in real time to a macOS CoreMIDI virtual port named **`Midison`**:
* **Ableton Setup:** Arm any instrument track (e.g. loaded with Serum, Keyscape, or Diva) and set **MIDI From** to **`Midison`**.
* **Usage:** Run `midison "ii7 - V7 - Imaj7" -k Eb -v drop2 -p bossa --play` or ask Claude Desktop to audition a progression using the `stream_to_midi_port` tool. Notes play through your synth live with zero latency.

### 2. Direct AbletonOSC Clip Injection
Directly instantiates and populates MIDI clips inside your active Ableton Live session over local OSC:
* **One-time Setup:** Run `midison --install-ableton-osc`. In Ableton Live, open **Settings (Cmd + ,) > Link/Tempo/MIDI**, and select **AbletonOSC** under **Control Surface**.
* **Usage:** Run `midison "ii7 - V7 - Imaj7" --to-ableton --track 0 --clip 0` or ask Claude: *"Drop an 8-bar progression into Track 1, Clip Slot 1 in Ableton and hit play."* The clip appears immediately in your session and begins looping.

### 3. Native Live 12 Piano Roll Generator
A native Max for Live MIDI Tool that lives inside Ableton Live 12's Piano Roll:
* **One-time Setup:** Run `midison --install-m4l` (installs `Midison Generator.amxd` to `~/Music/Ableton/User Library/MIDI Tools/Max Generators/`).
* **Usage:** In Ableton Live 12, double-click any MIDI clip slot to open the Piano Roll, click the **Generators** tab, and select **Midison Generator** to compose chords and voicings directly inside Live with zero external dependencies.

### Grooves & Rhythmic Patterns

Midison separates harmonic voicings from performance patterns. Pass `--pattern <name>` on the CLI or `pattern: "<name>"` via MCP:

| Pattern | Description |
|---------|-------------|
| `block` | Sustained chord hold across the duration (default). |
| `strum` | Staggered 15ms guitar/harp onset delay from bass to treble. |
| `arpeggio_up` | Sequential ascending note steps. |
| `arpeggio_down` | Sequential descending note steps. |
| `charleston` | Dotted-quarter (beat 1) + eighth-note stab (and-of-2) (Jazz, Neo-soul, House). |
| `four_on_floor` | Quarter-note stabs with alternating velocity accents (Indie rock, House). |
| `bossa` | Brazilian Bossa Nova syncopation ($E(5,16)$) with bass on half notes and offbeat chord stabs. |
| `tresillo` | 3+3+2 syncopation on beats 0.0, 1.5, 3.0 (Latin, Afrobeats, Pop). |
| `reggae_skank` | Upbeat offbeat chops on the "and" of the beat (Reggae, Dub, Ska). |
| `waltz` | 3/4 meter comping: bass on beat 1, upper chord chops on beats 2 and 3. |
| `comp_syncopated` | Syncopated comping pulses on beats 0.0, 1.5, and 3.0. |

### Bass and melody

Midison can add a bassline and a simple melody that follow the chords. Both are rule-based sketches to get a part moving, not finished performances. CLI: `--bass <style>`, `--melody`, `--parts-output tracks|files`. MCP: `bass`, `melody`, `parts_output` on `generate_midi_progression`, `send_to_ableton` and `stream_to_midi_port`.

| Bass style | What it plays |
|------------|---------------|
| `root` | The chord's bass note, re-struck on every bar line. |
| `root_fifth` | Half notes alternating the bass note and the chord's fifth (the root, when the fifth is already in the bass, as in `IV/1`). |
| `octave` | Driving eighths jumping between the bass note and its octave. |
| `walking` | A note per beat: the bass note on the downbeat, chord and scale tones in between, then an approach note (chromatic, scale step or the target's fifth) into the next chord. The last chord walks back to the first, so loops flow. |
| `pedal` | The key's tonic, one note per bar, under every chord. |

- **Slash chords and inversions.** Every style except `pedal` plays what's written in the bass: `I/3` puts E under C, `IV/1` puts C under F, `I6` and `V64` put the third and fifth down there. Inversions that `voice_lead` chooses only re-voice the keyboard part; the bass stays on the root.
- **Melody.** Chord tones on strong beats (1 and 3 in 4/4, the downbeat in 3/4, and every chord change), stepping between them with scale-wise passing or neighbour tones on the weak beats, or holding. Over chromatic chords the scale bends to fit (G♯ replaces G over `V/vi`).
- **Registers.** The bass sits under the chords (roots around G0–F♯1 in Ableton's naming, lower if the chords are low); the melody sits above them (around G3–E5). `max_octave` is a ceiling for both: a part that would sound above it moves down by whole octaves as a unit.
- **Channels and output.** Chords stay on MIDI channel 1, bass is channel 2, melody channel 3. In the `.mid` they are named tracks; with `parts_output: "files"` the chords file is byte-for-byte what you'd get without parts. The sidecar lists each part and its notes.
- **Seeds.** Each part draws from its own seeded random streams. The same seed gives the same lines; adding a part never changes the chords; turning humanize on changes velocities and timing, never which notes a part plays. With `bass` and `melody` off, seeded files are byte-identical to earlier releases.
- **Live.** `stream_to_midi_port` / `--play` plays the parts on their channels, so you can route channel 2 and 3 to separate instruments. `send_to_ableton` / `--to-ableton` only writes a part into Live when you give it a track (`bass_track_index`, `--bass-track`), so it never overwrites a track you didn't name.

### Voicings

| Name | Sound |
|------|-------|
| `close` | Stacked thirds, compact. Default. |
| `drop2` | Second-from-top voice dropped an octave. Slightly more open and warm. |
| `drop3` | Third-from-top voice dropped an octave. Fuller spread. |
| `drop2and4` | Second and fourth from top dropped an octave. Wide and open. |
| `spread` | Root dropped an octave below the upper structure. Good for a strong bass note with upper chord tones above. |

All voicings include the root. To omit the root, set `rootless: true` on the chord.

### Voice leading

When `voice_lead: true`, each chord after the first has its inversion and octave register chosen to minimise semitone movement from the previous chord. The pipeline is:

1. Build chord (close position)
2. Apply voicing (`drop2`, `spread`, etc.)
3. Apply voice leading (choose inversion + register)
4. Apply `rootless` if set
5. Apply `max_octave` clamp

Explicit inversions (via numeral form (`V64`) or the `inversion` field) are pinned and not changed by voice leading.

### Output files

Every generation produces two files:

- `<name>.mid` — the MIDI clip: the chords on track 1, plus Bass and Melody tracks when requested
- `<name>.md` — the prompt context, generation notes, parameters, and a chord-by-chord table of resolved pitches, voicing, and inversion

### Logs

```bash
.venv/bin/midison-mcp 2> /tmp/midison-mcp.log
tail -f /tmp/midison-mcp.log
```

## Roman numeral grammar

- **Triad qualities:** `I` (major), `i` (minor), `vii°` / `viio` (diminished), `III+` (augmented)
- **Extensions:** `7`, `maj7`, `9`, `11`, `13`, `maj9`, `maj13`
- **Alterations:** `b5`, `#5`, `b9`, `#9`, `#11`, `b13`
- **Chromatic roots / modal mixture:** `bVII`, `bIII`, `bVI`, `bII`, `#IV`, `#iv°7`, `#IVdim7`
- **Secondary dominants:** `V/vi`, `V7/ii`, `V7/V`, `vii°/V`
- **Slash chords & inversions:** `I/3` or `I/E` (first inversion), `V/7` or `V/B` (leading tone bass), `IV/5` or `IV/C` (second inversion)
- **Pedal points:** `IV/1` or `ii/1` (subdominant over tonic bass pedal)
- **Lead-sheet notation:** `C/E`, `G/B`, `F/A`, `Dm/C`
- **Half-diminished:** `iiø`, `iiø7`, `viiø7`
- **Figured-bass inversions:** `V6` (first), `V64` (second), `V42` (third of seventh chord)

Supported modes: major, minor, dorian, phrygian, lydian, mixolydian, locrian, harmonic_minor, melodic_minor, phrygian_dominant, lydian_dominant, altered.

## Architecture

```
src/midison/
├── theory.py         # Roman numeral parser, modes, slash chords, chord builder
├── suggest.py        # Harmonic Navigator & next chord recommender
├── analyze.py        # MIDI analysis: key detection, chord segmentation, numerals
├── reharmonize.py    # Named reharmonization techniques
├── chordtypes.py     # Chord vocabulary + numeral rendering shared by the two above
├── song.py           # Multi-section song architecture & Ableton scene sync
├── vibes.py          # Emotion & genre vibe translation engine
├── voicings.py       # Voicing transformations (close, drop2, drop3, drop2and4, spread)
├── voice_leading.py  # Inversion + register optimisation
├── grooves.py        # Comping grooves and performance pattern engine
├── events.py         # Timed note event resolution (pitch, start_beat, duration, velocity)
├── parts.py          # Bass and melody lines derived from the voiced chords
├── stream.py         # Real-time macOS CoreMIDI virtual port streaming
├── ableton.py        # AbletonOSC direct clip injection client and installer
├── miditool.py       # Ableton Live 12 native dictionary formatter and AMXD builder
├── midi_writer.py    # MIDI output, sidecar generation, generation pipeline
├── cli.py            # Standalone one-shot CLI generator and installer
├── mcp_server.py     # MCP stdio server with 11 production tools
├── corpus.py         # Audition corpus CLI
└── config.py         # Persistent config (~/.midison/config.json)
```

## About

Created by [David Ryan](http://davidryan.tech) of the Australian production duo [Trovaire](https://www.wearetrovaire.com) as a composition and harmonic analysis tool. If you find it useful, say hello and share what you make with it.
