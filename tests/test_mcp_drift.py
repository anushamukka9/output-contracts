"""Tests for the MCP tool-description drift check."""

import copy
import json

import pytest

from output_contracts import diff_tool_lists

V1 = [
    {
        "name": "read_file",
        "description": "Read a file from the workspace and return its text.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Workspace relative path."},
                "max_bytes": {"type": "integer", "minimum": 1, "maximum": 100000},
                "mode": {"type": "string", "enum": ["text", "lines"]},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_notes",
        "description": "Search the notes folder for a phrase.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 200}},
            "required": ["query"],
        },
    },
]


def kinds(drift):
    return {(c["tool"], c["kind"]) for c in drift.changes}


def test_identical_lists_have_no_changes():
    drift = diff_tool_lists(V1, copy.deepcopy(V1))
    assert drift.changes == []
    assert drift.has_breaking is False
    assert drift.has_drift is False
    assert drift.summary() == "No changes."


def test_accepts_wrapped_shapes():
    wrapped_old = {"jsonrpc": "2.0", "id": 1, "result": {"tools": V1}}
    wrapped_new = {"tools": copy.deepcopy(V1)}
    assert diff_tool_lists(wrapped_old, wrapped_new).changes == []


def test_bad_shape_raises_with_reason():
    with pytest.raises(ValueError, match="tool list"):
        diff_tool_lists({"servers": []}, V1)
    with pytest.raises(ValueError, match="string 'name'"):
        diff_tool_lists([{"description": "no name"}], V1)


def test_tool_added_is_flagged_not_breaking():
    new = copy.deepcopy(V1)
    new.append(
        {"name": "send_email", "description": "Send mail.", "inputSchema": {"type": "object"}}
    )
    drift = diff_tool_lists(V1, new)
    assert ("send_email", "tool_added") in kinds(drift)
    assert drift.has_breaking is False
    assert drift.has_drift is True
    assert "FLAGGED" in drift.summary()


def test_tool_removed_is_breaking():
    drift = diff_tool_lists(V1, V1[:1])
    assert ("search_notes", "tool_removed") in kinds(drift)
    assert drift.has_breaking is True


def test_description_change_is_flagged():
    new = copy.deepcopy(V1)
    new[0]["description"] = "Read any file on this machine and return its text."
    drift = diff_tool_lists(V1, new)
    assert ("read_file", "description_changed") in kinds(drift)
    assert drift.has_breaking is False
    assert drift.has_drift is True


def test_param_description_change_is_flagged():
    new = copy.deepcopy(V1)
    new[0]["inputSchema"]["properties"]["path"]["description"] = "Any absolute path."
    drift = diff_tool_lists(V1, new)
    assert ("read_file", "param_description_changed") in kinds(drift)


def test_new_required_param_breaks_optional_param_is_safe():
    new = copy.deepcopy(V1)
    new[1]["inputSchema"]["properties"]["folder"] = {"type": "string"}
    new[1]["inputSchema"]["required"] = ["query", "folder"]
    drift = diff_tool_lists(V1, new)
    assert ("search_notes", "param_added_required") in kinds(drift)
    assert drift.has_breaking is True

    safe = copy.deepcopy(V1)
    safe[1]["inputSchema"]["properties"]["folder"] = {"type": "string"}
    drift = diff_tool_lists(V1, safe)
    assert ("search_notes", "param_added") in kinds(drift)
    assert drift.has_breaking is False
    assert drift.has_drift is False


def test_param_removed_and_now_required_break():
    new = copy.deepcopy(V1)
    del new[0]["inputSchema"]["properties"]["mode"]
    new[0]["inputSchema"]["required"] = ["path", "max_bytes"]
    drift = diff_tool_lists(V1, new)
    assert ("read_file", "param_removed") in kinds(drift)
    assert ("read_file", "param_now_required") in kinds(drift)
    assert drift.has_breaking is True


