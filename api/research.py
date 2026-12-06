from urllib.parse import parse_qs, urlsplit

from sports_edge.research_store import dashboard_payload
from sports_edge.vercel_api import JsonHandler


class handler(JsonHandler):
    def do_GET(self):
        view = parse_qs(urlsplit(self.path).query).get("view")
        if view in (["zeta"], ["zeta-universe"], ["paper-replay"]):
            from sports_edge.research_zeta import read_public_snapshot

            return self.send_json(read_public_snapshot(listings=view == ["zeta-universe"], replay=view == ["paper-replay"]), cache_seconds=60)
        self.send_json(dashboard_payload(summary=True), cache_seconds=30)
