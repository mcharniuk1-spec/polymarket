import unittest
from datetime import date
from unittest.mock import patch

from sports_edge import research_political_history as history
from sports_edge.research_store import normalize


def time(value, precision):
    return {"datavalue": {"value": {
        "time": f"+{value}T00:00:00Z", "precision": precision,
        "calendarmodel": "http://www.wikidata.org/entity/Q1985727",
        "before": 0, "after": 0,
    }}}


def statement(ident, person, *, start=None, end=None, rank="normal", references=None):
    return {
        "id": ident, "rank": rank, "mainsnak": {"datavalue": {"value": {"id": person}}},
        "qualifiers": {"P580": start or [], "P582": end or []},
        "references": [{"snaks": {"P854": [{"datavalue": {"value": url}} for url in references or []]}}],
    }


class PoliticalHistoryEvidenceTests(unittest.TestCase):
    def test_precise_dates_and_latest_period_anchors_are_distinct(self):
        country = {"lastrevid": 777, "claims": {"P35": [
            statement("Q212$started", "Q123", start=[time("2023-02-00", 10)],
                      end=[time("2025-00-00", 9)], references=["https://source.example/record", "https://u:p@bad.example/"]),
            statement("Q212$undatedend", "Q456", start=[time("2025-12-03", 11)], end=[time("2026-00-00", 9)]),
            statement("Q212$multiple", "Q789", start=[time("2022-01-02", 11), time("2022-01-03", 11)]),
            statement("Q212$deprecated", "Q111", start=[time("2022-01-02", 11)], rank="deprecated"),
            statement("Q212$chronology", "Q112", start=[time("2025-03-01", 11)], end=[time("2025-02-28", 11)]),
        ]}}
        rows = list(history._wikidata_terms("UKR", "Q212", country, date(2020, 1, 1), date(2026, 12, 4)))
        self.assertEqual([(r["observed_at"], r["data"]["date_start"], r["data"]["time_precision"]) for r in rows], [
            ("2023-02-28", "2023-02-01", "month"),
            ("2025-12-31", "2025-01-01", "year"),
            ("2025-12-03", "2025-12-03", "day"),
        ])
        self.assertEqual(rows[0]["data"]["reference_urls"], ["https://source.example/record"])
        self.assertEqual(rows[0]["data"]["revision"], 777)
        self.assertEqual(rows[0]["data"]["verification"], "structured_secondary")
        self.assertTrue(all("available_at" not in row["data"] for row in rows))

    @patch.object(history, "_entities")
    def test_official_duplicate_is_kept_and_coverage_is_fair(self, entities):
        entities.side_effect = [
            {
                "Q212": {"claims": {"P35": [statement("Q212$1", "Q123", start=[time("2019-05-20", 11)])]}},
                "Q16": {"claims": {"P6": [statement("Q16$1", "Q456", start=[time("2025-03-01", 11)])]}},
            },
            {"Q123": {"labels": {"en": {"value": "Volodymyr Zelenskyy"}}},
             "Q456": {"labels": {"en": {"value": "Premier Example"}}}},
        ]
        rows = list(history.collect_political_history(
            limit=3, lookback_days=3000, countries=("UKR", "CAN"), now=date(2026, 12, 4),
        ))
        self.assertEqual([row["data"]["country"] for row in rows], ["UKR", "CAN", "UKR"])
        self.assertEqual(rows[-1]["key"], "UKR:official:zelenskyy-oath")
        self.assertEqual(rows[1]["data"]["role"], "head_of_government")
        self.assertEqual(rows[1]["data"]["person"], "Premier Example")
        for row in rows:
            self.assertEqual(normalize(row, "quantitative", history.SOURCE)["kind"], "political_event")

    def test_official_acts_do_not_conflate_impeachment_removal_and_resignation(self):
        rows = list(history.collect_political_history(
            limit=100, lookback_days=7300, countries=("UKR", "USA", "KOR", "BRA"),
            now=date(2026, 12, 4), include_structured=False,
        ))
        events = {row["key"]: row["data"]["operation"] for row in rows}
        self.assertEqual(events["UKR:official:rada-757-vii"], "constitutional_resolution")
        self.assertEqual(events["USA:official:trump-second-house-vote"], "impeachment_vote")
        self.assertEqual(events["USA:official:trump-second-senate-acquittal"], "acquittal")
        self.assertEqual(events["KOR:official:yoon-removal"], "removal")
        self.assertEqual(events["BRA:official:rousseff-removal"], "removal")
        self.assertTrue(all(row["data"]["verification"] == "official_record" for row in rows))
        with self.assertRaisesRegex(ValueError, "registered country"):
            list(history.collect_political_history(limit=1, lookback_days=3, countries=("EMU",)))


if __name__ == "__main__":
    unittest.main()
