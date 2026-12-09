"""Run with: uv run python -m unittest discover -s tests -v."""

import tempfile
import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from textual.widgets import DataTable, Input, Select, Static, TextArea

from charts import save_png, terminal_chart
from expense_tracker import ExpenseApp, GraphScreen, TransactionForm
from ledger import (
    LedgerError,
    Store,
    Transaction,
    chart_series,
    month_summary,
    parse_amount,
    read_types,
)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.store = Store(self.directory)

    def transaction(self, day="2024-01-12", amount="10.50", kind="Food", note=""):
        return Transaction.create(day, amount, kind, note)

    def test_csv_round_trip_preserves_names_unicode_and_quoted_notes(self):
        row = self.transaction(
            kind="Old, type [bold]", note='茶, lunch "special"\nsecond line'
        )
        self.store.save(row)
        self.assertEqual(self.store.month(2024, 1), [row])
        self.assertTrue((self.directory / "202401.csv").exists())
        self.assertFalse((self.directory / ".pending-write.json").exists())

    def test_transactions_are_newest_first(self):
        older = self.transaction(day="2024-01-01", amount="10")
        newer = self.transaction(day="2024-01-20", amount="20")
        later_month = self.transaction(day="2024-02-01", amount="30")
        for row in (older, newer, later_month):
            self.store.save(row)

        self.assertEqual(self.store.month(2024, 1), [newer, older])
        self.assertEqual(self.store.year(2024), [later_month, newer, older])

    def test_same_month_edit_replaces_instead_of_duplicating(self):
        row = self.transaction()
        self.store.save(row)
        changed = replace(row, amount=Decimal("12.34"), type="Removed from list")
        self.store.save(changed, row)
        self.assertEqual(self.store.month(2024, 1), [changed])

    def test_credit_round_trip_and_direction_edit(self):
        row = Transaction.create("2024-01-12", "1500", "Salary", direction="credit")
        self.store.save(row)
        self.assertEqual(self.store.month(2024, 1), [row])
        self.assertIn("direction", self.store.path(2024, 1).read_text().splitlines()[0])
        changed = replace(row, direction="debit", type="Housing")
        self.store.save(changed, row)
        self.assertEqual(self.store.month(2024, 1), [changed])

    def test_legacy_csv_reads_as_debit_and_upgrades_on_save(self):
        path = self.store.path(2024, 1)
        content = 'id,date,amount,type,note\nold,2024-01-01,12.50,Retired,"Old, note"\n'
        path.write_text(content)
        row = self.store.month(2024, 1)[0]
        self.assertEqual(row.direction, "debit")
        self.assertEqual(path.read_text(), content)
        credit = Transaction.create("2024-01-02", "20", "Refund", direction="credit")
        self.store.save(credit)
        self.assertEqual(self.store.month(2024, 1), [credit, row])
        self.assertEqual(
            path.read_text().splitlines()[0], "id,date,amount,direction,type,note"
        )

    def test_invalid_direction_is_rejected_without_overwriting_csv(self):
        with self.assertRaises(LedgerError):
            Transaction.create("2024-01-01", "10", "Other", direction="transfer")
        path = self.store.path(2024, 1)
        content = "id,date,amount,direction,type,note\nx,2024-01-01,10,invalid,Other,\n"
        path.write_text(content)
        with self.assertRaises(LedgerError):
            self.store.save(self.transaction())
        self.assertEqual(path.read_text(), content)

    def test_date_edit_moves_row_and_preserves_other_rows(self):
        row = self.transaction()
        neighbor = self.transaction(day="2024-02-02")
        self.store.save(row)
        self.store.save(neighbor)
        moved = replace(row, date=date(2024, 2, 1))
        self.store.save(moved, row)
        self.assertEqual(self.store.month(2024, 1), [])
        self.assertEqual(self.store.month(2024, 2), [neighbor, moved])

    def test_stale_edit_does_not_overwrite_another_edit(self):
        row = self.transaction()
        self.store.save(row)
        changed = replace(row, note="Already updated")
        self.store.save(changed, row)
        with self.assertRaisesRegex(LedgerError, "changed elsewhere"):
            self.store.save(replace(row, note="Stale copy"), row)
        self.assertEqual(self.store.month(2024, 1), [changed])

    def test_duplicate_id_rejected(self):
        row = self.transaction()
        self.store.save(row)
        with self.assertRaises(LedgerError):
            self.store.save(row)
        self.assertEqual(self.store.month(2024, 1), [row])

    def test_corrupt_csv_is_not_overwritten(self):
        for content in (
            "date,amount\n",
            "id,date,amount,type,note\nx,2024-01-01,nope,Food,\n",
            "id,date,amount,type,note\nx,2024-02-01,12,Food,\n",
            "id,date,amount,type,note\nx,2024-01-01,12,Food,,extra\n",
        ):
            with self.subTest(content=content):
                path = self.store.path(2024, 1)
                path.write_text(content)
                with self.assertRaises(LedgerError):
                    self.store.save(self.transaction())
                self.assertEqual(path.read_text(), content)

    def test_interrupted_cross_month_edit_recovers_both_files(self):
        row = self.transaction()
        self.store.save(row)
        changed = replace(row, date=date(2024, 2, 3))
        atomic = self.store._atomic_text
        calls = 0

        def interrupt(path, content):
            nonlocal calls
            calls += 1
            if calls == 3:  # Journal and one CSV are durable; second CSV fails.
                raise OSError("Simulated interruption")
            return atomic(path, content)

        with (
            patch.object(self.store, "_atomic_text", side_effect=interrupt),
            self.assertRaises(OSError),
        ):
            self.store.save(changed, row)
        self.assertTrue((self.directory / ".pending-write.json").exists())
        reopened = Store(self.directory)
        self.assertEqual(reopened.month(2024, 1), [])
        self.assertEqual(reopened.month(2024, 2), [changed])

    def test_invalid_journal_does_not_write_outside_data_directory(self):
        journal = self.directory / ".pending-write.json"
        journal.write_text('{"../unsafe.csv": "contents"}')
        with self.assertRaises(LedgerError):
            self.store.month(2024, 1)
        self.assertTrue(journal.exists())

    def test_types_reload_does_not_rewrite_history(self):
        types = self.directory / "types.txt"
        types.write_text("Food\nTransport\nFood\n\n", encoding="utf-8")
        self.assertEqual(read_types(types), ["Food", "Transport"])
        row = self.transaction()
        self.store.save(row)
        types.write_text("Travel\n", encoding="utf-8")
        self.assertEqual(read_types(types), ["Travel"])
        changed = replace(row, amount=Decimal("13.00"))
        self.store.save(changed, row)
        self.assertEqual(self.store.month(2024, 1)[0].type, "Food")

    def test_invalid_money_and_dates(self):
        for value in (
            "0",
            "-1",
            "1.001",
            "NaN",
            "Infinity",
            "",
            "1,000",
            "1e999",
            "1_000",
        ):
            with self.subTest(value=value), self.assertRaises(LedgerError):
                parse_amount(value)
        self.assertEqual(parse_amount("0.10"), Decimal("0.10"))
        for day in ("2024-02-30", "20240112", "9999-12-31", "2024-1-1"):
            with self.subTest(day=day), self.assertRaises(LedgerError):
                self.transaction(day=day)


