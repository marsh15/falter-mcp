"""Print a Falter target configuration for the reference server, optionally with bugs on."""

import argparse
import json
import sys
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--bug", action="append", default=[], help="turn on a bug (see README.md)")
args = parser.parse_args()
command = [sys.executable, str(Path(__file__).with_name("server.py").resolve())]
for bug in args.bug:
    command += ["--bug", bug]
print(
    json.dumps(
        {
            "schema_version": "1",
            "id": "falter-reference",
            "command": command,
            "maintainer_owned": True,
            "protocol_revision": "auto",
            "transport": "stdio",
            "execution": "native",
            "identity": "falter-reference-v1",
            "budgets": {"schema_seconds": 5},
        },
        indent=2,
    )
)
