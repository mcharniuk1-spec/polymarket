"""Run the research CLI or dashboard with the db_password field of a local file."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote


def password_from_file(path: Path) -> str:
    pattern = re.compile(r"^db_password\s*:\s*(.*?)\s*$")
    with path.open(encoding="utf-8") as handle:
        fields = [match.group(1) for line in handle if (match := pattern.fullmatch(line))]
    if len(fields) != 1 or not fields[0]:
        raise ValueError("The local file must contain one db_password field")
    value = fields[0]
    if value.startswith('"'):
        value = json.loads(value)
    elif value.startswith("'"):
        if not value.endswith("'"):
            raise ValueError("Unclosed quoted database password")
        value = value[1:-1].replace("''", "'")
    if not value or any(char in value for char in "\r\n\x00"):
        raise ValueError("Invalid database password field")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", type=Path, required=True)
    parser.add_argument("--project-ref", required=True)
    parser.add_argument("--pooler-host", required=True)
    parser.add_argument("mode", choices=("serve", "cli"))
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9]{20}", args.project_ref):
        parser.error("Expected the 20-character Supabase project reference")
    if not re.fullmatch(r"[a-z0-9-]+\.pooler\.supabase\.com", args.pooler_host):
        parser.error("Expected the Supabase session pooler hostname from Connect")
    try:
        password = quote(password_from_file(args.credentials), safe="")
    except (OSError, ValueError):
        parser.error("The db_password field could not be read from the local credentials file")
    os.environ["RESEARCH_DATABASE_URL"] = (
        f"postgresql://postgres.{args.project_ref}:{password}@{args.pooler_host}:5432/postgres"
    )
    module = "sports_edge.app" if args.mode == "serve" else "sports_edge.research"
    root = Path(__file__).resolve().parent.parent
    os.chdir(root)
    os.execv(sys.executable, [sys.executable, "-m", module, *args.args])


if __name__ == "__main__":
    main()
