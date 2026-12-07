import base64
import http.client
import unittest
import re
import os
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from umsteiger_dashboard.app import (
    DashboardHandler,
    _embed_assets,
    _render_daily_chart,
    _render_page,
    _previous_month,
    _state_from_uploads,
    _render_win_counts,
)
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

    def test_daily_chart_places_face_on_latest_win_including_ties(self) -> None:
        dates = ["2026-04-03", "2026-04-04", "2026-04-05"]
        chart = _render_daily_chart(
            [
                DailyScoreSeries(
                    player="Laura Santa Cruz",
                    color="#007A5B",
                    points=[
                        DailyPoint(date=dates[0], score=500),
                        DailyPoint(date=dates[1], score=420),
                        DailyPoint(date=dates[2], score=400),
                    ],
                ),
                DailyScoreSeries(
                    player="Ben",
                    color="#000000",
                    points=[
                        DailyPoint(date=dates[0], score=500),
                        DailyPoint(date=dates[1], score=450),
                        DailyPoint(date=dates[2], score=390),
                    ],
                ),
            ]
        )

        first_tied_score = chart.index('data-player="Laura Santa Cruz" data-date="2026-04-03"')
        loss_score = chart.index('data-player="Laura Santa Cruz" data-date="2026-04-04"')
        latest_win_score = chart.index('data-player="Laura Santa Cruz" data-date="2026-04-05"')
        portrait_index = chart.index('class="daily-portrait"')

        self.assertIn('data-is-win="true"', chart[first_tied_score:loss_score])
        self.assertIn('data-is-win="false"', chart[loss_score:latest_win_score])
        self.assertIn('data-is-win="true"', chart[latest_win_score:portrait_index])
        self.assertGreater(portrait_index, latest_win_score)

    def test_daily_chart_includes_jorge_dussans_portrait(self) -> None:
        chart = _render_daily_chart(
            [
                DailyScoreSeries(
                    player="Jorge Dussán",
                    color="#009BD5",
                    points=[DailyPoint(date="2026-04-05", score=500)],
                )
            ]
        )

        self.assertIn('href="/assets/Jorge_Duss%C3%A1n.webp"', chart)
        self.assertIn('aria-label="Portrait of Jorge Dussán"', chart)

    def test_daily_chart_includes_lou_jeuris_portrait(self) -> None:
        chart = _render_daily_chart(
            [
                DailyScoreSeries(
                    player="Lou Jeuris",
                    color="#D65F8D",
                    points=[DailyPoint(date="2026-04-05", score=500)],
                )
            ]
        )

        self.assertIn('href="/assets/Lou_Jeuris.webp"', chart)
        self.assertIn('aria-label="Portrait of Lou Jeuris"', chart)

    def test_embedded_html_stores_reused_portrait_only_once(self) -> None:
        class State:
            records = [
                ScoreRecord(
                    id="1",
                    date="2026-09-01",
                    player="Jorge Dussán",
                    score=420,
                    max_score=500,
                    source="x",
                    status="parsed",
                )
            ]
            warnings = []
            source_name = "sample.txt"
            imported_at = "2026-09-01T00:00:00+00:00"

        page = _embed_assets(_render_page(State(), previous_wins={"Jorge Dussán": 0}))
        portrait_data = base64.b64encode(
            (Path(__file__).resolve().parent.parent / "assets" / "Jorge_Dussán.webp").read_bytes()
        ).decode("ascii")

        self.assertEqual(page.count(portrait_data), 1)
        self.assertGreater(page.count('data-embedded-asset-href="/assets/Jorge_Duss%C3%A1n.webp"'), 1)
        self.assertIn("URL.createObjectURL", page)
        self.assertNotIn('<image href="/assets/Jorge_Duss%C3%A1n.webp"', page)
        self.assertNotIn('<img class="win-portrait" src="/assets/Jorge_Duss%C3%A1n.webp"', page)
        self.assertIn("data-embedded-asset-src='/assets/group-picture.webp'", page)
        self.assertNotIn("<img src='/assets/group-picture.webp'", page)

    def test_asset_route_serves_jorge_dussans_url_encoded_portrait(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), DashboardHandler)
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        connection = http.client.HTTPConnection(*server.server_address)

        try:
            connection.request("GET", "/assets/Jorge_Duss%C3%A1n.png")
            response = connection.getresponse()

            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Content-Type"), "image/png")
            self.assertEqual(
                response.read(),
                (Path(__file__).resolve().parent.parent / "assets" / "Jorge_Dussán.png").read_bytes(),
            )
        finally:
            connection.close()
            server.shutdown()
            server.server_close()
            server_thread.join()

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
        self.assertIn("<option value='month:2026-09' selected>September 2026</option>", page)
        self.assertIn("Scores by player for each day. Faces mark each player's latest win in the selected timeframe.", page)
        self.assertIn("Each player's average score for September 2026.", page)
        self.assertIn("<h2>Monthly wins per player</h2>", page)
        self.assertIn("September 2026 wins", page)
        self.assertIn("August 2026 wins", page)
        self.assertIn("<button id='select-all-players' type='button'>Select all</button>", page)
        self.assertIn("<button id='deselect-all-players' type='button'>Deselect all</button>", page)
        self.assertIn("input.checked = selected;", page)
        self.assertIn("setPlayerSelection(false)", page)
        self.assertLess(page.index("<h2>Daily scores</h2>"), page.index("<h2>Monthly wins per player</h2>"))
        self.assertLess(page.index("<h2>Monthly wins per player</h2>"), page.index("<h2>Average score over time</h2>"))
        self.assertIn("point.dataset.date >= latest.dataset.date", page)
        self.assertIn("const portraitRows = new Map();", page)
        self.assertIn("point.dataset.isWin === 'true'", page)

    def test_monthly_win_table_uses_latest_data_month_and_previous_calendar_month(self) -> None:
        class State:
            records = [
                ScoreRecord(id="1", date="2026-09-30", player="Anna", score=400, max_score=500, source="x", status="parsed"),
                ScoreRecord(id="2", date="2026-09-30", player="Ben", score=450, max_score=500, source="y", status="parsed"),
                ScoreRecord(id="3", date="2026-10-01", player="Anna", score=500, max_score=500, source="x", status="parsed"),
            ]
            warnings = []
            source_name = "scores.txt"
            imported_at = "2026-10-01T00:00:00+00:00"

        page = _render_page(State())

        self.assertIn("<option value='month:2026-10' selected>October 2026</option>", page)
        self.assertIn("<option value='month:2026-09'>September 2026</option>", page)
        self.assertIn("const latestDataMonth = timeframe.querySelector('option[value^=\"month:\"]')?.value.slice(6);", page)
        self.assertIn("dates.filter((date) => date.startsWith(selectedMonth))", page)
        self.assertIn("row.dataset.month === selectedMonth", page)
        self.assertIn('data-month="2026-10" style="display:"', page)
        self.assertIn("<td>Anna</td><td>1</td><td>0</td>", page)
        self.assertIn("<td>Ben</td><td>0</td><td>1</td>", page)

    def test_previous_month_crosses_year_boundary(self) -> None:
        self.assertEqual(_previous_month("2026-01"), "2025-12")

    def test_monthly_win_table_omits_the_incomplete_current_month(self) -> None:
        from datetime import date, timedelta

        current_date = date.today()
        previous_date = current_date.replace(day=1) - timedelta(days=1)

        class State:
            records = [
                ScoreRecord(
                    id="1",
                    date=current_date.strftime("%Y-%m-%d"),
                    player="Anna",
                    score=400,
                    max_score=500,
                    source="x",
                    status="parsed",
                ),
                ScoreRecord(
                    id="2",
                    date=previous_date.strftime("%Y-%m-%d"),
                    player="Anna",
                    score=450,
                    max_score=500,
                    source="x",
                    status="parsed",
                ),
            ]
            warnings = []
            source_name = "scores.txt"
            imported_at = "2026-12-01T00:00:00+00:00"

        page = _render_page(State())

        daily_section = page.split("<h2>Daily scores</h2>", 1)[1].split("</section>", 1)[0]
        self.assertIn(f'data-date="{previous_date.strftime("%Y-%m-%d")}"', daily_section)
        self.assertNotIn(f'data-date="{current_date.strftime("%Y-%m-%d")}"', daily_section)
        self.assertNotIn(f"value='month:{current_date.strftime('%Y-%m')}'", daily_section)
        self.assertNotIn(
            f'data-month="{current_date.strftime("%Y-%m")}"',
            page,
        )
        self.assertIn(
            f'data-month="{previous_date.strftime("%Y-%m")}"',
            page,
        )
        self.assertIn(
            "monthlyRows[0]?.dataset.month || selectedMonth",
            page,
        )

    def test_daily_scores_are_unavailable_until_a_month_is_complete(self) -> None:
        from datetime import date

        current_date = date.today()

        class State:
            records = [
                ScoreRecord(
                    id="1",
                    date=current_date.strftime("%Y-%m-%d"),
                    player="Anna",
                    score=400,
                    max_score=500,
                    source="x",
                    status="parsed",
                )
            ]
            warnings = []
            source_name = "scores.txt"
            imported_at = "2026-12-01T00:00:00+00:00"

        page = _render_page(State())
        daily_section = page.split("<h2>Daily scores</h2>", 1)[1].split("</section>", 1)[0]

        self.assertIn("No completed months of data yet.", daily_section)
        self.assertNotIn("daily-timeframe", daily_section)
        self.assertIn("if (!timeframe) return;", page)

    def test_average_score_chart_uses_the_latest_completed_month(self) -> None:
        from datetime import date, timedelta

        current_date = date.today()
        previous_date = current_date.replace(day=1) - timedelta(days=1)

        class State:
            records = [
                ScoreRecord(
                    id="1",
                    date=current_date.strftime("%Y-%m-%d"),
                    player="Anna",
                    score=400,
                    max_score=500,
                    source="x",
                    status="parsed",
                ),
                ScoreRecord(
                    id="2",
                    date=previous_date.strftime("%Y-%m-%d"),
                    player="Anna",
                    score=450,
                    max_score=500,
                    source="x",
                    status="parsed",
                ),
            ]
            warnings = []
            source_name = "scores.txt"
            imported_at = "2026-12-01T00:00:00+00:00"

        page = _render_page(State())
        average_section = page.split("<h2>Average score over time</h2>", 1)[1].split("</section>", 1)[0]

        self.assertIn(
            f"Each player's average score for {previous_date.strftime('%B')} {previous_date.year}.",
            average_section,
        )
        self.assertIn(">450</text>", average_section)
        self.assertNotIn(">400</text>", average_section)

    def test_live_and_downloaded_dashboards_include_previous_win_totals(self) -> None:
        class State:
            records = [
                ScoreRecord(
                    id="1",
                    date="2026-09-01",
                    player="Anna",
                    score=420,
                    max_score=500,
                    source="x",
                    status="parsed",
                )
            ]
            warnings = []
            source_name = "sample.txt"
            imported_at = "2026-09-01T00:00:00+00:00"

        server = ThreadingHTTPServer(("127.0.0.1", 0), DashboardHandler)
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        connection = http.client.HTTPConnection(*server.server_address)

        try:
            with patch("umsteiger_dashboard.app._state_from_uploads", return_value=State()), patch(
                "umsteiger_dashboard.app._load_win_snapshot",
                return_value={"Anna": 2, "Ben": 1},
            ):
                pages = []
                for path in ("/", "/export.html"):
                    connection.request("GET", path)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    pages.append(response.read().decode("utf-8"))

            for page in pages:
                self.assertIn("<th>Previous wins</th>", page)
                self.assertIn(">1</td><td>2</td>", page)
                self.assertIn("<span>Ben</span></div></td><td>0</td><td>1</td>", page)
        finally:
            connection.close()
            server.shutdown()
            server.server_close()
            server_thread.join()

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
