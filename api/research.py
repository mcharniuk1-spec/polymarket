import json
from time import time
from urllib.parse import parse_qs, urlsplit

from sports_edge.research_store import dashboard_payload
from sports_edge.vercel_api import JsonHandler


class handler(JsonHandler):
    def do_GET(self):
        view = parse_qs(urlsplit(self.path).query).get("view")
        if view == ["decision-brief"]:
            from sports_edge.research_replay_correlations import distinct_market_pairs
            from sports_edge.research_zeta import BRIEF_URL, fetch_document

            try:
                payload = fetch_document(f'{BRIEF_URL}?minute={int(time()) // 60}')
                brief = json.loads(payload) if payload else None
                if isinstance(brief, dict) and brief.get("schema") == 1 and brief.get("paper_only") is True:
                    correlations = brief.get("correlations")
                    if isinstance(correlations, dict) and isinstance(correlations.get("correlations"), list):
                        correlations["correlations"] = distinct_market_pairs(correlations["correlations"])
                    return self.send_json(brief, cache_seconds=60)
            except (ValueError, RuntimeError):
                pass
            return self.send_json({"schema": 1, "status": "unavailable", "paper_only": True}, cache_seconds=15)
        if view in (["zeta"], ["zeta-universe"], ["paper-replay"]):
            from sports_edge.research_zeta import read_public_snapshot

            return self.send_json(read_public_snapshot(listings=view == ["zeta-universe"], replay=view == ["paper-replay"]), cache_seconds=60)
        self.send_json(dashboard_payload(summary=True), cache_seconds=30)
