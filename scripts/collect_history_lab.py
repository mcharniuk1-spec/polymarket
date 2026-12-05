"""Collect open issuer statements and licensed price samples into local compressed archives."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sports_edge import research_ipo_history as ipo
from sports_edge import research_open_filings as filings
from sports_edge.research import _archive_only


def capture(source, reader, archive):
    rows = []

    def observations():
        for row in reader():
            rows.append(row)
            yield row

    status = _archive_only(source, "quantitative", observations, archive)
    print(json.dumps(status))
    return status, rows if status["status"] == "ready" else []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cohort", choices=("ipo", "filings"))
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--summary", required=True, type=Path)
    parser.add_argument("--lookback-days", type=int, default=1200)
    parser.add_argument("--limit", type=int, default=5000)
    args = parser.parse_args()
    if not 1 <= args.limit <= 20_000 or not 1 <= args.lookback_days <= 20_000:
        parser.error("Use a 1–20,000 row limit and lookback in days")
    now = datetime.now(timezone.utc)
    if args.cohort == "ipo":
        _, asia = capture(ipo.SOURCE, lambda: ipo.collect_ipo_history(
            limit=args.limit, lookback_days=args.lookback_days, history_through_latest=True), args.archive)
        _, north_america = capture(ipo.US_PREVIEW_SOURCE, lambda: ipo.collect_us_ipo_preview(
            limit=args.limit, lookback_days=args.lookback_days), args.archive)
        last = now.astimezone(ZoneInfo("Asia/Taipei")).date() - timedelta(days=1)
        result = ipo.ipo_summary([*asia, *north_america], taiwan_requested_through=last)
    else:
        results = []
        catalogs = {"us-issuer-ir": filings.US_RELEASES[0][-1], "twse": filings.TWSE_DOCUMENTATION,
                    "eu-esef": filings.ESEF, "uk-companies-house": filings.UK_CATALOG}
        for provider in filings.PROVIDERS:
            status, records = capture(filings.SOURCE, lambda: filings.collect_open_filings(
                provider, limit=min(args.limit, 1200), lookback_days=args.lookback_days, now=now), args.archive)
            data = [row["data"] for row in records]
            results.append({"provider": provider, "status": "collected" if data else status["status"],
                            "rows": len(data), "catalog": catalogs[provider], "examples": data[:2]})
        result = {"sources": results, "totals": {"statements": sum(row["rows"] for row in results)}}
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.summary.write_text(json.dumps({**result, "as_of": now.isoformat()}, ensure_ascii=False, allow_nan=False, indent=2) +
                            "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
