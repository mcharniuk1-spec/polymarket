from sports_edge.research_store import dashboard_payload
from sports_edge.vercel_api import JsonHandler


class handler(JsonHandler):
    def do_GET(self):
        self.send_json(dashboard_payload().get("learning", {}), cache_seconds=30)
