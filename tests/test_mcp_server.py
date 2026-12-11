# tests/test_mcp_server.py
"""Tests for MCP tool handlers (pure functions on dicts, no transport involved)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from midison import config, mcp_server


@pytest.fixture(autouse=True)
def isolated_config_dir(tmp_path, monkeypatch):
    """Redirect both CONFIG_DIR and the default output dir to tmp."""
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / ".midison")
    monkeypatch.setattr(config, "LEGACY_CONFIG_DIR", tmp_path / ".banjo")
    monkeypatch.setattr(config, "DEFAULT_OUTPUT_DIR", tmp_path / "Music" / "midison")
    monkeypatch.setattr(
        config, "LEGACY_OUTPUT_DIR", tmp_path / "Music" / "banjo_legacy"
    )
    return tmp_path


def test_set_output_directory_handler_persists(tmp_path):
    target = tmp_path / "studio"
    result = mcp_server.handle_set_output_directory({"path": str(target)})
    assert result == {"output_directory": str(target.resolve())}
    assert config.get_output_directory() == target.resolve()


def test_set_output_directory_missing_path_raises():
    with pytest.raises(ValueError, match="path"):
        mcp_server.handle_set_output_directory({})


def test_set_output_directory_non_string_raises():
    with pytest.raises(ValueError, match="string"):
        mcp_server.handle_set_output_directory({"path": 42})


def test_set_output_directory_empty_string_raises():
    with pytest.raises(ValueError, match="empty"):
        mcp_server.handle_set_output_directory({"path": ""})


def test_generate_minimal_args(isolated_config_dir, tmp_path):
    """Minimal valid args produce a MIDI file in the configured output dir."""
    out = tmp_path / "out"
    config.set_output_directory(out)

    result = mcp_server.handle_generate_midi_progression(
        {
            "key_center": "C",
            "scale_type": "major",
            "bpm": 110,
            "chords": [
                {"numeral": "ii7", "duration_beats": 4},
                {"numeral": "V7", "duration_beats": 4},
                {"numeral": "Imaj7", "duration_beats": 8},
            ],
        }
    )

    assert "filepath" in result
    assert "sidecar_path" in result
    assert "resolved" in result
    assert "total_beats" in result
    assert result["total_beats"] == 16
    assert Path(result["filepath"]).exists()
    assert Path(result["filepath"]).suffix == ".mid"
    assert Path(result["sidecar_path"]).exists()
    assert Path(result["sidecar_path"]).suffix == ".md"
    # Resolved metadata is a list of per-chord dicts.
    assert len(result["resolved"]) == 3
    assert result["resolved"][0]["numeral"] == "ii7"
    assert result["resolved"][0]["voicing"] == "close"  # default applied


def test_generate_full_args(isolated_config_dir, tmp_path):
    """All 11 fields exercised, with humanization, secondary dominant, alterations."""
    out = tmp_path / "out"
    config.set_output_directory(out)

    result = mcp_server.handle_generate_midi_progression(
        {
            "key_center": "Eb",
            "scale_type": "major",
            "bpm": 72,
            "chords": [
                {"numeral": "Imaj9", "duration_beats": 4, "voicing": "drop2"},
                {"numeral": "V7/vi", "duration_beats": 2, "voicing": "drop2"},
                {"numeral": "vi9", "duration_beats": 4, "voicing": "drop2"},
                {"numeral": "ii9", "duration_beats": 2, "voicing": "drop2"},
                {"numeral": "V13", "duration_beats": 2, "voicing": "drop2"},
                {
                    "numeral": "Imaj9",
                    "duration_beats": 2,
                    "voicing": "drop2",
                    "inversion": 1,
                },
            ],
            "octave": 4,
            "time_signature": "4/4",
            "humanize": {"velocity_range": 10, "timing_ms": 6, "base_velocity": 75},
            "seed": 7,
            "filename": "neo_soul_test",
            "prompt_context": "Neo-soul in Eb with secondary dominant approach to vi.",
            "generation_notes": "Drop-2 voicings throughout for a slightly horn-like spread.",
        }
    )

    midi_path = Path(result["filepath"])
    assert midi_path.name == "neo_soul_test.mid"
    assert midi_path.exists()
    assert midi_path.parent == out.resolve()

    # Sidecar contains the prompt context and generation notes.
    sidecar_text = Path(result["sidecar_path"]).read_text()
    assert "Neo-soul in Eb" in sidecar_text
    assert "Drop-2 voicings" in sidecar_text
    assert "Seed: 7" in sidecar_text

    assert result["total_beats"] == 16
    assert len(result["resolved"]) == 6
    # Inversion override on the last chord made it through.
    assert result["resolved"][-1]["inversion"] == 1


def test_generate_missing_required_raises():
    with pytest.raises(ValueError, match="Missing required argument: key_center"):
        mcp_server.handle_generate_midi_progression(
            {
                "scale_type": "major",
                "bpm": 100,
                "chords": [{"numeral": "I", "duration_beats": 4}],
            }
        )


def test_generate_empty_chords_raises():
    with pytest.raises(ValueError, match="non-empty list"):
        mcp_server.handle_generate_midi_progression(
            {
                "key_center": "C",
                "scale_type": "major",
                "bpm": 100,
                "chords": [],
            }
        )


def test_generate_chord_missing_fields_raises():
    with pytest.raises(ValueError, match="numeral.*duration_beats"):
        mcp_server.handle_generate_midi_progression(
            {
                "key_center": "C",
                "scale_type": "major",
                "bpm": 100,
                "chords": [{"numeral": "I"}],  # missing duration_beats
            }
        )


def test_generate_bad_numeral_raises():
    """Parser errors propagate cleanly to MCP."""
    with pytest.raises(ValueError):  # parse_roman_numeral raises ValueError
        mcp_server.handle_generate_midi_progression(
            {
                "key_center": "C",
                "scale_type": "major",
                "bpm": 100,
                "chords": [{"numeral": "ZZZZ", "duration_beats": 4}],
            }
        )


def test_generate_bad_scale_raises():
    with pytest.raises(ValueError, match="Invalid scale_type"):
        mcp_server.handle_generate_midi_progression(
            {
                "key_center": "C",
                "scale_type": "bogolian",
                "bpm": 100,
                "chords": [{"numeral": "I", "duration_beats": 4}],
            }
        )


def test_generate_creates_default_output_dir(
    isolated_config_dir, tmp_path, monkeypatch
):
    """When no config is set, falls back to DEFAULT_OUTPUT_DIR (created on first write)."""
    # isolated_config_dir fixture already redirects DEFAULT_OUTPUT_DIR into tmp_path.
    default_out = tmp_path / "Music" / "midison"
    assert not default_out.exists()

    result = mcp_server.handle_generate_midi_progression(
        {
            "key_center": "G",
            "scale_type": "major",
            "bpm": 90,
            "chords": [{"numeral": "I", "duration_beats": 4}],
        }
    )

    assert default_out.is_dir()
    assert Path(result["filepath"]).parent == default_out.resolve()


def test_generate_bad_key_center_raises():
    with pytest.raises(ValueError, match="Invalid key_center"):
        mcp_server.handle_generate_midi_progression(
            {
                "key_center": "Cmaj",
                "scale_type": "major",
                "bpm": 100,
                "chords": [{"numeral": "I", "duration_beats": 4}],
            }
        )


def test_generate_seed_reproducibility(isolated_config_dir, tmp_path):
    """Same params + same seed = byte-identical MIDI files."""
    config.set_output_directory(tmp_path / "out")

    args = {
        "key_center": "C",
        "scale_type": "major",
        "bpm": 100,
        "chords": [
            {"numeral": "ii7", "duration_beats": 4, "voicing": "drop2"},
            {"numeral": "V7", "duration_beats": 4, "voicing": "drop2"},
            {"numeral": "Imaj7", "duration_beats": 8, "voicing": "drop2"},
        ],
        "humanize": {"velocity_range": 10, "timing_ms": 5, "base_velocity": 75},
        "seed": 42,
        "filename": "repro_test_1",
    }
    result1 = mcp_server.handle_generate_midi_progression(args)

    args["filename"] = "repro_test_2"
    result2 = mcp_server.handle_generate_midi_progression(args)

    bytes1 = Path(result1["filepath"]).read_bytes()
    bytes2 = Path(result2["filepath"]).read_bytes()
    assert bytes1 == bytes2


def test_call_tool_dispatcher_generate(isolated_config_dir, tmp_path):
    """The async call_tool dispatcher returns TextContent with JSON-encoded result."""
    config.set_output_directory(tmp_path / "out")

    response = asyncio.run(
        mcp_server.call_tool(
            "generate_midi_progression",
            {
                "key_center": "C",
                "scale_type": "major",
                "bpm": 100,
                "chords": [{"numeral": "I", "duration_beats": 4}],
            },
        )
    )

    assert len(response) == 1
    assert response[0].type == "text"
    payload = json.loads(response[0].text)
    assert payload["total_beats"] == 4
    assert "filepath" in payload


def test_call_tool_dispatcher_unknown_tool_raises():
    with pytest.raises(ValueError, match="Unknown tool"):
        asyncio.run(mcp_server.call_tool("nonexistent", {}))


def test_list_tools_returns_all_tools():
    tools = asyncio.run(mcp_server.list_tools())
    names = {t.name for t in tools}
    assert names == {
        "generate_midi_progression",
        "get_ableton_session_state",
        "set_output_directory",
        "send_to_ableton",
        "stream_to_midi_port",
        "install_ableton_integrations",
        "suggest_next_chord",
        "generate_song_structure",
        "list_vibes",
        "analyze_midi",
        "reharmonize",
    }
    # Schemas are non-trivial.
    schemas = {t.name: t.input_schema for t in tools}
    assert schemas["generate_midi_progression"]["required"] == [
        "key_center",
        "scale_type",
        "bpm",
        "chords",
    ]
    assert "track_index" in schemas["send_to_ableton"]["properties"]
    assert "port_name" in schemas["stream_to_midi_port"]["properties"]


def test_voicing_rootless_string_raises_migration_error(isolated_config_dir, tmp_path):
    """Passing voicing='rootless' (old API) raises a targeted migration error."""
    config.set_output_directory(tmp_path / "out")
    with pytest.raises(ValueError, match="rootless.*no longer a voicing option"):
        mcp_server.handle_generate_midi_progression(
            {
                "key_center": "C",
                "scale_type": "major",
                "bpm": 120,
                "chords": [
                    {"numeral": "I", "duration_beats": 4, "voicing": "rootless"}
                ],
            }
        )


def test_spread_plus_rootless_raises(isolated_config_dir, tmp_path):
    """voicing=spread combined with rootless=true raises a validation error."""
    config.set_output_directory(tmp_path / "out")
    with pytest.raises(ValueError, match="rootless.*spread"):
        mcp_server.handle_generate_midi_progression(
            {
                "key_center": "C",
                "scale_type": "major",
                "bpm": 120,
                "chords": [
                    {
                        "numeral": "I",
                        "duration_beats": 4,
                        "voicing": "spread",
                        "rootless": True,
                    }
                ],
            }
        )


def test_rootless_true_accepted(isolated_config_dir, tmp_path):
    """rootless=true is accepted as a separate field alongside a non-spread voicing."""
    out = tmp_path / "out"
    config.set_output_directory(out)
    result = mcp_server.handle_generate_midi_progression(
        {
            "key_center": "C",
            "scale_type": "major",
            "bpm": 120,
            "chords": [{"numeral": "Imaj7", "duration_beats": 4, "rootless": True}],
        }
    )
    assert "filepath" in result
    # Cmaj7 has 4 notes; rootless strips the root, leaving 3
    assert len(result["resolved"][0]["midi"]) == 3


def test_max_octave_field_accepted(isolated_config_dir, tmp_path):
    """max_octave field is accepted and passed through to GenerationRequest."""
    out = tmp_path / "out"
    config.set_output_directory(out)
    result = mcp_server.handle_generate_midi_progression(
        {
            "key_center": "C",
            "scale_type": "major",
            "bpm": 120,
            "chords": [{"numeral": "I", "duration_beats": 4}],
            "octave": 7,
            "max_octave": 4,
        }
    )
    # theory octave=7 → root MIDI (7+1)*12=96
    # _clamp_to_max_octave uses (n//12)-2: (96//12)-2=6 > max_octave=4
    # shift = (6-4)*12=24 → root at MIDI 72
    assert min(result["resolved"][0]["midi"]) == 72


def test_pattern_field_accepted(isolated_config_dir, tmp_path):
    """pattern field is accepted per chord and passed through."""
    out = tmp_path / "out"
    config.set_output_directory(out)
    result = mcp_server.handle_generate_midi_progression(
        {
            "key_center": "C",
            "scale_type": "harmonic_minor",
            "bpm": 120,
            "chords": [{"numeral": "i", "duration_beats": 4, "pattern": "arpeggio_up"}],
        }
    )
    assert result["resolved"][0]["pattern"] == "arpeggio_up"


def test_invalid_pattern_raises(isolated_config_dir, tmp_path):
    config.set_output_directory(tmp_path / "out")
    with pytest.raises(ValueError, match="Invalid pattern"):
        mcp_server.handle_generate_midi_progression(
            {
                "key_center": "C",
                "scale_type": "major",
                "bpm": 120,
                "chords": [
                    {"numeral": "I", "duration_beats": 4, "pattern": "dubstep_drop"}
                ],
            }
        )


class TestVoiceLeadPlumbing:
    def test_voice_lead_in_schema_with_default_false(self):
        from midison.mcp_server import GENERATE_MIDI_PROGRESSION_SCHEMA

        prop = GENERATE_MIDI_PROGRESSION_SCHEMA["properties"].get("voice_lead")
        assert prop is not None, "voice_lead missing from schema"
        assert prop["type"] == "boolean"
        assert prop["default"] is False

    def test_handler_passes_voice_lead_true_through(self):
        from midison.mcp_server import _build_generation_request

        req = _build_generation_request(
            {
                "key_center": "C",
                "scale_type": "major",
                "bpm": 120,
                "chords": [{"numeral": "I", "duration_beats": 4}],
                "voice_lead": True,
            }
        )
        assert req.voice_lead is True

    def test_handler_defaults_voice_lead_to_false(self):
        from midison.mcp_server import _build_generation_request

        req = _build_generation_request(
            {
                "key_center": "C",
                "scale_type": "major",
                "bpm": 120,
                "chords": [{"numeral": "I", "duration_beats": 4}],
            }
        )
        assert req.voice_lead is False


def test_handle_send_to_ableton(isolated_config_dir, tmp_path):
    config.set_output_directory(tmp_path / "out")
    from unittest.mock import MagicMock, patch

    mock_client = MagicMock()
    mock_client.inject_progression.return_value = {
        "status": "success",
        "track_index": 1,
        "clip_index": 2,
        "total_beats": 4.0,
        "notes_count": 4,
        "chords": ["ii7"],
        "fired": True,
    }

    with patch("midison.mcp_server.AbletonClient", return_value=mock_client):
        res = mcp_server.handle_send_to_ableton(
            {
                "key_center": "Eb",
                "scale_type": "major",
                "bpm": 120,
                "track_index": 1,
                "clip_index": 2,
                "fire": True,
                "chords": [{"numeral": "ii7", "duration_beats": 4.0}],
            }
        )

    assert res["status"] == "success"
    assert res["track_index"] == 1
    assert "file_path" in res


def test_handle_get_ableton_session_state():
    from unittest.mock import MagicMock, patch

    from midison.ableton import AbletonSessionState

    mock_client = MagicMock()
    mock_client.query_session_state.return_value = AbletonSessionState(
        connected=True,
        tempo=132.0,
        signature_numerator=3,
        signature_denominator=4,
        selected_track=1,
        selected_scene=2,
        root_note=7,  # G
        scale_name="Minor",
    )

    with patch("midison.mcp_server.AbletonClient", return_value=mock_client):
        res = mcp_server.handle_get_ableton_session_state({})

    assert res["connected"] is True
    assert res["tempo"] == 132.0
    assert res["time_signature"] == "3/4"
    assert res["selected_track"] == 1
    assert res["selected_scene"] == 2
    assert res["key_name"] == "G"
    assert res["scale_name"] == "Minor"


def test_call_tool_get_ableton_session_state():
    from unittest.mock import MagicMock, patch

    from midison.ableton import AbletonSessionState

    mock_client = MagicMock()
    mock_client.query_session_state.return_value = AbletonSessionState(connected=False)

    with patch("midison.mcp_server.AbletonClient", return_value=mock_client):
        content = asyncio.run(mcp_server.call_tool("get_ableton_session_state", {}))

    assert len(content) == 1
    data = json.loads(content[0].text)
    assert data["connected"] is False
    assert data["tempo"] == 120.0


def test_handle_send_to_ableton_auto_sync(isolated_config_dir, tmp_path):
    config.set_output_directory(tmp_path / "out")
    from unittest.mock import MagicMock, patch

    from midison.ableton import AbletonSessionState

    mock_client = MagicMock()
    mock_client.query_session_state.return_value = AbletonSessionState(
        connected=True,
        tempo=128.0,
        signature_numerator=4,
        signature_denominator=4,
        selected_track=3,
        selected_scene=5,
    )
    mock_client.inject_progression.return_value = {
        "status": "success",
        "track_index": 3,
        "clip_index": 5,
        "total_beats": 4.0,
        "notes_count": 4,
        "chords": ["I"],
        "fired": True,
    }

    with patch("midison.mcp_server.AbletonClient", return_value=mock_client):
        # Omit bpm, track_index, and clip_index
        res = mcp_server.handle_send_to_ableton(
            {
                "key_center": "C",
                "scale_type": "major",
                "chords": [{"numeral": "I", "duration_beats": 4.0}],
            }
        )

    assert res["status"] == "success"
    assert res["track_index"] == 3
    assert res["clip_index"] == 5
    assert res["session_synced"] is True
    assert res["session_tempo"] == 128.0
    assert "file_path" in res
    assert Path(res["file_path"]).exists()


def test_handle_stream_to_midi_port(isolated_config_dir, tmp_path):
    from unittest.mock import MagicMock, patch

    mock_resolved = MagicMock()
    mock_resolved.notes = [1, 2, 3, 4]
    mock_resolved.total_beats = 4.0
    mock_resolved.resolved_metadata = [{"numeral": "I"}]

    with patch(
        "midison.mcp_server.stream_progression", return_value=mock_resolved
    ) as mock_stream:
        res = mcp_server.handle_stream_to_midi_port(
            {
                "key_center": "C",
                "scale_type": "major",
                "bpm": 120,
                "port_name": "TestPort",
                "loop": False,
                "chords": [{"numeral": "I", "duration_beats": 4.0}],
            }
        )

    assert res["status"] == "success"
    assert res["port"] == "TestPort"
    assert res["notes_streamed"] == 4
    mock_stream.assert_called_once()


def test_handle_install_ableton_integrations(tmp_path):
    from unittest.mock import patch

    fake_osc = tmp_path / "Remote Scripts" / "AbletonOSC"
    fake_m4l = tmp_path / "Max Generators" / "Midison Generator.amxd"

    with (
        patch("midison.mcp_server.install_ableton_osc", return_value=fake_osc),
        patch("midison.mcp_server.install_m4l_device", return_value=fake_m4l),
    ):
        res = mcp_server.handle_install_ableton_integrations(
            {
                "install_ableton_osc": True,
                "install_max_generator": True,
            }
        )

    assert res["status"] == "success"
    assert "ableton_osc" in res["installed_paths"]
    assert "max_generator" in res["installed_paths"]


def test_list_tools_includes_songwriting_tools():
    tools = asyncio.run(mcp_server.list_tools())
    tool_names = {t.name for t in tools}
    assert "suggest_next_chord" in tool_names
    assert "generate_song_structure" in tool_names
    assert "list_vibes" in tool_names


def test_handle_suggest_next_chord():
    res = mcp_server.handle_suggest_next_chord(
        {
            "current_progression": "ii7 - V7",
            "key_center": "C",
            "scale_type": "major",
        }
    )
    assert res["status"] == "success"
    assert len(res["suggestions"]) >= 4
    numerals = [s["numeral"] for s in res["suggestions"]]
    assert "Imaj7" in numerals


def test_handle_generate_song_structure(isolated_config_dir, tmp_path):
    config.set_output_directory(tmp_path / "out")
    res = mcp_server.handle_generate_song_structure(
        {
            "template_id": "city_pop",
            "bpm": 118,
        }
    )
    assert res["status"] == "success"
    assert res["template_id"] == "city_pop"
    assert len(res["sections"]) == 4
    assert res["bpm"] == 118


def test_handle_list_vibes():
    res_all = mcp_server.handle_list_vibes({})
    assert res_all["status"] == "success"
    assert res_all["count"] >= 10

    res_filtered = mcp_server.handle_list_vibes({"query": "city pop"})
    assert res_filtered["status"] == "success"
    assert any(v["vibe_id"] == "melancholy_city_pop" for v in res_filtered["vibes"])


def test_handle_generate_midi_progression_with_vibe(isolated_config_dir, tmp_path):
    config.set_output_directory(tmp_path / "out")
    res = mcp_server.handle_generate_midi_progression(
        {
            "vibe": "melancholy_city_pop",
        }
    )
    assert "filepath" in res
    assert Path(res["filepath"]).exists()
    assert len(res["resolved"]) == 4


def test_handle_analyze_midi(tmp_path):
    gen = mcp_server.handle_generate_midi_progression(
        {
            "key_center": "Bb",
            "scale_type": "major",
            "bpm": 90,
            "chords": [
                {"numeral": n, "duration_beats": 4} for n in ("ii7", "V7", "Imaj7")
            ],
        }
    )
    result = mcp_server.handle_analyze_midi({"file_path": gen["filepath"]})
    assert result["status"] == "success"
    assert result["key_center"] == "Bb"
    assert result["progression"] == "ii7 - V7 - Imaj7"
    assert result["bpm"] == pytest.approx(90, abs=0.5)
    assert [c["chord_name"] for c in result["analysis"]] == ["Cm7", "F7", "Bbmaj7"]


def test_handle_analyze_midi_forced_key(tmp_path):
    gen = mcp_server.handle_generate_midi_progression(
        {
            "key_center": "C",
            "scale_type": "major",
            "bpm": 90,
            "chords": [{"numeral": "I", "duration_beats": 4}],
        }
    )
    result = mcp_server.handle_analyze_midi(
        {"file_path": gen["filepath"], "key_center": "G", "scale_type": "major"}
    )
    assert result["progression"] == "IV"


def test_handle_analyze_midi_requires_path():
    with pytest.raises(ValueError, match="file_path"):
        mcp_server.handle_analyze_midi({})


def test_handle_reharmonize():
    result = mcp_server.handle_reharmonize(
        {
            "progression": "ii7 - V7 - Imaj7",
            "key_center": "C",
            "techniques": ["tritone_sub", "backdoor"],
        }
    )
    assert result["status"] == "success"
    by = {r["technique"]: r for r in result["reharmonizations"]}
    assert by["tritone_sub"]["progression"] == "ii7 - bII7 - Imaj7"
    assert by["backdoor"]["progression"] == "iv7 - bVII7 - Imaj7"
    assert by["tritone_sub"]["explanation"]


def test_handle_reharmonize_reports_when_nothing_applies():
    result = mcp_server.handle_reharmonize({"progression": "I"})
    assert result["reharmonizations"] == []
    assert result["message"]
