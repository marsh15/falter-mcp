"""Print a target configuration using this checkout's Python and demo script."""

import argparse
import json
import sys
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "mode",
    choices=[
        "broken",
        "fixed",
        "invalid-output",
        "wrong-read",
        "duplicate-effect",
        "reject-repeat",
        "cursor-loop",
        "missing-item",
    ],
)
parser.add_argument("--kind", choices=["file", "state", "fetch"], default="file")
parser.add_argument("--revision", choices=["2025-11-25", "2026-07-28"], default="2025-11-25")
args = parser.parse_args()
if args.kind != "file" and args.mode == "invalid-output":
    parser.error("invalid-output mode is available only for the file demo")
if (
    args.mode in {"wrong-read", "duplicate-effect", "reject-repeat", "cursor-loop", "missing-item"}
    and args.kind != "state"
):
    parser.error("the selected defect mode requires the state demo")
script = "file_writer.py" if args.kind == "file" else f"{args.kind}_server.py"
identity = "falter-demo-v2" if args.kind == "file" else f"falter-{args.kind}-demo-v1"
print(
    json.dumps(
        {
            "schema_version": "1",
            "id": f"{args.kind}-{args.mode}",
            "command": [
                sys.executable,
                str(Path(__file__).with_name(script).resolve()),
                args.mode,
            ],
            "maintainer_owned": True,
            "protocol_revision": args.revision,
            "transport": "stdio",
            "execution": "native",
            "identity": identity,
            "budgets": {"schema_seconds": 10},
        },
        indent=2,
    )
)