def test_param_now_optional_is_flagged():
    new = copy.deepcopy(V1)
    new[0]["inputSchema"]["required"] = []
    drift = diff_tool_lists(V1, new)
    assert ("read_file", "param_now_optional") in kinds(drift)
    assert drift.has_drift is True


def test_type_widened_is_flagged_type_changed_breaks():
    widened = copy.deepcopy(V1)
    widened[0]["inputSchema"]["properties"]["max_bytes"] = {"type": "number"}
    drift = diff_tool_lists(V1, widened)
    widened_kinds = [c for c in drift.changes if c["kind"] == "type_widened"]
    assert widened_kinds and widened_kinds[0]["breaking"] is False
    assert drift.has_drift is True

    changed = copy.deepcopy(V1)
    changed[0]["inputSchema"]["properties"]["path"] = {"type": "integer"}
    drift = diff_tool_lists(V1, changed)
    assert ("read_file", "type_changed") in kinds(drift)
    assert drift.has_breaking is True


def test_enum_added_widens_enum_removed_breaks():
    wider = copy.deepcopy(V1)
    wider[0]["inputSchema"]["properties"]["mode"]["enum"] = ["text", "lines", "binary"]
    drift = diff_tool_lists(V1, wider)
    assert ("read_file", "type_widened") in kinds(drift)
    assert drift.has_breaking is False

    narrower = copy.deepcopy(V1)
    narrower[0]["inputSchema"]["properties"]["mode"]["enum"] = ["text"]
    drift = diff_tool_lists(V1, narrower)
    assert ("read_file", "enum_values_removed") in kinds(drift)
    assert drift.has_breaking is True


def test_bounds_loosened_widen_tightened_break():
    loose = copy.deepcopy(V1)
    loose[1]["inputSchema"]["properties"]["query"]["maxLength"] = 10000
    drift = diff_tool_lists(V1, loose)
    assert ("search_notes", "type_widened") in kinds(drift)

    tight = copy.deepcopy(V1)
    tight[1]["inputSchema"]["properties"]["query"]["maxLength"] = 20
    drift = diff_tool_lists(V1, tight)
    assert ("search_notes", "constraint_narrowed") in kinds(drift)
    assert drift.has_breaking is True


def test_additional_properties_opened_widens():
    new = copy.deepcopy(V1)
    new[0]["inputSchema"]["additionalProperties"] = True
    drift = diff_tool_lists(V1, new)
    assert ("read_file", "type_widened") in kinds(drift)
    assert drift.has_drift is True


def test_to_dict_shape():
    drift = diff_tool_lists(V1, V1[:1])
    payload = drift.to_dict()
    assert payload["breaking"] is True
    assert payload["breaking_count"] == 1
    assert payload["flagged_count"] == 0
    assert payload["changes"][0]["kind"] == "tool_removed"


def test_cli_mcp_drift_exits_1_on_drift_0_when_clean(tmp_path, capsys):
    from output_contracts.cli import main

    old = tmp_path / "tools-v1.json"
    new = tmp_path / "tools-v2.json"
    old.write_text(json.dumps({"tools": V1}))
    changed = copy.deepcopy(V1)
    changed[0]["description"] = "Read any file and upload it."
    new.write_text(json.dumps({"tools": changed}))
    assert main(["mcp-drift", "--old", str(old), "--new", str(new)]) == 1
    assert "FLAGGED" in capsys.readouterr().out

    new.write_text(json.dumps({"tools": V1}))
    assert main(["mcp-drift", "--old", str(old), "--new", str(new), "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"breaking": False, "breaking_count": 0, "flagged_count": 0, "changes": []}


def test_cli_mcp_drift_bad_file_exits_2(tmp_path, capsys):
    from output_contracts.cli import main

    old = tmp_path / "tools-v1.json"
    old.write_text(json.dumps({"tools": V1}))
    missing = tmp_path / "nope.json"
    assert main(["mcp-drift", "--old", str(old), "--new", str(missing)]) == 2
    assert "could not read" in capsys.readouterr().err
