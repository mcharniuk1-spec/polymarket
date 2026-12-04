"""Run the research CLI or dashboard with the db_password field of a local file."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote


def value_from_file(path: Path, field: str) -> str:
    pattern = re.compile(rf"^{re.escape(field)}\s*:\s*(.*?)\s*$", re.IGNORECASE)
    with path.open(encoding="utf-8") as handle:
        fields = [match.group(1) for line in handle if (match := pattern.fullmatch(line))]
    if len(fields) != 1 or not fields[0]:
        raise ValueError("Missing or duplicate local configuration field")
    value = fields[0]
    if value.startswith('"'):
        value = json.loads(value)
    elif value.startswith("'"):
        if not value.endswith("'"):
            raise ValueError("Unclosed quoted configuration field")
        value = value[1:-1].replace("''", "'")
    if not value or any(char in value for char in "\r\n\x00"):
        raise ValueError("Invalid local configuration field")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", type=Path, required=True)
    parser.add_argument("--project-ref", required=True)
    parser.add_argument("--pooler-host", required=True)
    parser.add_argument("--enable-openai", action="store_true", help="Read the existing local OpenAI project key")
    parser.add_argument("mode", choices=("serve", "cli", "cycle"))
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9]{20}", args.project_ref):
        parser.error("Expected the 20-character Supabase project reference")
    if not re.fullmatch(r"[a-z0-9-]+\.pooler\.supabase\.com", args.pooler_host):
        parser.error("Expected the Supabase session pooler hostname from Connect")
    try:
        password = quote(value_from_file(args.credentials, "db_password"), safe="")
        if args.enable_openai:
            if not os.getenv("OPENAI_API_KEY", "").strip():
                os.environ["OPENAI_API_KEY"] = value_from_file(args.credentials, "openaikey")
        else:
            os.environ.pop("OPENAI_API_KEY", None)
    except (OSError, ValueError):
        parser.error("One of the requested fields could not be read from the local credentials file")
    os.environ["RESEARCH_DATABASE_URL"] = (
        f"postgresql://postgres.{args.project_ref}:{password}@{args.pooler_host}:5432/postgres"
    )
    module = {"serve": "sports_edge.app", "cli": "sports_edge.research", "cycle": "sports_edge.research_cycle"}[args.mode]
    root = Path(__file__).resolve().parent.parent
    os.chdir(root)
    os.execv(sys.executable, [sys.executable, "-m", module, *args.args])


if __name__ == "__main__":
    main()
