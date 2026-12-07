from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from .models import ParseResult, ParseWarning, ScoreRecord

LINE_PATTERN = re.compile(
    r"^(?P<date>\d{1,2}[./]\d{1,2}[./]\d{2,4}),\s*(?P<time>\d{1,2}:\d{2})\s*-\s*(?P<sender>[^:]+):\s*(?P<message>.*)$"
)
SYSTEM_LINE_PATTERN = re.compile(
    r"^(?P<date>\d{1,2}[./]\d{1,2}[./]\d{2,4}),\s*(?P<time>\d{1,2}:\d{2})\s*-\s*(?P<message>.*)$"
)
SCORE_PATTERN = re.compile(r"(?P<score>\d{1,3})\s*/\s*(?P<max_score>\d{1,3})")
RUN_DATE_PATTERN = re.compile(
    r"(?P<day>\d{1,2})[./](?P<month>\d{1,2})(?:[./](?P<year>\d{2,4}))?\.?(?!\d)"
    r"|(?P<text_day>\d{1,2})\.?\s+(?P<text_month>[^\W\d_]+)\.?"
    r"(?:\s+(?P<text_year>\d{2,4}))?(?![\w])",
    re.IGNORECASE,
)
MONTH_NUMBERS = {
    "jan": 1,
    "january": 1,
    "januar": 1,
    "feb": 2,
    "february": 2,
    "februar": 2,
    "mar": 3,
    "march": 3,
    "mär": 3,
    "märz": 3,
    "maerz": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "mai": 5,
    "jun": 6,
    "june": 6,
    "juni": 6,
    "jul": 7,
    "july": 7,
    "juli": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "okt": 10,
    "oktober": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
    "dez": 12,
    "dezember": 12,
}
PLAYER_NAME_ALIASES = {"lou puzzle": "Lou Jeuris"}


@dataclass
class _ParsedLine:
    date: str
    sender: str
    message: str
    line_number: int
    line: str


def _normalize_date(raw_date: str) -> str:
    separator = "." if "." in raw_date else "/"
    day_text, month_text, year_text = [part.strip() for part in raw_date.split(separator)]
    year_value = int(year_text)
    if year_value < 100:
        year_value += 2000
    normalized = date(year_value, int(month_text), int(day_text))
    return normalized.isoformat()


def _embedded_date_matches(message: str, message_date: str) -> bool:
    sent_date = date.fromisoformat(message_date)
    app_message = message.lower().split("umsteigen.app", maxsplit=1)[-1]
    score_match = SCORE_PATTERN.search(app_message)
    if score_match is None:
        return False

    for match in RUN_DATE_PATTERN.finditer(app_message[: score_match.start()]):
        raw_day = match.group("day") or match.group("text_day")
        raw_month = match.group("month") or match.group("text_month")
        if raw_day is None or raw_month is None:
            continue
        day = int(raw_day)
        if raw_month.isdigit():
            month = int(raw_month)
        else:
            month = MONTH_NUMBERS.get(raw_month.rstrip(".").casefold(), 0)
        raw_year = match.group("year") or match.group("text_year")

        try:
            if raw_year is None:
                run_date = date(sent_date.year, month, day)
            else:
                year = int(raw_year)
                if year < 100:
                    year += 2000
                run_date = date(year, month, day)
        except ValueError:
            continue
        return run_date == sent_date

    return False


def _extract_score(message: str, message_date: str) -> tuple[int | None, int | None, str]:
    trimmed = message.strip()
    if not trimmed:
        return (None, None, "missing")

    if "umsteigen.app" not in trimmed.lower():
        return (None, None, "missing")

    explicit_match = SCORE_PATTERN.search(trimmed)
    if explicit_match is not None:
        if not _embedded_date_matches(trimmed, message_date):
            return (None, None, "missing")
        score = int(explicit_match.group("score"))
        max_score = int(explicit_match.group("max_score"))
        if 0 <= score <= 500 and 0 < max_score <= 500:
            return (score, max_score, "parsed")
        return (None, None, "missing")

    return (None, None, "missing")


def _warning(line_number: int, kind: str, message: str, line: str) -> ParseWarning:
    return ParseWarning(line_number=line_number, kind=kind, message=message, line=line)


def _record_id(record_date: str, player: str, score: int, line_number: int) -> str:
    return f"{record_date}:{player}:{score}:{line_number}"


def parse_whatsapp_export(text: str, known_players: list[str] | None = None) -> ParseResult:
    warnings: list[ParseWarning] = []
    records: list[ScoreRecord] = []
    players: set[str] = set()
    seen_score_keys: set[tuple[str, str]] = set()
    allowed_players = {player.strip().lower() for player in known_players} if known_players else None

    def finalize(parsed_line: _ParsedLine | None) -> None:
        if parsed_line is None:
            return

        sender = parsed_line.sender.strip()
        sender_key = sender.lower()
        player = PLAYER_NAME_ALIASES.get(sender_key, sender)

        if allowed_players is not None and player.lower() not in allowed_players:
            return

        score, max_score, status = _extract_score(parsed_line.message, parsed_line.date)
        if score is None:
            return

        players.add(player)
        record_date = parsed_line.date
        score_key = (record_date, player.lower())
        if score_key in seen_score_keys:
            warnings.append(
                _warning(
                    parsed_line.line_number,
                    "duplicate-score",
                    f"Duplicate score for {player} on {record_date}.",
                    parsed_line.line,
                )
            )
        else:
            seen_score_keys.add(score_key)

        records.append(
            ScoreRecord(
                id=_record_id(record_date, player, score, parsed_line.line_number),
                date=record_date,
                player=player,
                score=score,
                max_score=max_score,
                source=parsed_line.line,
                status=status,
            )
        )

    current_line: _ParsedLine | None = None
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue

        header_match = LINE_PATTERN.match(raw_line)
        if header_match is not None:
            finalize(current_line)
            current_line = _ParsedLine(
                date=_normalize_date(header_match.group("date")),
                sender=header_match.group("sender"),
                message=header_match.group("message"),
                line_number=line_number,
                line=raw_line,
            )
            continue

        if SYSTEM_LINE_PATTERN.match(stripped) is not None:
            finalize(current_line)
            current_line = None
            continue

        if current_line is not None:
            current_line = _ParsedLine(
                date=current_line.date,
                sender=current_line.sender,
                message=f"{current_line.message}\n{stripped}",
                line_number=current_line.line_number,
                line=f"{current_line.line}\n{stripped}",
            )
            continue

        continue

    finalize(current_line)

    return ParseResult(records=records, warnings=warnings, players=sorted(players))