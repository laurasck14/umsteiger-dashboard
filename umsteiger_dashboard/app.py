from __future__ import annotations

import argparse
import base64
import cgi
import html
import json
import mimetypes
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from .charting import (
    build_average_score_series,
    build_daily_score_series,
    build_win_counts,
    build_win_counts_for_month,
)
from .models import AverageScoreSeries, DailyScoreSeries, ParseWarning, ScoreRecord, WinCount
from .parser import parse_whatsapp_export
from .storage import (
    StoredState,
    export_records_to_csv,
    export_records_to_json,
    import_records_from_csv,
    import_records_from_json,
    load_state,
    save_state_with_warnings,
)

UPLOADS_PATH = Path(__file__).resolve().parent.parent / "uploads"
WIN_SNAPSHOT_PATH = Path(__file__).resolve().parent.parent / ".umsteiger_previous_wins.json"
MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _escape(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _dates_for_series(series: list[DailyScoreSeries]) -> list[str]:
    if not series:
        return []
    return [point.date for point in series[0].points]


def _available_months(records: list[ScoreRecord]) -> list[str]:
    return sorted({record.date[:7] for record in records}, reverse=True)


def _previous_month(month: str) -> str:
    parsed_month = datetime.strptime(month, "%Y-%m")
    if parsed_month.month == 1:
        return parsed_month.replace(year=parsed_month.year - 1, month=12).strftime("%Y-%m")
    return parsed_month.replace(month=parsed_month.month - 1).strftime("%Y-%m")


def _month_label(month: str) -> str:
    parsed_month = datetime.strptime(month, "%Y-%m")
    return f"{MONTH_NAMES[parsed_month.month - 1]} {parsed_month.year}"


def _portrait_url(player: str) -> str | None:
    assets_path = Path(__file__).resolve().parent.parent / "assets"
    normalized_player = "".join(character for character in player.casefold() if character.isalnum())
    asset_paths = sorted(assets_path.iterdir(), key=lambda path: (path.suffix.casefold() != ".png", path.name.casefold()))
    for asset_path in asset_paths:
        normalized_stem = "".join(character for character in asset_path.stem.casefold() if character.isalnum())
        if asset_path.is_file() and normalized_stem == normalized_player:
            return f"/assets/{quote(asset_path.name)}"
    return None


def _portrait_image(
    url: str,
    x: float,
    y: float,
    size: float,
    alt: str,
    align: str = "xMidYMid",
    class_name: str | None = None,
    data_player: str | None = None,
) -> str:
    extra_attributes = ""
    if class_name:
        extra_attributes += f' class="{_escape(class_name)}"'
    if data_player:
        extra_attributes += f' data-player="{_escape(data_player)}"'
    return (
        f'<image href="{_escape(url)}" x="{x:.1f}" y="{y:.1f}" '
        f'width="{size:.1f}" height="{size:.1f}" preserveAspectRatio="{align} meet" '
        f'role="img" aria-label="{_escape(alt)}"{extra_attributes} />'
    )


def _portrait_size(player: str) -> float:
    if player in {"Laura Santa Cruz", "Andrea Petrus"}:
        return 50
    return 42


def _latest_win_index(entry: DailyScoreSeries, daily_high_scores: dict[str, int]) -> int | None:
    winning_indices = [
        index
        for index, point in enumerate(entry.points)
        if point.score is not None and daily_high_scores.get(point.date) == point.score
    ]
    if not winning_indices:
        return None
    return max(winning_indices, key=lambda index: entry.points[index].date)


def _embed_assets(page: str) -> str:
    assets_path = Path(__file__).resolve().parent.parent / "assets"
    embedded_assets: dict[str, dict[str, str]] = {}
    for asset_path in assets_path.iterdir():
        if not asset_path.is_file():
            continue
        asset_reference = f"/assets/{quote(asset_path.name)}"
        if asset_reference not in page:
            continue
        mime_type = mimetypes.guess_type(asset_path.name)[0] or "application/octet-stream"
        encoded = base64.b64encode(asset_path.read_bytes()).decode("ascii")
        embedded_assets[asset_reference] = {"mime": mime_type, "data": encoded}
        page = page.replace(f'href="{asset_reference}"', f'data-embedded-asset-href="{asset_reference}"')
        page = page.replace(f"href='{asset_reference}'", f"data-embedded-asset-href='{asset_reference}'")
        page = page.replace(f'src="{asset_reference}"', f'data-embedded-asset-src="{asset_reference}"')
        page = page.replace(f"src='{asset_reference}'", f"data-embedded-asset-src='{asset_reference}'")

    if not embedded_assets:
        return page

    assets_json = json.dumps(embedded_assets, separators=(",", ":")).replace("</", "<\\/")
    bootstrap = f"""
    <script>
      (() => {{
        const embeddedAssets = {assets_json};
        const objectUrls = new Map();
        Object.entries(embeddedAssets).forEach(([path, asset]) => {{
          const binary = atob(asset.data);
          const bytes = new Uint8Array(binary.length);
          for (let index = 0; index < binary.length; index += 1) {{
            bytes[index] = binary.charCodeAt(index);
          }}
          objectUrls.set(path, URL.createObjectURL(new Blob([bytes], {{ type: asset.mime }})));
        }});
        document.querySelectorAll('[data-embedded-asset-src], [data-embedded-asset-href]').forEach((element) => {{
          const sourceAttribute = element.hasAttribute('data-embedded-asset-src')
            ? 'data-embedded-asset-src'
            : 'data-embedded-asset-href';
          const sourcePath = element.getAttribute(sourceAttribute);
          const objectUrl = objectUrls.get(sourcePath);
          if (!objectUrl) throw new Error(`Missing embedded image asset: ${{sourcePath}}`);
          element.setAttribute(sourceAttribute === 'data-embedded-asset-src' ? 'src' : 'href', objectUrl);
          element.removeAttribute(sourceAttribute);
        }});
      }})();
    </script>
    """
    return page.replace("</body>", f"{bootstrap}</body>")


def _render_daily_chart(series: list[DailyScoreSeries]) -> str:
    width = 980
    height = 480
    padding_x = 52
    padding_top = 110
    padding_bottom = 60
    portrait_row_gap = 2
    dates = _dates_for_series(series)
    daily_high_scores: dict[str, int] = {}
    for entry in series:
        for point in entry.points:
            if point.score is not None:
                daily_high_scores[point.date] = max(daily_high_scores.get(point.date, point.score), point.score)
    score_values = [point.score for entry in series for point in entry.points if point.score is not None]
    max_score = max([500, *score_values]) if score_values else 500
    inner_width = width - (padding_x * 2)
    inner_height = height - padding_top - padding_bottom

    def x_for_index(index: int) -> float:
        if len(dates) <= 1:
            return padding_x + inner_width / 2
        return padding_x + (index / (len(dates) - 1)) * inner_width

    def y_for_score(score: int) -> float:
        return padding_top + inner_height - ((score / max_score) * inner_height)

    data_points = [
        (x_for_index(index), y_for_score(point.score))
        for entry in series
        for index, point in enumerate(entry.points)
        if point.score is not None
    ]
    peak_portraits: list[tuple[str, float, float, float, str]] = []
    for entry in series:
        win_index = _latest_win_index(entry, daily_high_scores)
        if win_index is None:
            continue
        portrait_url = _portrait_url(entry.player)
        if portrait_url:
            win_point = entry.points[win_index]
            peak_portraits.append(
                (entry.player, x_for_index(win_index), y_for_score(win_point.score), _portrait_size(entry.player), portrait_url)
            )

    portrait_positions: dict[str, tuple[float, float]] = {}
    placed_boxes: list[tuple[float, float, float, float]] = []
    horizontal_offsets = [0, -20, 20, -40, 40]
    for player, point_x, point_y, size, _ in peak_portraits:
        for offset in horizontal_offsets:
            for row in range(3):
                top = point_y - size - 16 - row * (size + portrait_row_gap)
                left = max(padding_x, min(width - padding_x - size, point_x - size / 2 + offset))
                candidate = (
                    left + size * 0.3,
                    top + size * 0.3,
                    left + size - size * 0.3,
                    top + size - size * 0.3,
                )
                overlaps = any(
                    candidate[0] < box[2]
                    and candidate[2] > box[0]
                    and candidate[1] < box[3]
                    and candidate[3] > box[1]
                    for box in placed_boxes
                )
                blocks_data_point = any(
                    candidate[0] - 6 < point_x < candidate[2] + 6
                    and candidate[1] - 6 < point_y < candidate[3] + 6
                    for point_x, point_y in data_points
                )
                if not overlaps and not blocks_data_point:
                    portrait_positions[player] = (left, top)
                    placed_boxes.append(candidate)
                    break
            if player in portrait_positions:
                break

    pieces = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Daily score chart" class="chart">']
    pieces.append(f'<rect x="0" y="0" width="{width}" height="{height}" rx="24" fill="#ffffff" stroke="#e5e7eb" />')
    for tick in range(0, 501, 100):
        tick_y = y_for_score(tick)
        pieces.append(f'<line x1="{padding_x}" y1="{tick_y:.1f}" x2="{padding_x + inner_width}" y2="{tick_y:.1f}" stroke="#e2e8f0" stroke-width="1" />')
        pieces.append(f'<text x="44" y="{tick_y + 4:.1f}" fill="#475569" font-size="12" text-anchor="end">{tick}</text>')
    pieces.append(f'<line x1="{padding_x}" y1="{padding_top}" x2="{padding_x}" y2="{padding_top + inner_height}" stroke="#cbd5e1" stroke-width="2" />')

    for index, date_value in enumerate(dates):
        x = x_for_index(index)
        display_date = f"{date_value[8:10]}-{date_value[5:7]}"
        pieces.append(
            f'<text class="daily-date-label" data-date="{_escape(date_value)}" data-index="{index}" '
            f'style="display:{"" if index % 3 == 0 else "none"}" '
            f'x="{x:.1f}" y="{height - 18}" fill="#475569" font-size="12" text-anchor="middle">{_escape(display_date)}</text>'
        )

    for entry in series:
        win_index = _latest_win_index(entry, daily_high_scores)
        previous_index: int | None = None
        for index, point in enumerate(entry.points):
            if point.score is None:
                previous_index = None
                continue

            x = x_for_index(index)
            y = y_for_score(point.score)
            display_date = f"{point.date[8:10]}-{point.date[5:7]}"
            tooltip = f"{entry.player} - {display_date}: {point.score} points"
            is_win = point.score == daily_high_scores[point.date]
            pieces.append(
                f'<circle class="daily-datapoint" data-player="{_escape(entry.player)}" data-date="{_escape(point.date)}" '
                f'data-score="{point.score}" data-is-win="{str(is_win).lower()}" tabindex="0" '
                f'cx="{x:.1f}" cy="{y:.1f}" r="5" '
                f'fill="{entry.color}" data-tooltip="{_escape(tooltip)}">'
                "</circle>"
            )

            if previous_index == index - 1:
                previous_point = entry.points[previous_index]
                previous_x = x_for_index(previous_index)
                previous_y = y_for_score(previous_point.score)
                pieces.append(
                    f'<line class="daily-series-segment" data-player="{_escape(entry.player)}" '
                    f'data-start-date="{_escape(previous_point.date)}" data-end-date="{_escape(point.date)}" '
                    f'x1="{previous_x:.1f}" y1="{previous_y:.1f}" x2="{x:.1f}" y2="{y:.1f}" '
                    f'stroke="{entry.color}" stroke-width="3" stroke-linecap="round" />'
                )

            if index == win_index:
                portrait_url = _portrait_url(entry.player)
                portrait_position = portrait_positions.get(entry.player)
                if portrait_url and portrait_position:
                    pieces.append(
                        _portrait_image(
                            portrait_url,
                            portrait_position[0],
                            portrait_position[1],
                            _portrait_size(entry.player),
                            f"Portrait of {entry.player}",
                            class_name="daily-portrait",
                            data_player=entry.player,
                        )
                    )

            previous_index = index

    pieces.append("</svg>")
    return "".join(pieces)


def _render_average_chart(series: list[AverageScoreSeries]) -> str:
    width = 980
    bar_height = 30
    gap = 16
    left_padding = 250
    right_padding = 120
    top_padding = 28
    bottom_padding = 24
    height = max(180, top_padding + bottom_padding + len(series) * (bar_height + gap))
    max_value = max([1.0, *[item.average_score for item in series]])
    usable_width = width - left_padding - right_padding

    pieces = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Average score chart" class="chart">']
    pieces.append(f'<rect x="0" y="0" width="{width}" height="{height}" rx="24" fill="#ffffff" stroke="#e5e7eb" />')

    for index, entry in enumerate(series):
        y = top_padding + index * (bar_height + gap)
        bar_width = (entry.average_score / max_value) * usable_width
        portrait_url = _portrait_url(entry.player)
        if portrait_url:
            size = _portrait_size(entry.player)
            pieces.append(_portrait_image(portrait_url, 24, y - 6, size, f"Portrait of {entry.player}", "xMinYMid"))
        pieces.append(f'<text x="84" y="{y + 20}" fill="#111827" font-size="14">{_escape(entry.player)}</text>')
        pieces.append(f'<rect x="{left_padding}" y="{y}" width="{bar_width:.1f}" height="{bar_height}" rx="12" fill="{entry.color}" />')
        pieces.append(f'<text x="{left_padding + bar_width + 10:.1f}" y="{y + 20}" fill="#111827" font-size="14">{int(round(entry.average_score))}</text>')

    pieces.append("</svg>")
    return "".join(pieces)


def _render_win_counts(win_counts: list[WinCount], previous_wins: dict[str, int] | None = None) -> str:
    comparison_enabled = previous_wins is not None
    header = "<th>Player</th><th>Latest wins</th>"
    if comparison_enabled:
        header += "<th>Previous wins</th>"
    table = [f"<table><thead><tr>{header}</tr></thead><tbody>"]
    for entry in win_counts:
        portrait_url = _portrait_url(entry.player)
        portrait = ""
        if portrait_url:
            portrait = (
                f'<img class="win-portrait" src="{_escape(portrait_url)}" '
                f'alt="Portrait of {_escape(entry.player)}" />'
            )
        row = (
            f'<tr><td><div class="win-player">{portrait}'
            f'<span>{_escape(entry.player)}</span></div></td><td>{entry.wins}</td>'
        )
        if comparison_enabled:
            previous = previous_wins.get(entry.player, 0)
            row += f"<td>{previous}</td>"
        table.append(row + "</tr>")
    if comparison_enabled:
        current_players = {entry.player for entry in win_counts}
        for player, previous in sorted(previous_wins.items()):
            if player in current_players:
                continue
            table.append(
                f"<tr><td><div class='win-player'><span>{_escape(player)}</span></div></td>"
                f"<td>0</td><td>{previous}</td></tr>"
            )
    table.append("</tbody></table>")
    return "".join(table)


def _render_monthly_win_counts(records: list[ScoreRecord], months: list[str]) -> str:
    players = sorted({record.player for record in records})
    rows = []
    for month in months:
        current_wins = {entry.player: entry.wins for entry in build_win_counts_for_month(records, month)}
        previous_wins = {
            entry.player: entry.wins
            for entry in build_win_counts_for_month(records, _previous_month(month))
        }
        ranked_players = sorted(players, key=lambda player: (-current_wins.get(player, 0), player))
        for player in ranked_players:
            rows.append(
                f'<tr class="monthly-win-row" data-month="{_escape(month)}" '
                f'style="display:{"" if month == months[0] else "none"}">'
                f"<td>{_escape(player)}</td><td>{current_wins.get(player, 0)}</td>"
                f"<td>{previous_wins.get(player, 0)}</td></tr>"
            )
    latest_month = months[0]
    previous_month = _previous_month(latest_month)
    return (
        "<table id='monthly-win-table'><thead><tr><th>Player</th>"
        f"<th id='monthly-current-heading'>{_escape(_month_label(latest_month))} wins</th>"
        f"<th id='monthly-previous-heading'>{_escape(_month_label(previous_month))} wins</th>"
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def _render_page(
    stored_state,
    status_message: str | None = None,
    previous_wins: dict[str, int] | None = None,
) -> str:
    records = stored_state.records if stored_state else []
    warnings = stored_state.warnings if stored_state else []
    source_name = stored_state.source_name if stored_state else ""
    imported_at = stored_state.imported_at if stored_state else ""
    daily_series = build_daily_score_series(records)
    average_series = build_average_score_series(records)
    win_counts = build_win_counts(records)
    available_months = _available_months(records)

    parts = ["<!doctype html>", "<html lang='en'>", "<head>"]
    parts.append('<meta charset="utf-8" />')
    parts.append('<meta name="viewport" content="width=device-width, initial-scale=1" />')
    parts.append("<title>Umsteiger Dashboard</title>")
    parts.append(
        """
        <style>
          @import url('https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700;800&display=swap');

          :root {
            color-scheme: light;
            --bg: #f6f1e7;
            --bg-strong: #efe7d6;
            --panel: rgba(255, 255, 255, 0.9);
            --panel-strong: #ffffff;
            --border: rgba(34, 28, 17, 0.1);
            --text: #1d1d1b;
            --muted: #5f5c54;
            --accent: #f3c64c;
            --accent-strong: #f0b81a;
            --primary: #0d2b45;
            --primary-soft: #e8eff8;
            --success: #2d7d46;
            --warning: #c96b11;
            --shadow: 0 16px 32px rgba(26, 24, 20, 0.08);
          }
          * { box-sizing: border-box; }
          html, body { margin: 0; min-height: 100%; background: linear-gradient(180deg, var(--bg) 0%, #f8f6f2 100%); color: var(--text); font-family: 'Manrope', 'Avenir Next', 'Segoe UI', sans-serif; }
          body { padding: 32px; }
          .page { max-width: 1200px; margin: 0 auto; display: grid; gap: 24px; }
          .hero, .panel { background: var(--panel); border: 1px solid var(--border); border-radius: 28px; box-shadow: var(--shadow); }
          .hero { padding: 28px; }
          .hero-grid { display: grid; grid-template-columns: 1.25fr 0.95fr; gap: 24px; align-items: center; }
          .eyebrow { display: inline-flex; align-items: center; gap: 8px; padding: 8px 12px; border-radius: 999px; background: var(--primary-soft); color: var(--primary); font-weight: 700; font-size: 0.72rem; letter-spacing: 0.06em; text-transform: uppercase; }
          .header-link { display: inline-flex; align-items: center; margin-left: 12px; color: var(--primary); text-decoration: none; font-weight: 800; font-size: 0.76rem; letter-spacing: 0.04em; text-transform: uppercase; }
          .header-link:hover { text-decoration: underline; }
          .hero h1 { margin: 18px 0 14px; font-size: clamp(2.4rem, 4vw, 4rem); line-height: 0.96; letter-spacing: -0.06em; font-weight: 800; }
          .hero p { margin: 0; max-width: 60ch; color: var(--muted); line-height: 1.7; font-size: 1.04rem; }
          .hero-visual { position: relative; border-radius: 24px; overflow: hidden; border: 1px solid var(--border); background: linear-gradient(135deg, #f3e6c9 0%, #e9e1d0 100%); width: 100%; max-width: 760px; aspect-ratio: 1264 / 843; display: flex; align-items: stretch; justify-content: center; margin-left: auto; }
          .hero-visual img { width: 100%; height: 100%; object-fit: cover; display: block; background: #f7f3ee; }
          .toolbar { display: grid; gap: 16px; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); margin-top: 20px; }
          .links { padding: 18px; border-radius: 18px; background: #ffffff; border: 1px solid var(--border); }
          .download { width: 100%; border-radius: 999px; border: 1px solid var(--border); padding: 12px 16px; font: inherit; display: inline-flex; justify-content: center; align-items: center; background: linear-gradient(135deg, var(--accent) 0%, var(--accent-strong) 100%); color: #1f1b12; font-weight: 800; text-decoration: none; box-shadow: 0 10px 18px rgba(240, 184, 26, 0.18); }
          .links { display: grid; gap: 12px; align-content: start; }
          .status { color: var(--primary); background: rgba(243, 198, 76, 0.12); border: 1px solid rgba(243, 198, 76, 0.35); padding: 12px 16px; border-radius: 14px; }
          .muted { color: var(--muted); }
          .panel { padding: 24px; display: grid; gap: 16px; }
          .chart { width: 100%; height: auto; display: block; }
          .chart-tooltip { position: fixed; z-index: 10; display: none; pointer-events: none; padding: 14px 18px; border-radius: 10px; background: #1d1d1b; color: #ffffff; font-size: 1rem; font-weight: 700; line-height: 1.4; box-shadow: 0 10px 24px rgba(26, 24, 20, 0.22); transform: translate(10px, 10px); }
          .chart-tooltip.is-visible { display: block; }
          .daily-controls { display: grid; gap: 14px; padding: 16px; border: 1px solid var(--border); border-radius: 18px; background: #fffdf9; }
          .daily-controls-row { display: flex; flex-wrap: wrap; gap: 12px 18px; align-items: center; }
          .daily-controls label { color: var(--text); font-weight: 700; }
          .daily-timeframe { width: auto; min-width: 150px; padding: 9px 12px; border-radius: 10px; border: 1px solid var(--border); background: #ffffff; color: var(--text); font: inherit; }
          .daily-player-actions button { padding: 8px 12px; border: 1px solid var(--border); border-radius: 10px; background: #ffffff; color: var(--text); font: inherit; font-weight: 600; cursor: pointer; }
          .daily-legend { display: flex; flex-wrap: wrap; gap: 8px 14px; }
          .daily-player { display: inline-flex; align-items: center; gap: 7px; font-weight: 600; }
          .daily-player input { accent-color: var(--primary); }
          .daily-swatch { width: 11px; height: 11px; border-radius: 50%; display: inline-block; }
          table { width: 100%; border-collapse: collapse; overflow: hidden; border-radius: 18px; }
          th, td { padding: 12px 14px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }
          th { color: var(--primary); text-transform: uppercase; letter-spacing: 0.08em; font-size: 0.78rem; }
          td { color: var(--text); }
          .win-player { display: flex; align-items: center; gap: 12px; min-height: 50px; }
          .win-portrait { width: 42px; height: 42px; object-fit: contain; }
          .tag { display: inline-flex; align-items: center; gap: 8px; padding: 8px 12px; border-radius: 999px; background: rgba(13, 43, 69, 0.05); color: var(--primary); font-weight: 700; }
          .warning-list { overflow-x: auto; }
          .footer { color: var(--muted); font-size: 0.92rem; }
          @media (max-width: 700px) { body { padding: 16px; } .hero, .panel { padding: 18px; } .hero-grid { grid-template-columns: 1fr; } }
        </style>
        """
    )
    parts.append("</head><body><div class='page'>")
    parts.append("<section class='hero'>")
    parts.append("<div class='hero-grid'>")
    parts.append("<div class='hero-copy'>")
    parts.append("<div style='display:flex; align-items:center; flex-wrap:wrap;'>")
    parts.append("<div class='eyebrow'>Umsteiger Berlin</div>")
    parts.append("<a class='header-link' href='https://umsteigen.app/berlin' target='_blank' rel='noreferrer'>Umsteiger app here</a>")
    parts.append("</div>")
    parts.append("<h1>Hi friends!</h1>")
    parts.append("<p>Here is where the data shows who is actually winning over time. Disclaimer: only scores sent using the Umsteiger app are included. No screnshot, or bare number bullshit.</p>")
    parts.append("</div>")
    parts.append("<div class='hero-visual'>")
    parts.append("<img src='/assets/group-picture.png' alt='Group chat photo' />")
    parts.append("</div>")
    parts.append("</div>")
    parts.append("</section>")

    if status_message:
        parts.append(f"<div class='status' style='margin-top: 20px;'>{_escape(status_message)}</div>")

    if records:
        parts.append("<section class='panel' style='margin-top: 20px;'>")
        parts.append("<h2>Daily scores</h2>")
        parts.append("<p class='muted'>Scores by player for each day. Faces mark each player's latest win in the selected timeframe.</p>")
        parts.append("<div class='daily-controls' aria-label='Daily score filters'>")
        timeframe_options = [
            "<option value='all'>All time</option>",
            "<option value='7'>Last week</option>",
        ]
        timeframe_options.extend(
            f"<option value='month:{_escape(month)}'{ ' selected' if index == 0 else ''}>"
            f"{_escape(_month_label(month))}</option>"
            for index, month in enumerate(available_months)
        )
        parts.append(
            "<div class='daily-controls-row'><label for='daily-timeframe'>Timeframe</label>"
            f"<select id='daily-timeframe' class='daily-timeframe'>{''.join(timeframe_options)}</select></div>"
        )
        parts.append(
            "<div class='daily-controls-row daily-player-actions' aria-label='Player selection'>"
            "<button id='select-all-players' type='button'>Select all</button>"
            "<button id='deselect-all-players' type='button'>Deselect all</button></div>"
        )
        parts.append("<div class='daily-legend' aria-label='Players'>")
        for entry in daily_series:
            parts.append(
                f"<label class='daily-player'><input type='checkbox' value='{_escape(entry.player)}' checked />"
                f"<span class='daily-swatch' style='background:{_escape(entry.color)}'></span>{_escape(entry.player)}</label>"
            )
        parts.append("</div></div>")
        parts.append(_render_daily_chart(daily_series))
        parts.append("</section>")

        parts.append("<section class='panel' style='margin-top: 20px;'>")
        parts.append("<h2>Monthly wins per player</h2>")
        parts.append("<p class='muted'>Wins for the displayed month compared with the previous calendar month.</p>")
        parts.append(_render_monthly_win_counts(records, available_months))
        parts.append("</section>")

        parts.append("<section class='panel' style='margin-top: 20px;'>")
        parts.append("<h2>Average score over time</h2>")
        parts.append("<p class='muted'>Each player's average score across all recorded games.</p>")
        parts.append(_render_average_chart(average_series))
        parts.append("</section>")

        parts.append("<section class='panel' style='margin-top: 20px;'>")
        parts.append("<h2>Wins per player</h2>")
        parts.append("<p class='muted'>Each player with the highest score on a day receives one win. Ties count as a win for every tied player.</p>")
        parts.append(_render_win_counts(win_counts, previous_wins))
        parts.append("</section>")
    else:
        parts.append("<section class='panel' style='margin-top: 20px;'><h2>Daily scores</h2><p class='muted'>Upload a WhatsApp export or a previously exported CSV/JSON backup to populate the dashboard.</p></section>")

    parts.append("<div class='toolbar' style='margin-top: 20px;'>")
    parts.append("<div class='links'>")
    parts.append("<a class='download' href='/export.csv'>Download CSV</a>")
    parts.append("<a class='download' href='/export.json'>Download JSON</a>")
    parts.append("<a class='download' href='/export.html'>Download offline HTML</a>")
    parts.append("</div></div>")

    if imported_at:
        parts.append(f"<section class='panel'><p class='footer'>Last import: {_escape(imported_at)}")
        if source_name:
            parts.append(f" from {_escape(source_name)}")
        parts.append(".</p></section>")

        parts.append("<div id='chart-tooltip' class='chart-tooltip' role='status' aria-live='polite'></div>")
        parts.append(
                """
                <script>
                    (() => {
                        const tooltip = document.getElementById('chart-tooltip');
                        let pinned = false;

                        const showTooltip = (point, event) => {
                            const bounds = point.getBoundingClientRect();
                            const clientX = Number.isFinite(event.clientX) ? event.clientX : bounds.left + bounds.width / 2;
                            const clientY = Number.isFinite(event.clientY) ? event.clientY : bounds.top;
                            tooltip.textContent = point.dataset.tooltip;
                            tooltip.style.left = `${clientX}px`;
                            tooltip.style.top = `${clientY}px`;
                            tooltip.classList.add('is-visible');
                        };

                        document.querySelectorAll('.daily-datapoint').forEach((point) => {
                            point.addEventListener('mouseenter', (event) => showTooltip(point, event));
                            point.addEventListener('mousemove', (event) => {
                                if (!pinned) showTooltip(point, event);
                            });
                            point.addEventListener('mouseleave', () => {
                                if (!pinned) tooltip.classList.remove('is-visible');
                            });
                            point.addEventListener('click', (event) => {
                                event.stopPropagation();
                                pinned = !pinned;
                                if (pinned) showTooltip(point, event);
                                else tooltip.classList.remove('is-visible');
                            });
                            point.addEventListener('keydown', (event) => {
                                if (event.key === 'Enter' || event.key === ' ') {
                                    event.preventDefault();
                                    pinned = !pinned;
                                    if (pinned) showTooltip(point, event);
                                    else tooltip.classList.remove('is-visible');
                                }
                            });
                        });

                        const timeframe = document.getElementById('daily-timeframe');
                        const playerCheckboxes = [...document.querySelectorAll('.daily-player input')];
                        const dateLabels = [...document.querySelectorAll('.daily-date-label')];
                        const segments = [...document.querySelectorAll('.daily-series-segment')];
                        const points = [...document.querySelectorAll('.daily-datapoint')];
                        const portraits = [...document.querySelectorAll('.daily-portrait')];
                        const monthlyRows = [...document.querySelectorAll('.monthly-win-row')];
                        const monthlyCurrentHeading = document.getElementById('monthly-current-heading');
                        const monthlyPreviousHeading = document.getElementById('monthly-previous-heading');
                        const latestDataMonth = timeframe.querySelector('option[value^="month:"]')?.value.slice(6);
                        const dates = points.map((point) => point.dataset.date).filter((date, index, all) => all.indexOf(date) === index).sort();
                        const setPlayerSelection = (selected) => {
                            playerCheckboxes.forEach((input) => {
                                input.checked = selected;
                            });
                            updateDailyChart();
                        };
                        const chartPadding = 52;
                        const chartWidth = 980;
                        const chartInnerWidth = chartWidth - (chartPadding * 2);

                        const updateDailyChart = () => {
                            const selectedPlayers = new Set(playerCheckboxes.filter((input) => input.checked).map((input) => input.value));
                            const selectedMonth = timeframe.value.startsWith('month:')
                                ? timeframe.value.slice(6)
                                : latestDataMonth;
                            const selectedDays = timeframe.value === 'all' ? new Set(dates)
                                : timeframe.value.startsWith('month:')
                                    ? new Set(dates.filter((date) => date.startsWith(selectedMonth)))
                                    : (() => {
                                const latest = new Date(`${dates[dates.length - 1]}T00:00:00`);
                                const cutoff = new Date(latest);
                                cutoff.setDate(cutoff.getDate() - Number(timeframe.value) + 1);
                                return new Set(dates.filter((date) => new Date(`${date}T00:00:00`) >= cutoff));
                            })();
                            const [year, monthNumber] = selectedMonth.split('-').map(Number);
                            const previousDate = new Date(year, monthNumber - 2, 1);
                            const previousMonth = `${previousDate.getFullYear()}-${String(previousDate.getMonth() + 1).padStart(2, '0')}`;
                            const monthName = new Intl.DateTimeFormat('en', { month: 'long', year: 'numeric' });
                            monthlyCurrentHeading.textContent = `${monthName.format(new Date(year, monthNumber - 1, 1))} wins`;
                            monthlyPreviousHeading.textContent = `${monthName.format(previousDate)} wins`;
                            monthlyRows.forEach((row) => {
                                row.style.display = row.dataset.month === selectedMonth ? '' : 'none';
                            });
                            const visibleDates = dates.filter((date) => selectedDays.has(date));
                            const datePositions = new Map(visibleDates.map((date, index) => [date, visibleDates.length <= 1 ? chartPadding + chartInnerWidth / 2 : chartPadding + (index / (visibleDates.length - 1)) * chartInnerWidth]));

                            points.forEach((point) => {
                                const x = datePositions.get(point.dataset.date);
                                point.style.display = selectedPlayers.has(point.dataset.player) && x !== undefined ? '' : 'none';
                                if (x !== undefined) point.setAttribute('cx', x.toFixed(1));
                            });
                            segments.forEach((segment) => {
                                const startX = datePositions.get(segment.dataset.startDate);
                                const endX = datePositions.get(segment.dataset.endDate);
                                segment.style.display = selectedPlayers.has(segment.dataset.player) && startX !== undefined && endX !== undefined ? '' : 'none';
                                if (startX !== undefined) segment.setAttribute('x1', startX.toFixed(1));
                                if (endX !== undefined) segment.setAttribute('x2', endX.toFixed(1));
                            });
                            dateLabels.forEach((label) => {
                                const visibleIndex = visibleDates.indexOf(label.dataset.date);
                                const x = datePositions.get(label.dataset.date);
                                const showEveryDate = visibleDates.length <= 7;
                                label.style.display = visibleIndex >= 0 && (showEveryDate || visibleIndex % 3 === 0) ? '' : 'none';
                                if (x !== undefined) label.setAttribute('x', x.toFixed(1));
                            });
                            const portraitRows = new Map();
                            portraits.forEach((portrait) => {
                                const playerPoints = points.filter((point) => selectedPlayers.has(point.dataset.player)
                                    && point.dataset.player === portrait.dataset.player
                                    && selectedDays.has(point.dataset.date)
                                    && point.dataset.isWin === 'true');
                                const latestWinPoint = playerPoints.reduce((latest, point) => {
                                    if (!latest || point.dataset.date >= latest.dataset.date) return point;
                                    return latest;
                                }, null);
                                portrait.style.display = latestWinPoint ? '' : 'none';
                                if (latestWinPoint) {
                                    const size = Number(portrait.getAttribute('width'));
                                    const anchorKey = `${latestWinPoint.getAttribute('cx')}:${latestWinPoint.getAttribute('cy')}`;
                                    const row = portraitRows.get(anchorKey) || 0;
                                    portraitRows.set(anchorKey, row + 1);
                                    portrait.setAttribute('x', (Number(latestWinPoint.getAttribute('cx')) - size / 2).toFixed(1));
                                    portrait.setAttribute('y', (Number(latestWinPoint.getAttribute('cy')) - size - 16 - row * (size + 2)).toFixed(1));
                                }
                            });
                        };

                        playerCheckboxes.forEach((input) => input.addEventListener('change', updateDailyChart));
                        document.getElementById('select-all-players').addEventListener('click', () => setPlayerSelection(true));
                        document.getElementById('deselect-all-players').addEventListener('click', () => setPlayerSelection(false));
                        timeframe.addEventListener('change', updateDailyChart);
                        updateDailyChart();

                        document.addEventListener('click', () => {
                            pinned = false;
                            tooltip.classList.remove('is-visible');
                        });
                    })();
                </script>
                """
        )
    parts.append("</div></body></html>")
    return "".join(parts)


def render_offline_html(
    stored_state,
    previous_wins: dict[str, int] | None = None,
) -> str:
    return _embed_assets(_render_page(stored_state, previous_wins=previous_wins))


def _state_from_uploads(uploads_path: Path = UPLOADS_PATH) -> StoredState | None:
    upload_files = sorted(
        (path for path in uploads_path.glob("*.txt") if path.is_file()),
        key=lambda path: (path.stat().st_mtime_ns, path.name.casefold()),
        reverse=True,
    )
    if not upload_files:
        return load_state()

    upload_path = upload_files[0]
    parsed = parse_whatsapp_export(upload_path.read_text(encoding="utf-8", errors="replace"))
    return StoredState(
        records=parsed.records,
        warnings=parsed.warnings,
        imported_at=datetime.fromtimestamp(upload_path.stat().st_mtime, timezone.utc).isoformat(),
        source_name=upload_path.name,
    )


def _load_win_snapshot(snapshot_path: Path = WIN_SNAPSHOT_PATH) -> dict[str, int] | None:
    if not snapshot_path.exists():
        return None
    payload = json.loads(snapshot_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Win snapshot must contain an object: {snapshot_path}")
    return {str(player): int(wins) for player, wins in payload.items()}


def _save_win_snapshot(win_counts: list[WinCount], snapshot_path: Path = WIN_SNAPSHOT_PATH) -> None:
    snapshot_path.write_text(
        json.dumps({entry.player: entry.wins for entry in win_counts}, indent=2),
        encoding="utf-8",
    )


def export_offline_html(path: Path = Path("umsteiger-dashboard.html")) -> Path:
    stored_state = _state_from_uploads()
    win_counts = build_win_counts(stored_state.records if stored_state else [])
    previous_wins = _load_win_snapshot()
    path.write_text(_embed_assets(_render_page(stored_state, previous_wins=previous_wins)), encoding="utf-8")
    _save_win_snapshot(win_counts)
    return path


def _save_parsed_result(records: list[ScoreRecord], warnings: list[ParseWarning], source_name: str) -> None:
    imported_at = datetime.now(timezone.utc).isoformat()
    save_state_with_warnings(records, warnings, imported_at, source_name)


def _handle_upload(handler: BaseHTTPRequestHandler) -> None:
    content_length = int(handler.headers.get("Content-Length", "0"))
    form = cgi.FieldStorage(
        fp=handler.rfile,
        headers=handler.headers,
        environ={
            "REQUEST_METHOD": "POST",
            "CONTENT_TYPE": handler.headers.get("Content-Type", ""),
            "CONTENT_LENGTH": str(content_length),
        },
    )

    file_item = form["upload_file"] if "upload_file" in form else None
    if file_item is None or not getattr(file_item, "filename", None):
        handler.send_response(HTTPStatus.BAD_REQUEST)
        handler.send_header("Content-Type", "text/plain; charset=utf-8")
        handler.end_headers()
        handler.wfile.write(b"Missing upload_file field")
        return

    filename = Path(file_item.filename).name
    raw_bytes = file_item.file.read()
    text = raw_bytes.decode("utf-8", errors="replace")
    suffix = Path(filename).suffix.lower()

    if suffix == ".csv":
        records = import_records_from_csv(text)
        warnings: list[ParseWarning] = []
    elif suffix == ".json":
        records = import_records_from_json(text)
        warnings = []
    else:
        parsed = parse_whatsapp_export(text)
        records = parsed.records
        warnings = parsed.warnings

    _save_parsed_result(records, warnings, filename)

    handler.send_response(HTTPStatus.SEE_OTHER)
    handler.send_header("Location", "/")
    handler.end_headers()


def _handle_export(handler: BaseHTTPRequestHandler, content: str, filename: str, content_type: str) -> None:
    encoded = content.encode("utf-8")
    handler.send_response(HTTPStatus.OK)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Disposition", f'attachment; filename="{filename}"')
    handler.send_header("Content-Length", str(len(encoded)))
    handler.end_headers()
    handler.wfile.write(encoded)


class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        parsed_url = urlparse(self.path)

        if parsed_url.path.startswith("/assets/"):
            assets_path = (Path(__file__).resolve().parent.parent / "assets").resolve()
            asset_path = (assets_path / unquote(parsed_url.path.removeprefix("/assets/"))).resolve()
            if not asset_path.is_relative_to(assets_path):
                self.send_error(HTTPStatus.NOT_FOUND, "Asset not found")
                return
            if asset_path.exists() and asset_path.is_file():
                mime_map = {
                    ".png": "image/png",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".webp": "image/webp",
                    ".gif": "image/gif",
                    ".svg": "image/svg+xml",
                }
                mime_type = mime_map.get(asset_path.suffix.lower(), "application/octet-stream")
                data = asset_path.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_error(HTTPStatus.NOT_FOUND, "Asset not found")
            return

        current_state = _state_from_uploads()

        if parsed_url.path == "/export.csv":
            records = current_state.records if current_state else []
            _handle_export(self, export_records_to_csv(records), "umsteiger-scores.csv", "text/csv; charset=utf-8")
            return

        if parsed_url.path == "/export.json":
            records = current_state.records if current_state else []
            _handle_export(self, export_records_to_json(records), "umsteiger-scores.json", "application/json; charset=utf-8")
            return

        if parsed_url.path == "/export.html":
            previous_wins = _load_win_snapshot()
            _handle_export(
                self,
                render_offline_html(current_state, previous_wins=previous_wins),
                "umsteiger-dashboard.html",
                "text/html; charset=utf-8",
            )
            return

        previous_wins = _load_win_snapshot()
        html_body = _render_page(current_state, previous_wins=previous_wins)
        encoded = html_body.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_POST(self) -> None:  # noqa: N802
        parsed_url = urlparse(self.path)
        if parsed_url.path == "/upload":
            _handle_upload(self)
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Unknown path")

    def log_message(self, format: str, *args) -> None:  # noqa: A003
        return


def main(host: str = "127.0.0.1", port: int = 8000, argv: list[str] | None = None) -> None:
    if argv is not None:
        parser = argparse.ArgumentParser(description="Run or export the Umsteiger dashboard")
        parser.add_argument("--export-html", metavar="PATH", help="write a self-contained offline HTML dashboard")
        args = parser.parse_args(argv)
        if args.export_html:
            output_path = export_offline_html(Path(args.export_html))
            print(f"Wrote offline dashboard to {output_path}")
            return

    server = ThreadingHTTPServer((host, port), DashboardHandler)
    print(f"Serving Umsteiger Dashboard on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Shutting down...")
    finally:
        server.server_close()