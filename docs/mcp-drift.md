# MCP tool-description drift

An MCP server describes itself to the model in its tool list: tool
names, descriptions, and input schemas. That description is not
documentation on the side. The model reads it to decide what to call
and how, so it is part of the prompt surface, and it is part of what
you reviewed when you decided to trust the server.

Servers update. When the tool list changes silently, the agent is
running against a different server than the one that was reviewed,
and nothing crashes to tell you. The drift check compares two
versions of a tool list and reports what changed, in plain lines,
before you accept the new version.

```bash
output-contracts mcp-drift --old tools-v1.json --new tools-v2.json
# FLAGGED  send_summary: a new tool appeared; it was not in the list that was reviewed
# BREAKING search_notes: parameter 'folder' was added and is required; callers that do not send it will fail
# exit code 1 when a breaking or flagged change is found
```

Add `--format json` for a machine-readable report. The input can be
a bare list of tools, a dict with a `tools` key, or a full JSON-RPC
`tools/list` response. Save one list when you review a server, then
diff the next version against it in CI: exit 0 means nothing a
reviewer needs to see, 1 means drift, 2 means a file could not be
read or was not a tool list.

In Python:

```python
from output_contracts import diff_tool_lists

drift = diff_tool_lists(old_tools, new_tools)  # lists or tools/list payloads
drift.has_breaking        # can break a caller
drift.has_drift           # breaking, or flagged as worth a look
drift.flagged_changes     # widenings and description changes
print(drift.summary())    # one line per change
```

See [examples/mcp_tool_drift.py](../examples/mcp_tool_drift.py) for
a runnable walkthrough, with the two sample lists in
[examples/tools-v1.json](../examples/tools-v1.json) and
[examples/tools-v2.json](../examples/tools-v2.json), and the report
they produce in
[examples/mcp-drift-report.txt](../examples/mcp-drift-report.txt).

## What counts as breaking

- A tool is removed. A rename looks exactly like a removal plus an
  addition, so the report tells you to check for one.
- A parameter is removed, a new parameter is required, or an optional
  parameter becomes required.
- A parameter type changes to something that is not a widening, a
  bound tightens, a format is added or changed, enum values are
  removed, or undeclared parameters stop being accepted.

## What gets flagged, even though nothing breaks

These widen what a tool accepts or rewrite what it tells the model.
They cannot break a caller, which is exactly why they pass silently
without a check:

- A new tool appears.
- A tool or parameter description changes, appears, or is removed.
  Descriptions are instructions to the model, so a wording change is
  a behavior change.
- A parameter type widens: integer to number, a type list grows, a
  type or enum constraint goes away, a bound loosens or is removed,
  a parameter becomes optional, or undeclared parameters start being
  accepted.

Adding an optional parameter is reported as safe. Everything else is
on the page, marked, so a reviewer sees the whole change in one pass.

## Honest limitations

- This compares the advertised list only. It never calls the server,
  so a server that kept its descriptions and changed its behavior
  behind them produces a clean report. Pin and review behavior some
  other way; this check covers the description layer.
- It cannot tell a rename from a removal plus an addition, and it
  cannot tell a careful description edit from a malicious one. It
  flags both for a human. That is the job.
- Free text is compared exactly. A typo fix in a description flags
  the same as a scope change. I would rather review a typo than miss
  the scope change hiding as one.
