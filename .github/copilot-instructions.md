# Repository instructions

## Commands

- Use the project virtual environment from the repository root:
  `source umsteiger-dashboard/bin/activate`
- Run the local dashboard: `python3 app.py`
- Run the dashboard on different host/port settings only through `main(host, port)`; CLI flags currently support only HTML export.
- Export a standalone dashboard: `python3 app.py --export-html umsteiger-dashboard.html`
- Run the full test suite: `python3 -m unittest discover -s tests -v`
- Run one test file: `python3 -m unittest tests/test_parser.py -v`
- Run one test method: `python3 -m unittest tests.test_parser.ParserTests.test_parse_whatsapp_export_only_handles_formatted_scores -v`
- There is no separate build, lint, formatter, or dependency manifest in the repository.

## Architecture

- `app.py` is a thin entry point that calls `umsteiger_dashboard.app.main()`.
- `umsteiger_dashboard/app.py` owns the HTTP server, HTML/SVG rendering, asset embedding, uploads, exports, and offline snapshot behavior. It uses `ThreadingHTTPServer` and is mostly server-side generated HTML with embedded browser JavaScript.
- `umsteiger_dashboard/parser.py` converts WhatsApp text exports into normalized `ScoreRecord` values. It intentionally recognizes only `umsteigen.app` messages with a valid score and a run date that matches the WhatsApp message date.
- `umsteiger_dashboard/charting.py` derives daily series, average-score rankings, and monthly/all-time win counts from normalized records.
- `umsteiger_dashboard/models.py` contains the shared frozen dataclasses. `umsteiger_dashboard/storage.py` owns JSON state and CSV/JSON import/export.
- `assets/` contains player portraits and `assets/group-picture.png`. `uploads/` holds WhatsApp `.txt` exports used for local-first data loading.

## Runtime and Data Flow

- `_state_from_uploads()` uses the most recently modified `.txt` file in `uploads/`; only when none exist does it fall back to `.umsteiger_state.json`.
- Uploading through `POST /upload` accepts a WhatsApp export plus CSV/JSON imports, then writes `.umsteiger_state.json` locally.
- `/export.csv`, `/export.json`, `/export.html`, and `--export-html` use the same normalized in-memory records.
- `.umsteiger_state.json`, `.umsteiger_previous_wins.json`, `uploads/*.txt`, the generated HTML, and the environment directory are gitignored local state. Do not commit them or test fixtures that contain real chat content.
- `/export.html` and live `/export.html` responses embed referenced assets as base64-backed object URLs for a self-contained offline dashboard.

## Repository Conventions

- Keep score records in ISO date strings (`YYYY-MM-DD`) and preserve `None` for missing scores rather than treating missing data as zero.
- A player's highest score on a date is its score for that date; each player tied for the highest score receives a win. Preserve tie behavior in both chart and win-count code.
- Parser source dates must match the run date. Numeric run dates support `DD.MM.YYYY`/`DD/MM/YYYY`; text run dates support month names and may omit the year only when the year is inferred from the message date.
- Bare numeric messages, chat lines without `umsteigen.app`, and run dates that do not match the sending date are not score records.
- Portrait lookup normalizes the player name and asset stem by removing all non-alphanumeric characters and matching case-insensitively, so filenames such as `Jorge_Dussán.png` correspond to `Jorge Dussán`. Asset routes must remain URL-decoded and restricted to files under `assets/`.
- Player-specific chart colors are maintained in `PLAYER_COLORS`; unknown players use the fallback palette in `charting.py`.
- Rendering helpers are extensively asserted by string/DOM fragments in `tests/test_app.py`. Update focused rendering tests when changing generated HTML, chart labels, routes, or asset behavior.
