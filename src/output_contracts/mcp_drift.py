"""MCP tool-description drift: compare two versions of a tool list.

An MCP server tells the model what it can do through its tool list:
names, descriptions, and input schemas. That list is part of the
prompt surface. When a server updates and the list quietly changes,
a new tool appears, a description starts asking for something new, or
a parameter suddenly accepts much more than it used to, the agent is
effectively running against a different server than the one that was
reviewed. Nothing crashes. That is the problem.

This module compares two tool lists (the shape an MCP ``tools/list``
response returns) and reports every change, marking the ones that can
break a client or widen what a tool accepts. It reads the advertised
list only. It never calls the server, so it cannot see behavior that
changed behind an unchanged description. That limit is stated in the
docs and it is real.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

# JSON Schema bounds where a higher value narrows what is accepted.
_LOWER_BOUNDS = ("minLength", "minItems", "minimum")
# Bounds where a lower value narrows what is accepted.
_UPPER_BOUNDS = ("maxLength", "maxItems", "maximum")


@dataclass
class ToolDrift:
    """Outcome of comparing two MCP tool lists."""

    changes: list[dict[str, Any]] = field(default_factory=list)

    @property
    def breaking_changes(self) -> list[dict[str, Any]]:
        return [c for c in self.changes if c["breaking"]]

    @property
    def flagged_changes(self) -> list[dict[str, Any]]:
        """Changes that are not breaking but should not pass silently."""
        return [
            c for c in self.changes if not c["breaking"] and c["severity"] in ("high", "medium")
        ]

    @property
    def has_breaking(self) -> bool:
        return any(c["breaking"] for c in self.changes)

    @property
    def has_drift(self) -> bool:
        """True when anything a reviewer should look at changed."""
        return bool(self.breaking_changes or self.flagged_changes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "breaking": self.has_breaking,
            "breaking_count": len(self.breaking_changes),
            "flagged_count": len(self.flagged_changes),
            "changes": self.changes,
        }

    def summary(self) -> str:
        if not self.changes:
            return "No changes."
        lines = []
        for change in self.changes:
            if change["breaking"]:
                mark = "BREAKING"
            elif change in self.flagged_changes:
                mark = "FLAGGED "
            else:
                mark = "safe    "
            lines.append(f"{mark} {change['tool']}: {change['detail']}")
        return "\n".join(lines)


def _tool_list(value: Any) -> list[dict[str, Any]]:
    """Accept a tool list in any of the shapes callers actually have.

    A bare list, a dict with a ``tools`` key, or a full JSON-RPC
    response dict with ``result.tools``. Anything else is a caller
    error and raises ValueError with the shape named.
    """
    tools: Any = value
    if isinstance(value, dict):
        if "tools" in value:
            tools = value["tools"]
        elif isinstance(value.get("result"), dict) and "tools" in value["result"]:
            tools = value["result"]["tools"]
    if not isinstance(tools, list):
        raise ValueError(
            "expected a tool list: a list, a dict with a 'tools' key, "
            "or a JSON-RPC response with 'result.tools'"
        )
    for tool in tools:
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
            raise ValueError("every tool must be an object with a string 'name'")
    return tools


def _add(
    changes: list[dict[str, Any]],
    tool: str,
    kind: str,
    severity: str,
    breaking: bool,
    detail: str,
) -> None:
    changes.append(
        {"tool": tool, "kind": kind, "severity": severity, "breaking": breaking, "detail": detail}
    )


def _type_set(schema: dict[str, Any]) -> set[str] | None:
    raw = schema.get("type")
    if raw is None:
        return None
    if isinstance(raw, list):
        return {str(item) for item in raw}
    return {str(raw)}


def _is_widening(old_types: set[str] | None, new_types: set[str] | None) -> bool:
    """True when every value the old type accepted is still accepted."""
    if old_types is None:
        return False
    if new_types is None:
        return True  # the type constraint went away entirely
    if old_types <= new_types:
        return True
    # Every integer is a number, so integer to number widens.
    return old_types == {"integer"} and "number" in new_types and new_types <= {"integer", "number"}


def _diff_bounds(
    old: dict[str, Any], new: dict[str, Any], tool: str, label: str, changes: list[dict[str, Any]]
) -> None:
    for key in _LOWER_BOUNDS:
        _diff_one_bound(old, new, tool, label, changes, key, higher_narrows=True)
    for key in _UPPER_BOUNDS:
        _diff_one_bound(old, new, tool, label, changes, key, higher_narrows=False)


def _diff_one_bound(
    old: dict[str, Any],
    new: dict[str, Any],
    tool: str,
    label: str,
    changes: list[dict[str, Any]],
    key: str,
    higher_narrows: bool,
) -> None:
    in_old, in_new = key in old, key in new
    if not in_old and not in_new:
        return
    if in_old and in_new and old[key] == new[key]:
        return
    if in_new and not in_old:
        narrowed = True
        detail = f"{label}: {key} added ({new[key]}); values that were accepted can now be refused"
    elif in_old and not in_new:
        narrowed = False
        detail = f"{label}: {key} removed (was {old[key]}); the tool now accepts more than it did"
    else:
        narrowed = (new[key] > old[key]) if higher_narrows else (new[key] < old[key])
        if narrowed:
            detail = (
                f"{label}: {key} changed from {old[key]} to {new[key]}, which narrows the input"
            )
        else:
            detail = f"{label}: {key} changed from {old[key]} to {new[key]}, which widens the input"
    if narrowed:
        _add(changes, tool, "constraint_narrowed", "high", True, detail)
    else:
        _add(changes, tool, "type_widened", "medium", False, detail)


def _diff_schema(
    old: dict[str, Any], new: dict[str, Any], tool: str, label: str, changes: list[dict[str, Any]]
) -> None:
    """Compare one parameter schema (or a nested piece of one)."""
    old_types, new_types = _type_set(old), _type_set(new)
    if old_types != new_types:
        if _is_widening(old_types, new_types):
            _add(
                changes,
                tool,
                "type_widened",
                "medium",
                False,
                f"{label}: type widened from {sorted(old_types or ['any'])} "
                f"to {sorted(new_types or ['any'])}; the tool now accepts more than it did",
            )
        else:
            _add(
                changes,
                tool,
                "type_changed",
                "high",
                True,
                f"{label}: type changed from {sorted(old_types or ['any'])} "
                f"to {sorted(new_types or ['any'])}",
            )
            return

    _diff_bounds(old, new, tool, label, changes)

    old_enum = old.get("enum")
    new_enum = new.get("enum")
    if isinstance(old_enum, list) or isinstance(new_enum, list):
        old_values = {json.dumps(v, sort_keys=True) for v in old_enum or []}
        new_values = {json.dumps(v, sort_keys=True) for v in new_enum or []}
        if old_enum is not None and new_enum is None:
            _add(
                changes,
                tool,
                "type_widened",
                "medium",
                False,
                f"{label}: the enum constraint went away; any value is now accepted",
            )
        elif old_values != new_values:
            removed = sorted(old_values - new_values)
            added = sorted(new_values - old_values)
            if removed:
                _add(
                    changes,
                    tool,
                    "enum_values_removed",
                    "high",
                    True,
                    f"{label}: allowed values removed: {removed}",
                )
            if added:
                _add(
                    changes,
                    tool,
                    "type_widened",
                    "medium",
                    False,
                    f"{label}: allowed values added: {added}; the tool now accepts more",
                )

    if old.get("format") != new.get("format"):
        if "format" in new:
            _add(
                changes,
                tool,
                "constraint_narrowed",
                "high",
                True,
                f"{label}: format {'added' if 'format' not in old else 'changed'} "
                f"to {new.get('format')!r}; values that were accepted can now be refused",
            )
        else:
            _add(
                changes,
                tool,
                "type_widened",
                "medium",
                False,
                f"{label}: format constraint removed (was {old.get('format')!r})",
            )

    old_props = old.get("properties")
    new_props = new.get("properties")
    if isinstance(old_props, dict) or isinstance(new_props, dict):
        _diff_properties(old, new, tool, label, changes)

    old_items, new_items = old.get("items"), new.get("items")
    if isinstance(old_items, dict) and isinstance(new_items, dict):
        _diff_schema(old_items, new_items, tool, f"{label}[]", changes)
    elif isinstance(old_items, dict) and new_items is None and "items" in new:
        _add(
            changes,
            tool,
            "type_widened",
            "medium",
            False,
            f"{label}: item schema removed; array items are no longer checked",
        )


def _diff_properties(
    old: dict[str, Any], new: dict[str, Any], tool: str, label: str, changes: list[dict[str, Any]]
) -> None:
    old_props = old.get("properties") or {}
    new_props = new.get("properties") or {}
    old_required = set(old.get("required") or [])
    new_required = set(new.get("required") or [])
    prefix = "" if label == "input" else f"{label}."

    for name in sorted(new_props.keys() - old_props.keys()):
        if name in new_required:
            _add(
                changes,
                tool,
                "param_added_required",
                "high",
                True,
                f"parameter {prefix}{name!r} was added and is required; "
                "callers that do not send it will fail",
            )
        else:
            _add(
                changes,
                tool,
                "param_added",
                "low",
                False,
                f"parameter {prefix}{name!r} was added as optional",
            )
    for name in sorted(old_props.keys() - new_props.keys()):
        _add(
            changes,
            tool,
            "param_removed",
            "high",
            True,
            f"parameter {prefix}{name!r} was removed; callers still sending it are "
            "talking to a different tool than they reviewed",
        )
    for name in sorted(old_props.keys() & new_props.keys()):
        if name in new_required and name not in old_required:
            _add(
                changes,
                tool,
                "param_now_required",
                "high",
                True,
                f"parameter {prefix}{name!r} is now required; callers that omit it will fail",
            )
        elif name in old_required and name not in new_required:
            _add(
                changes,
                tool,
                "param_now_optional",
                "medium",
                False,
                f"parameter {prefix}{name!r} is no longer required; "
                "the tool now accepts calls it used to refuse",
            )
        old_param, new_param = old_props[name], new_props[name]
        if isinstance(old_param, dict) and isinstance(new_param, dict):
            _diff_schema(old_param, new_param, tool, f"{prefix}{name}", changes)
        if isinstance(old_param, dict) and isinstance(new_param, dict):
            if old_param.get("description") != new_param.get("description"):
                _add(
                    changes,
                    tool,
                    "param_description_changed",
                    "medium",
                    False,
                    f"parameter {prefix}{name!r}: its description changed; "
                    "descriptions are instructions to the model, so a wording "
                    "change is a behavior change",
                )

    if old.get("additionalProperties") != new.get("additionalProperties"):
        if new.get("additionalProperties") is True or isinstance(
            new.get("additionalProperties"), dict
        ):
            _add(
                changes,
                tool,
                "type_widened",
                "medium",
                False,
                "input: undeclared parameters are now accepted; "
                "the tool takes more than its schema names",
            )
        elif new.get("additionalProperties") is False:
            _add(
                changes,
                tool,
                "constraint_narrowed",
                "high",
                True,
                "input: undeclared parameters are now refused; callers sending extras will fail",
            )


def _diff_tool(old: dict[str, Any], new: dict[str, Any], changes: list[dict[str, Any]]) -> None:
    name = str(old["name"])
    if old.get("description") != new.get("description"):
        if not old.get("description"):
            detail = (
                "a description appeared where there was none; descriptions are "
                "instructions to the model, so this changes what the tool asks for"
            )
        elif not new.get("description"):
            detail = (
                "the description was removed; the model now picks and calls this "
                "tool with less guidance than it had"
            )
        else:
            detail = (
                "the description changed; descriptions are instructions to the "
                "model, so a silent wording change is a silent behavior change"
            )
        _add(changes, name, "description_changed", "medium", False, detail)

    old_schema = old.get("inputSchema") or old.get("input_schema") or {}
    new_schema = new.get("inputSchema") or new.get("input_schema") or {}
    if not isinstance(old_schema, dict) or not isinstance(new_schema, dict):
        _add(
            changes,
            name,
            "type_changed",
            "high",
            True,
            "the input schema stopped being an object; callers cannot trust its shape",
        )
        return
    _diff_properties(old_schema, new_schema, name, "input", changes)
    # Top level bounds and types on the input object itself are rare, but
    # a type change there still matters, so compare the shell too.
    old_shell = {k: v for k, v in old_schema.items() if k in ("type", "additionalProperties")}
    new_shell = {k: v for k, v in new_schema.items() if k in ("type", "additionalProperties")}
    if old_shell.get("type") != new_shell.get("type"):
        _add(
            changes,
            name,
            "type_changed",
            "high",
            True,
            f"input: type changed from {old_shell.get('type')!r} to {new_shell.get('type')!r}",
        )


def diff_tool_lists(old: Any, new: Any) -> ToolDrift:
    """Compare two MCP tool lists and report the drift.

    Accepts bare lists, dicts with a ``tools`` key, or full JSON-RPC
    ``tools/list`` responses. Returns a ToolDrift: ``has_breaking`` for
    changes that can break a caller, ``flagged_changes`` for changes
    that widen a tool or rewrite its description and should never pass
    silently, even though nothing breaks outright.
    """
    old_tools = {str(t["name"]): t for t in _tool_list(old)}
    new_tools = {str(t["name"]): t for t in _tool_list(new)}
    changes: list[dict[str, Any]] = []

    for name in sorted(new_tools.keys() - old_tools.keys()):
        _add(
            changes,
            name,
            "tool_added",
            "medium",
            False,
            "a new tool appeared; it was not in the list that was reviewed, "
            "so nothing has approved what it does",
        )
    for name in sorted(old_tools.keys() - new_tools.keys()):
        _add(
            changes,
            name,
            "tool_removed",
            "high",
            True,
            "the tool is gone; agents that call it will fail, and a rename "
            "looks exactly like this, so check for one",
        )
    for name in sorted(old_tools.keys() & new_tools.keys()):
        _diff_tool(old_tools[name], new_tools[name], changes)
    return ToolDrift(changes=changes)
