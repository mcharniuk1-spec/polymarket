from sports_edge.research_store import dashboard_payload
from sports_edge.vercel_api import JsonHandler


class handler(JsonHandler):
    def do_GET(self):
        snapshot = dashboard_payload()
        snapshot.pop("learning", None)
        self.send_json(snapshot, cache_seconds=30)
