from __future__ import annotations

import argparse
import cgi
import json
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from .charting import build_win_counts
from .models import ParseWarning, ScoreRecord, WinCount
from .parser import parse_whatsapp_export
from .rendering import (
    _available_months,
    _dates_for_series,
    _embed_assets,
    _escape,
    _latest_win_index,
    _month_label,
    _portrait_image,
    _portrait_size,
    _portrait_url,
    _previous_month,
    _render_average_chart,
    _render_daily_chart,
    _render_monthly_win_counts,
    _render_page,
    _render_win_counts,
    render_offline_html,
)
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