class SummaryTests(unittest.TestCase):
    TODAY = date(2024, 3, 10)

    def rows(self):
        return [
            Transaction("a", date(2024, 2, 1), Decimal("29.00"), "Old type"),
            Transaction("b", date(2024, 3, 1), Decimal("10.00"), "Food"),
            Transaction("c", date(2024, 3, 10), Decimal("20.00"), "Food"),
            Transaction("d", date(2024, 3, 10), Decimal("5.00"), "Transport"),
            Transaction("e", date(2024, 3, 11), Decimal("900.00"), "Future"),
        ]

    def test_past_leap_month_average_counts_unspent_days(self):
        self.assertEqual(
            month_summary(self.rows(), 2024, 2, self.TODAY),
            (Decimal("29.00"), Decimal("1.00"), 29),
        )

    def test_current_month_average_uses_days_elapsed_including_today(self):
        self.assertEqual(
            month_summary(self.rows(), 2024, 3, self.TODAY),
            (Decimal("35.00"), Decimal("3.50"), 10),
        )

    def test_empty_and_future_months_do_not_divide_by_zero(self):
        self.assertEqual(
            month_summary([], 2024, 1, self.TODAY), (Decimal(0), Decimal(0), 31)
        )
        self.assertEqual(
            month_summary([], 2024, 4, self.TODAY), (Decimal(0), Decimal(0), 0)
        )

    def test_average_rounds_half_up(self):
        rows = [Transaction("a", date(2024, 3, 1), Decimal("0.05"), "Food")]
        self.assertEqual(month_summary(rows, 2024, 3, self.TODAY)[1], Decimal("0.01"))

    def test_credit_and_debit_totals_averages_and_charts_stay_separate(self):
        rows = self.rows() + [
            Transaction(
                "credit",
                date(2024, 3, 1),
                Decimal("100.00"),
                "Food",
                direction="credit",
            )
        ]
        self.assertEqual(
            month_summary(rows, 2024, 3, self.TODAY),
            (Decimal("35.00"), Decimal("3.50"), 10),
        )
        self.assertEqual(
            month_summary(rows, 2024, 3, self.TODAY, direction="credit"),
            (Decimal("100.00"), Decimal("10.00"), 10),
        )
        _, debit = chart_series(rows, 2024, 3, self.TODAY)
        _, credit = chart_series(rows, 2024, 3, self.TODAY, direction="credit")
        self.assertEqual(sum(debit["Food"]), Decimal("30.00"))
        self.assertEqual(sum(credit["Food"]), Decimal("100.00"))
        self.assertNotIn("Transport", credit)

    def test_month_chart_keeps_all_days_and_future_days_empty(self):
        labels, series = chart_series(self.rows(), 2024, 3, self.TODAY)
        self.assertEqual(len(labels), 31)
        self.assertEqual(series["Food"][0], Decimal("10.00"))
        self.assertEqual(series["Food"][9], Decimal("20.00"))
        self.assertEqual(series["Transport"][9], Decimal("5.00"))
        self.assertNotIn("Future", series)
        self.assertTrue(all(not any(values[10:]) for values in series.values()))

    def test_year_chart_has_twelve_months_and_includes_removed_type(self):
        labels, series = chart_series(self.rows(), 2024, today=self.TODAY)
        self.assertEqual(
            labels,
            [
                "Jan",
                "Feb",
                "Mar",
                "Apr",
                "May",
                "Jun",
                "Jul",
                "Aug",
                "Sep",
                "Oct",
                "Nov",
                "Dec",
            ],
        )
        self.assertEqual(series["Old type"][1], Decimal("29.00"))
        self.assertEqual(series["Food"][2], Decimal("30.00"))
        self.assertEqual(sum(map(sum, series.values())), Decimal("64.00"))

    def test_png_is_generated_and_terminal_labels_are_literal(self):
        labels, series = chart_series(self.rows(), 2024, 3, self.TODAY)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chart.png"
            save_png(path, "March 2024", labels, series)
            self.assertEqual(path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        text = terminal_chart(labels, {"[bold]": series["Food"]}, monthly=True)
        self.assertIn("[bold]", text.plain)


class TUITests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.types = self.root / "debit_types.txt"
        self.types.write_text("Food\nTransport\n")
        self.credit_types = self.root / "credit_types.txt"
        self.credit_types.write_text("Salary\nRefund\n")
        self.store = Store(self.root / "data")
        self.app = ExpenseApp(self.store, self.types, self.credit_types, "SGD")

    async def test_add_edit_move_and_retired_type_via_keyboard(self):
        async with self.app.run_test(size=(120, 42)) as pilot:
            await pilot.press("a")
            self.assertIsInstance(self.app.screen, TransactionForm)
            focused = self.app.focused
            await pilot.press("tab")
            self.assertIsNot(self.app.focused, focused)
            self.app.screen.query_one("#date", Input).value = "2024-02-03"
            self.app.screen.query_one("#amount", Input).value = "12.50"
            self.app.screen.query_one("#type", Select).value = "Food"
            self.app.screen.query_one("#note", TextArea).text = "Lunch"
            await pilot.press("ctrl+s")
            await pilot.pause()
            self.assertEqual(self.app.query_one(DataTable).row_count, 1)
            self.assertIn(
                "Daily average", str(self.app.query_one("#summary", Static).render())
            )
            self.types.write_text("Transport\n")
            await pilot.press("enter")
            self.assertIsInstance(self.app.screen, TransactionForm)
            self.assertEqual(self.app.screen.query_one("#type", Select).value, "Food")
            self.app.screen.query_one("#date", Input).value = "2024-03-05"
            self.app.screen.query_one("#amount", Input).value = "15.00"
            await pilot.press("ctrl+s")
            await pilot.pause()
            self.assertEqual(self.store.month(2024, 2), [])
            self.assertEqual(self.store.month(2024, 3)[0].type, "Food")
            self.assertEqual(self.app.month, 3)

    async def test_invalid_amount_keeps_form_open_and_cancel_writes_nothing(self):
        async with self.app.run_test(size=(100, 40)) as pilot:
            await pilot.press("a")
            self.app.screen.query_one("#amount", Input).value = "NaN"
            self.app.screen.query_one("#type", Select).value = "Food"
            await pilot.press("ctrl+s")
            await pilot.pause()
            self.assertIsInstance(self.app.screen, TransactionForm)
            self.assertIn(
                "valid amount",
                str(self.app.screen.query_one("#error", Static).render()),
            )
            await pilot.press("escape")
            self.assertFalse(list((self.root / "data").glob("*.csv")))

    async def test_month_year_charts_and_temporary_file_cleanup(self):
        async with self.app.run_test(size=(120, 42)) as pilot:
            self.app.query_one("#year", Input).value = "2024"
            self.app.query_one("#month", Select).value = 2
            await pilot.click("#load")
            await pilot.click("#month-chart")
            await pilot.pause()
            screen = self.app.screen
            self.assertIsInstance(screen, GraphScreen)
            self.assertTrue(screen.png.is_file())
            self.assertIn(
                "29 calendar days",
                str(screen.query_one("#graph-summary", Static).render()),
            )
            path = screen.png
            await pilot.press("escape")
            await pilot.pause()
            self.assertFalse(path.exists())
            await pilot.click("#year-chart")
            await pilot.pause()
            self.assertIsNone(self.app.screen.month)
            self.assertTrue(self.app.screen.png.is_file())
            await pilot.press("escape")

    async def test_modal_blocks_main_screen_shortcuts(self):
        async with self.app.run_test(size=(80, 30)) as pilot:
            await pilot.press("m")
            screen = self.app.screen
            self.assertIsInstance(screen, GraphScreen)
            await pilot.press("a", "e", "m", "y", "r", "q")
            self.assertIs(self.app.screen, screen)
            await pilot.press("escape")
            self.assertNotIsInstance(self.app.screen, GraphScreen)

    async def test_empty_types_allows_edit_of_existing_type_but_prevents_add(self):
        self.store.save(Transaction.create("2024-01-01", "10", "Retired"))
        self.types.write_text("")
        async with self.app.run_test(size=(100, 40)) as pilot:
            await pilot.press("a")
            self.assertIsInstance(self.app.screen, TransactionForm)
            self.app.screen.query_one("#amount", Input).value = "10"
            await pilot.press("ctrl+s")
            self.assertIsInstance(self.app.screen, TransactionForm)
            self.assertIs(self.app.screen.query_one("#type", Select).value, Select.NULL)
            await pilot.press("escape")
            self.app.query_one("#year", Input).value = "2024"
            self.app.query_one("#month", Select).value = 1
            await pilot.click("#load")
            await pilot.click("#edit")
            self.assertEqual(
                self.app.screen.query_one("#type", Select).value, "Retired"
            )
            await pilot.press("escape")

    async def test_switch_direction_resets_type_and_saves_credit_with_empty_debits(
        self,
    ):
        self.types.write_text("")
        async with self.app.run_test(size=(120, 42)) as pilot:
            await pilot.press("a")
            self.app.screen.query_one("#direction", Select).value = "credit"
            await pilot.pause()
            self.app.screen.query_one("#date", Input).value = "2024-01-01"
            self.app.screen.query_one("#amount", Input).value = "2500"
            self.app.screen.query_one("#type", Select).value = "Salary"
            await pilot.press("ctrl+s")
            await pilot.pause()
            row = self.store.month(2024, 1)[0]
            self.assertEqual((row.direction, row.type), ("credit", "Salary"))
            await pilot.press("enter")
            self.app.screen.query_one("#direction", Select).value = "debit"
            await pilot.pause()
            self.assertIs(self.app.screen.query_one("#type", Select).value, Select.NULL)
            await pilot.press("escape")

    async def test_retired_credit_type_and_direction_change(self):
        self.store.save(
            Transaction.create("2024-01-01", "25", "Old refund", direction="credit")
        )
        self.credit_types.unlink()
        async with self.app.run_test(size=(120, 42)) as pilot:
            self.app.query_one("#year", Input).value = "2024"
            self.app.query_one("#month", Select).value = 1
            await pilot.click("#load")
            await pilot.click("#edit")
            self.assertEqual(
                self.app.screen.query_one("#type", Select).value, "Old refund"
            )
            self.app.screen.query_one("#direction", Select).value = "debit"
            await pilot.pause()
            self.assertIs(self.app.screen.query_one("#type", Select).value, Select.NULL)
            self.app.screen.query_one("#type", Select).value = "Food"
            await pilot.press("ctrl+s")
            await pilot.pause()
            row = self.store.month(2024, 1)[0]
            self.assertEqual((row.direction, row.type), ("debit", "Food"))

    async def test_chart_switches_to_credits(self):
        self.store.save(
            Transaction.create("2024-01-01", "25", "Refund", direction="credit")
        )
        async with self.app.run_test(size=(120, 42)) as pilot:
            self.app.query_one("#year", Input).value = "2024"
            self.app.query_one("#month", Select).value = 1
            await pilot.click("#month-chart")
            screen = self.app.screen
            debit_png = screen.png
            screen.query_one("#graph-direction", Select).value = "credit"
            await pilot.pause()
            self.assertIn(
                "25.00", str(screen.query_one("#graph-summary", Static).render())
            )
            self.assertIn("Refund", str(screen.query_one("#plot", Static).render()))
            credit_png = screen.png
            self.assertNotEqual(debit_png, credit_png)
            self.assertTrue(credit_png.exists())
            await pilot.press("escape")
            await pilot.pause()
            self.assertFalse(debit_png.exists())
            self.assertFalse(credit_png.exists())


if __name__ == "__main__":
    unittest.main()
