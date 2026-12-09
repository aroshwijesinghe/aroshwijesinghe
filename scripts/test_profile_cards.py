import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from xml.etree import ElementTree
import generate_stats as stats
import generate_contribution_landscape as land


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

        def response(weeks, total):
            return {"user": {"contributionsCollection": {"contributionCalendar":
                    {"weeks": weeks, "totalContributions": total}}}}

        with patch.object(land.GitHub, "query", return_value=response(weeks, 6)) as query:
            recent = land.fetch_landscape("test", "test")
            query.assert_called_once()
        old = start - timedelta(days=1)
        def fetch(doc, variables, label):
            if label == "user":
                return {"user": {"createdAt": old.isoformat() + "T00:00:00Z", "id": "test"}}
            if variables["to"][:10] != old.isoformat():
                return response([], 0)
            return response([{"contributionDays": [
                {"date": old.isoformat(), "contributionCount": 5},
                {"date": start.isoformat(), "contributionCount": 99}]}], 5)

        with patch.object(stats.GitHub, "probe"), patch.object(stats.GitHub, "query", side_effect=fetch), \
             patch.object(stats, "paginate_repos", return_value=[]), patch.object(stats, "paginate_contributed", return_value=[]):
            dashboard = stats.build_dashboard("test", "test", recent)
        self.assertEqual((recent.total, dashboard.total, dashboard.current_days), (6, 11, 2))
        ElementTree.fromstring(stats.render(dashboard))
        ElementTree.fromstring(land.render(recent))
        with patch.object(land.GitHub, "query", return_value=response(weeks, 7)):
            with self.assertRaises(land.GitHubError):
                land.fetch_landscape("test", "test")


if __name__ == "__main__":
    unittest.main()
