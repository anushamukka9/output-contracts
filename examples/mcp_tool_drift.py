"""Compare two versions of an MCP tool list and print the drift report.

Run it:  python examples/mcp_tool_drift.py

Version 2 of this small file server reads differently than version 1:
the read_file description now says anywhere on this machine, its byte
limit widened and lost its cap, undeclared parameters are accepted, a
search parameter became required with a tighter length limit, and a
brand new send_summary tool appeared. None of that crashes anything.
The drift check is what notices.
"""

import json
from pathlib import Path

from output_contracts import diff_tool_lists

HERE = Path(__file__).parent


def main() -> None:
    old = json.loads((HERE / "tools-v1.json").read_text(encoding="utf-8"))
    new = json.loads((HERE / "tools-v2.json").read_text(encoding="utf-8"))
    drift = diff_tool_lists(old, new)
    print(drift.summary())
    print()
    print("Breaking changes:", len(drift.breaking_changes))
    print("Flagged changes:", len(drift.flagged_changes))
    print("Safe to treat as the same server:", not drift.has_drift)


if __name__ == "__main__":
    main()
