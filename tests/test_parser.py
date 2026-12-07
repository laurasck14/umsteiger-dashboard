import unittest

from umsteiger_dashboard.parser import parse_whatsapp_export


class ParserTests(unittest.TestCase):
    def test_parse_whatsapp_export_uses_display_name_for_lou_puzzle(self) -> None:
        result = parse_whatsapp_export(
            "19.09.2026, 09:02 - Lou Puzzle: umsteigen.app · Berlin 🚇 19 Sept 390 / 500 · Umsteige-Profi",
            known_players=["Lou Jeuris"],
        )

        self.assertEqual([record.player for record in result.records], ["Lou Jeuris"])
        self.assertEqual(result.players, ["Lou Jeuris"])

    def test_parse_whatsapp_export_only_handles_formatted_scores(self) -> None:
        result = parse_whatsapp_export(
            """
19.09.2026, 09:01 - Anna: 452
19.09.2026, 09:02 - Ben: umsteigen.app · Berlin 🚇 19. Sept. 390 / 500 · Umsteige-Profi 🟢–🟡–🟢–🟢–🟢
            """.strip()
        )

        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].date, "2026-09-19")
        self.assertEqual(result.records[0].player, "Ben")
        self.assertEqual(result.records[0].score, 390)
        self.assertEqual(result.records[0].max_score, 500)
        self.assertEqual(result.players, ["Ben"])

    def test_parse_whatsapp_export_ignores_non_score_chatter(self) -> None:
        result = parse_whatsapp_export(
            """
19.09.2026, 09:01 - Anna: hello
19.09.2026, 09:02 - Clara: how are you?
            """.strip(),
        )

        self.assertEqual(result.records, [])
        self.assertEqual(result.warnings, [])

    def test_parse_whatsapp_export_keeps_score_with_trailing_chat(self) -> None:
        result = parse_whatsapp_export(
            """
14.10.2026, 09:01 - Anna: umsteigen.app · Berlin 🚇 14 Oct. 331 / 500 · Daily commuter
I am out from this fight today 🤣
            """.strip(),
        )

        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].score, 331)
        self.assertEqual(result.records[0].max_score, 500)

    def test_parse_whatsapp_export_rejects_out_of_range_scores(self) -> None:
        result = parse_whatsapp_export(
            """
19.09.2026, 09:01 - Anna: umsteigen.app · Berlin 🚇 19 Sept 501 / 500 · Daily commuter
19.09.2026, 09:02 - Ben: umsteigen.app · Berlin 🚇 19. Sept. 0 / 500 · First-time rider
            """.strip()
        )

        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].player, "Ben")
        self.assertEqual(result.records[0].score, 0)

    def test_parse_whatsapp_export_marks_duplicate_scores(self) -> None:
        result = parse_whatsapp_export(
            """
            19.09.2026, 09:01 - Anna: umsteigen.app · Berlin 🚇 19 Sept 400 / 500 · Daily commuter
19.09.2026, 09:02 - Anna: umsteigen.app · Berlin 🚇 19 Sept 450 / 500 · Daily commuter
            """.strip()
        )

        self.assertEqual(len(result.records), 2)
        self.assertTrue(any(warning.kind == "duplicate-score" for warning in result.warnings))

    def test_parse_whatsapp_export_ignores_multimedia_and_chatty_messages(self) -> None:
        result = parse_whatsapp_export(
            """
13/9/26, 8:10 - Laura Santa Cruz: Guten fucking Morgen
13/9/26, 8:10 - Cambiaste la descripción del grupo
17/9/26, 14:09 - Salvatore Lauricella: <Multimedia omitido>
17/9/26, 14:10 - Añadiste a Antonio Robert.
            19.09.2026, 09:01 - Anna: 452
19.09.2026, 09:02 - Ben: umsteigen.app · Berlin 🚇 19. Sept. 390 / 500 · Umsteige-Profi 🟢–🟡–🟢–🟢–🟢
            """.strip()
        )

        self.assertEqual(len(result.records), 1)
        self.assertEqual([record.player for record in result.records], ["Ben"])
        self.assertEqual([record.score for record in result.records], [390])

    def test_parse_whatsapp_export_rejects_scores_for_a_different_run_date(self) -> None:
        result = parse_whatsapp_export(
            """
20.09.2026, 09:02 - Ben: umsteigen.app · Berlin 🚇 19. Sept. 390 / 500 · Umsteige-Profi
            """.strip()
        )

        self.assertEqual(result.records, [])

    def test_parse_whatsapp_export_rejects_scores_without_a_run_date(self) -> None:
        result = parse_whatsapp_export(
            """
19.09.2026, 09:02 - Ben: umsteigen.app · Berlin 🚇 390 / 500 · Umsteige-Profi
            """.strip()
        )

        self.assertEqual(result.records, [])

    def test_parse_whatsapp_export_matches_explicit_run_date_year(self) -> None:
        result = parse_whatsapp_export(
            """
19.09.2026, 09:02 - Ben: umsteigen.app · Berlin 🚇 19.09.2026 390 / 500 · Umsteige-Profi
19.09.2026, 09:03 - Anna: umsteigen.app · Berlin 🚇 19.09.2025 390 / 500 · Umsteige-Profi
            """.strip()
        )

        self.assertEqual([record.player for record in result.records], ["Ben"])