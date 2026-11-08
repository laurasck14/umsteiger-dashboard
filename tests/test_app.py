import unittest
import re
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from umsteiger_dashboard.app import _render_daily_chart, _render_page, _state_from_uploads, _render_win_counts
from umsteiger_dashboard.models import DailyPoint, DailyScoreSeries, ScoreRecord, WinCount


class AppRenderingTests(unittest.TestCase):
    def test_daily_chart_stacks_faces_for_shared_peak_datapoints(self) -> None:
        points = [DailyPoint(date="2026-04-05", score=500)]
        chart = _render_daily_chart(
            [
                DailyScoreSeries(player="Salvatore Lauricella", color="#7DAD4C", points=points),
                DailyScoreSeries(player="Antonio Robert", color="#DA421E", points=points),
            ]
        )

        portrait_tags = re.findall(r'<image[^>]*class="daily-portrait"[^>]*/>', chart)
        portraits = [
            (re.search(r' x="([\d.]+)"', tag).group(1), re.search(r' y="([\d.]+)"', tag).group(1))
            for tag in portrait_tags
        ]
        self.assertEqual(len(portraits), 2)
        self.assertEqual(portraits[0][0], portraits[1][0])
        self.assertNotEqual(portraits[0][1], portraits[1][1])

    def test_daily_chart_places_face_on_latest_highest_score(self) -> None:
        points = [
            DailyPoint(date="2026-04-03", score=500),
            DailyPoint(date="2026-04-04", score=420),
            DailyPoint(date="2026-04-05", score=500),
        ]

        chart = _render_daily_chart([DailyScoreSeries(player="Laura Santa Cruz", color="#007A5B", points=points)])

        portrait_index = chart.index('class="daily-portrait"')
        self.assertGreater(portrait_index, chart.index('data-date="2026-04-05"'))
        self.assertGreater(portrait_index, chart.index('data-date="2026-04-03"'))

    def test_daily_chart_includes_jorge_dussans_portrait(self) -> None:
        chart = _render_daily_chart(
            [
                DailyScoreSeries(
                    player="Jorge Dussán",
                    color="#2563eb",
                    points=[DailyPoint(date="2026-04-05", score=500)],
                )
            ]
        )

        self.assertIn('href="/assets/Jorge_Duss%C3%A1n.jpg"', chart)
        self.assertIn('aria-label="Portrait of Jorge Dussán"', chart)

    def test_daily_chart_labels_every_third_date_and_exposes_filters(self) -> None:
        points = [DailyPoint(date=f"2026-09-{day:02d}", score=day * 10) for day in range(1, 17)]
        chart = _render_daily_chart([DailyScoreSeries(player="Laura", color="#007A5B", points=points)])

        self.assertEqual(chart.count("class=\"daily-date-label\""), 16)
        self.assertEqual(chart.count('style="display:"'), 6)
        self.assertIn('data-date="2026-09-01"', chart)
        self.assertIn('data-date="2026-09-16"', chart)
        self.assertIn('data-score="10"', chart)
        self.assertIn('class="daily-series-segment"', chart)

    def test_page_includes_daily_player_and_timeframe_controls(self) -> None:
        class State:
            records = [ScoreRecord(id="1", date="2026-09-01", player="Laura", score=420, max_score=500, source="x", status="parsed")]
            warnings = []
            source_name = ""
            imported_at = "2026-09-01T00:00:00+00:00"

        page = _render_page(State())

        self.assertIn("daily-timeframe", page)
        self.assertIn("Last week", page)
        self.assertIn("Last month", page)
        self.assertIn("Scores by player for each day. Faces mark each player's highest score in the selected timeframe.", page)
        self.assertIn("Each player's average score across all recorded games.", page)
        self.assertIn("Number(point.dataset.score) >= Number(peak.dataset.score)", page)
        self.assertIn("const portraitRows = new Map();", page)

    def test_state_from_uploads_uses_latest_txt_file(self) -> None:
        with TemporaryDirectory() as directory:
            uploads_path = Path(directory)
            older = uploads_path / "older.txt"
            newer = uploads_path / "newer.txt"
            older.write_text("19.09.2026, 09:01 - Anna: umsteigen.app · Berlin 19 Sept 390 / 500\n", encoding="utf-8")
            newer.write_text("20.09.2026, 09:01 - Ben: umsteigen.app · Berlin 20 Sept 420 / 500\n", encoding="utf-8")
            os.utime(older, (1000, 1000))
            os.utime(newer, (2000, 2000))

            state = _state_from_uploads(uploads_path)

            self.assertIsNotNone(state)
            assert state is not None
            self.assertEqual(state.source_name, "newer.txt")
            self.assertEqual(state.records[0].player, "Ben")

    def test_win_counts_show_previous_and_latest_totals(self) -> None:
        rows = _render_win_counts(
            [WinCount(player="Anna", color="#000000", wins=3)],
            {"Anna": 2, "Ben": 1},
        )

        self.assertIn("Latest wins", rows)
        self.assertIn("Previous wins", rows)
        self.assertNotIn("Change", rows)
        self.assertIn(">3</td><td>2</td>", rows)
        self.assertIn(">0</td><td>1</td>", rows)
