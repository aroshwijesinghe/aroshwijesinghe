import os
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from xml.etree import ElementTree
import generate_stats as stats
import generate_contribution_landscape as land


def calendar_payload(weeks, total, restricted=0, subject="user"):
    collection = {
        "restrictedContributionsCount": restricted,
        "contributionCalendar": {"weeks": weeks, "totalContributions": total},
    }
    return {subject: {"login": "test", "contributionsCollection": collection}}


class CalendarTest(unittest.TestCase):
    def test_shared_calendar(self):
        today = datetime.now(stats.COLOMBO).date()
        start = today - timedelta(days=364)
        days = [{"date": (start + timedelta(days=i)).isoformat(),
                 "contributionCount": 2 if i in (0, 363, 364) else 0,
                 "contributionLevel": "FIRST_QUARTILE"} for i in range(365)]
        weeks = []
        for day in days:
            if not weeks or datetime.fromisoformat(day["date"]).weekday() == 6:
                weeks.append({"contributionDays": []})
            weeks[-1]["contributionDays"].append(day)

        def landscape_query(doc, variables=None, label="query"):
            if label == "viewer":
                return {"viewer": {"login": "cursor[bot]"}}
            return calendar_payload(weeks, 6, restricted=4)

        with patch.object(land.GitHub, "query", side_effect=landscape_query) as query:
            recent = land.fetch_landscape("test", "test")
            self.assertGreaterEqual(query.call_count, 2)
        old = start - timedelta(days=1)

        def fetch(doc, variables, label):
            if label == "user":
                return {"user": {"createdAt": old.isoformat() + "T00:00:00Z", "id": "test"}}
            if variables["to"][:10] != old.isoformat():
                return calendar_payload([], 0)
            return calendar_payload([{"contributionDays": [
                {"date": old.isoformat(), "contributionCount": 5},
                {"date": start.isoformat(), "contributionCount": 99}]}], 5)

        with patch.object(stats.GitHub, "probe"), patch.object(stats.GitHub, "query", side_effect=fetch), \
             patch.object(stats, "paginate_repos", return_value=[]), patch.object(stats, "paginate_contributed", return_value=[]):
            dashboard = stats.build_dashboard("test", "test", recent)
        # Lifetime is the last-year calendar plus the earlier day only. The
        # overlapping last-year day stays at the landscape count, and restricted
        # contributions are not added on top of the calendar total.
        self.assertEqual((recent.total, dashboard.total, dashboard.current_days), (6, 11, 2))
        ElementTree.fromstring(stats.render(dashboard))
        ElementTree.fromstring(land.render(recent))
        with patch.object(land.GitHub, "query", side_effect=lambda doc, variables=None, label="query": (
            {"viewer": {"login": "cursor[bot]"}} if label == "viewer" else calendar_payload(weeks, 7)
        )):
            with self.assertRaises(land.GitHubError):
                land.fetch_landscape("test", "test")

    def test_viewer_calendar_used_for_owner_pat(self):
        today = datetime.now(stats.COLOMBO).date()
        start = today - timedelta(days=1)
        days = [
            {"date": start.isoformat(), "contributionCount": 3, "contributionLevel": "FIRST_QUARTILE"},
            {"date": today.isoformat(), "contributionCount": 4, "contributionLevel": "SECOND_QUARTILE"},
        ]
        weeks = [{"contributionDays": days}]

        def query(doc, variables=None, label="query"):
            if label == "viewer":
                return {"viewer": {"login": "aroshwijesinghe"}}
            if "viewer" in doc:
                return calendar_payload(weeks, 7, restricted=2, subject="viewer")
            raise AssertionError("owner PAT should query viewer, not user(login)")

        with patch.object(land.GitHub, "query", side_effect=query):
            recent = land.fetch_landscape("pat", "aroshwijesinghe")
        self.assertEqual(recent.total, 7)
        self.assertEqual(sum(cell.count for cell in recent.days), 7)

    def test_empty_stats_token_falls_back(self):
        env = {"STATS_TOKEN": "  ", "GH_TOKEN": "", "GITHUB_TOKEN": "workflow-token"}
        with patch.dict(os.environ, env, clear=False):
            self.assertEqual(stats.load_token(), "workflow-token")
            self.assertEqual(land.load_token(), "workflow-token")
        env = {"STATS_TOKEN": "pat-token", "GH_TOKEN": "gh-token", "GITHUB_TOKEN": "workflow-token"}
        with patch.dict(os.environ, env, clear=False):
            self.assertEqual(stats.load_token(), "pat-token")
            self.assertEqual(land.load_token(), "pat-token")

    def test_year_windows_stay_under_one_year(self):
        now = datetime(2026, 12, 23, 13, 0, 0, tzinfo=stats.timezone.utc)
        windows = stats.calendar_windows(2026, now)
        self.assertEqual(len(windows), 2)
        for start, end in windows:
            self.assertLessEqual((end - start).days, 366)
            self.assertLessEqual(start, end)
        self.assertEqual(windows[0][0].date().isoformat(), "2026-01-01")
        self.assertEqual(windows[1][1], now)


if __name__ == "__main__":
    unittest.main()
