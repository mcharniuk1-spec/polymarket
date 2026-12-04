from urllib.parse import parse_qs, urlparse

from sports_edge.research_store import briefing_payload
from sports_edge.vercel_api import JsonHandler


class handler(JsonHandler):
    def do_GET(self):
        country = parse_qs(urlparse(self.path).query).get("country", [None])[0]
        try:
            self.send_json(briefing_payload(country), cache_seconds=60)
        except ValueError:
            self.send_json({"status": "invalid_country"}, status=400)
