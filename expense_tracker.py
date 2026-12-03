#!/usr/bin/env -S uv run
"""Run with: uv run main"""

from __future__ import annotations

import argparse
import calendar
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.containers import Horizontal, ScrollableContainer, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    Select,
    Static,
    TextArea,
)

from charts import save_png, terminal_chart
from ledger import (
    LedgerError,
    Store,
    Transaction,
    chart_series,
    month_summary,
    read_types,
    validate_month,
)

ROOT = Path(__file__).resolve().parent
MONTHS = [
    (f"{month:02d} · {calendar.month_name[month]}", month) for month in range(1, 13)
]


class TransactionForm(ModalScreen[Transaction | None]):
    BINDINGS: ClassVar = [("escape", "cancel", "Cancel"), ("ctrl+s", "save", "Save")]

    def __init__(
        self,
        types_files: dict[str, Path],
        initial_date: date,
        original: Transaction | None = None,
    ):
        super().__init__()
        self.original = original
        self.initial_date = initial_date
        self.types_files = types_files

    def compose(self) -> ComposeResult:
        original = self.original
        with VerticalScroll(id="form", classes="dialog"):
            yield Label(
                "Edit transaction" if original else "Add transaction",
                classes="dialog-title",
            )
            yield Label("Date · YYYY-MM-DD")
            yield Input(
                original.date.isoformat()
                if original
                else self.initial_date.isoformat(),
                id="date",
            )
            yield Label("Direction")
            yield Select(
                [("Debit · money out", "debit"), ("Credit · money in", "credit")],
                value=original.direction if original else "debit",
                allow_blank=False,
                id="direction",
            )
            yield Label("Amount · no sign, up to two decimal places")
            yield Input(
                str(original.amount) if original else "",
                placeholder="12.50",
                id="amount",
            )
            yield Label("Transaction type")
            yield Select(
                [],
                prompt="Choose a type",
                id="type",
            )
            yield Static("", id="type-hint", classes="hint", markup=False)
            yield Label("Note · optional")
            yield TextArea(original.note if original else "", id="note")
            yield Static("", id="error", markup=False)
            with Horizontal(classes="buttons"):
                yield Button("Save", variant="success", id="save")
                yield Button("Cancel", id="cancel")
        yield Footer()

    def on_mount(self):
        self.refresh_types()
        self.query_one("#amount", Input).focus()

    @on(Select.Changed, "#direction")
    def refresh_types(self):
        direction = str(self.query_one("#direction", Select).value)
        if direction not in self.types_files:
            return
        path = self.types_files[direction]
        message = ""
        try:
            types = read_types(path)
        except (OSError, UnicodeError) as exc:
            types = []
            message = f"Cannot load {path}: {exc}"
        original = self.original
        keep_original = original and original.direction == direction
        if keep_original and original.type not in types:
            types.append(original.type)
            message += " Saved type is no longer listed; you can keep it."
        elif not types:
            message += f" Add at least one {direction} type to {path}, one per line."
        selector = self.query_one("#type", Select)
        selector.set_options([(kind, kind) for kind in types])
        if keep_original:
            selector.value = original.type
        self.query_one("#type-hint", Static).update(message.strip())

    def action_cancel(self):
        self.dismiss(None)

    @on(Button.Pressed, "#cancel")
    def cancel(self):
        self.action_cancel()

    @on(Button.Pressed, "#save")
    def action_save(self):
        try:
            kind = self.query_one("#type", Select).value
            if kind is Select.NULL:
                raise LedgerError("Choose a transaction type.")
            direction = str(self.query_one("#direction", Select).value)
            transaction = Transaction.create(
                self.query_one("#date", Input).value,
                self.query_one("#amount", Input).value,
                str(kind),
                self.query_one("#note", TextArea).text,
                transaction_id=self.original.id if self.original else None,
                direction=direction,
            )
            self.app.store.save(transaction, self.original)
        except (LedgerError, OSError) as exc:
            self.query_one("#error", Static).update(str(exc))
            return
        self.dismiss(transaction)


class GraphScreen(ModalScreen[None]):
    BINDINGS: ClassVar = [("escape", "close", "Back"), ("o", "open", "Open PNG")]

    def __init__(self, year: int, month: int | None, store: Store, currency: str):
        super().__init__()
        self.year, self.month, self.store, self.currency = year, month, store, currency
        self.temporary: tempfile.TemporaryDirectory | None = None
        self.png: Path | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="graph-dialog", classes="dialog"):
            yield Label("Transaction chart", classes="dialog-title", id="graph-title")
            yield Select(
                [("Debits · money out", "debit"), ("Credits · money in", "credit")],
                value="debit",
                allow_blank=False,
                id="graph-direction",
            )
            yield Static("", id="graph-summary", markup=False)
            with ScrollableContainer(id="graph-scroll"):
                yield Static("Generating graph…", id="plot", markup=False)
            yield Static("", id="graph-status", markup=False)
            with Horizontal(classes="buttons"):
                yield Button(
                    "Open PNG", id="open-png", variant="primary", disabled=True
                )
                yield Button("Back", id="close-graph")
        yield Footer()

    def on_mount(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="expense-chart-")
        self.render_chart()

    @on(Select.Changed, "#graph-direction")
    def render_chart(self):
        if self.temporary is None:
            return
        self.query_one("#open-png", Button).disabled = True
        try:
            direction = str(self.query_one("#graph-direction", Select).value)
            rows = (
                self.store.month(self.year, self.month)
                if self.month
                else self.store.year(self.year)
            )
            labels, series = chart_series(
                rows, self.year, self.month, direction=direction
            )
            title = (
                f"{calendar.month_name[self.month]} {self.year:04d}"
                if self.month
                else f"{self.year:04d}"
            )
            self.query_one("#graph-title", Label).update(
                f"{title} · {direction}s by type"
            )
            if self.month:
                total, average, days = month_summary(
                    rows, self.year, self.month, direction=direction
                )
                average_text = f"{average:,.2f} {self.currency}" if days else "N/A"
                summary = (
                    f"Total {direction}s {total:,.2f} {self.currency}   ·   Daily average {average_text}"
                    f"   ·   {days} calendar days"
                )
            else:
                total = sum(sum(values) for values in series.values())
                summary = f"Total {direction}s {total:,.2f} {self.currency}   ·   One stacked bar per month"
            self.query_one("#graph-summary", Static).update(summary)
            self.query_one("#plot", Static).update(
                terminal_chart(
                    labels, series, monthly=bool(self.month), currency=self.currency
                )
            )
            self.png = Path(self.temporary.name) / f"{direction}.png"
            save_png(
                self.png,
                f"{title} · {direction.title()}s by type",
                labels,
                series,
                self.currency,
            )
            self.query_one("#graph-status", Static).update(
                f"Temporary PNG: {self.png} · removed when you go back"
            )
            self.query_one("#open-png", Button).disabled = False
        except (LedgerError, OSError, ValueError, ImportError) as exc:
            self.query_one("#graph-status", Static).update(
                f"Could not generate chart: {exc}"
            )

    @on(Button.Pressed, "#open-png")
    def action_open(self):
        if not self.png or not self.png.exists():
            return
        try:
            if sys.platform == "win32":
                import os

                os.startfile(self.png)
            else:
                command = "open" if sys.platform == "darwin" else "xdg-open"
                if not shutil.which(command):
                    raise OSError(
                        f"No {command} image opener installed. PNG: {self.png}"
                    )
                result = subprocess.run(
                    [command, str(self.png)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if result.returncode:
                    raise OSError(f"No image viewer available. PNG: {self.png}")
            self.notify("Opened temporary PNG. Keep this chart open while viewing it.")
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.query_one("#graph-status", Static).update(str(exc))

    @on(Button.Pressed, "#close-graph")
    def action_close(self):
        self.dismiss(None)

    def on_unmount(self):
        if self.temporary:
            self.temporary.cleanup()


class ExpenseApp(App):
    TITLE = "Expense tracker"
    SUB_TITLE = "A clearer view of your money"
    BINDINGS: ClassVar = [
        ("a", "add", "Add"),
        ("e", "edit", "Edit"),
        ("m", "month_chart", "Month chart"),
        ("y", "year_chart", "Year chart"),
        ("r", "reload", "Reload"),
        ("q", "quit", "Quit"),
    ]
    CSS = """
    Screen { background: #0c1420; color: #dce6f2; }
    Header { background: #142236; color: #dce6f2; }
    Footer { background: #142236; }
    #main { padding: 0 3; }
    #eyebrow { height: 1; color: #8195b1; text-style: bold; }
    #period { height: 3; margin-bottom: 1; }
    #year { width: 12; margin-right: 1; }
    #month { width: 25; margin-right: 1; }
    #period Label { padding: 1 1 0 0; }
    #period Button { margin-top: 1; }
    #metrics { height: 4; margin-bottom: 1; }
    .metric { width: 1fr; height: 4; padding: 0 1; border: round #263a53; background: #142236; }
    #debit-card { margin-right: 1; border-top: solid #ed8399; }
    #credit-card { margin-right: 1; border-top: solid #56c8a0; }
    #net-card { border-top: solid #68a9ef; }
    #summary { height: auto; color: #9aadc5; }
    #transactions { height: 1fr; margin: 1 0; border: round #263a53; background: #101c2c; }
    DataTable > .datatable--header { background: #1b2c43; color: #aec0d7; text-style: bold; }
    DataTable > .datatable--cursor { background: #244a62; color: #ffffff; }
    Button { height: 1; min-height: 1; width: auto; min-width: 0; padding: 0 1; border: none; background: #1a2c43; }
    Button:focus { text-style: bold underline; }
    Button.-primary { background: #315c85; }
    Button.-success { background: #22634f; }
    Input, SelectCurrent { background: #101c2c; border: round #30465e; }
    #empty { height: auto; color: #9daec0; }
    #status { height: 1; color: #a6b6c7; }
    .buttons { height: 1; }
    .buttons Button { margin-right: 1; }
    ModalScreen { align: center middle; background: #060e18 85%; }
    .dialog { background: #142236; border: round #56c8a0; padding: 1 3; }
    .dialog-title { text-style: bold; color: #7bd9b3; margin-bottom: 1; width: 1fr; }
    #form { width: 70; max-width: 95%; height: auto; max-height: 95%; }
    #form Label { margin-top: 0; }
    #form Input, #form Select { margin-bottom: 0; }
    #note { height: 4; }
    #error { color: #ff9caa; height: auto; margin: 1 0; }
    .hint { color: #e9ba68; height: auto; }
    #graph-dialog { width: 95%; height: 95%; }
    #graph-summary { height: auto; margin-bottom: 1; color: #b6c9da; }
    #graph-scroll { height: 1fr; }
    #plot { width: auto; min-width: 76; height: auto; }
    #graph-status { height: auto; max-height: 3; color: #9daec0; margin: 1 0; }
    """

    def __init__(
        self,
        store: Store,
        debit_types_file: Path,
        credit_types_file: Path,
        currency: str = "",
    ):
        super().__init__()
        self.store, self.currency = store, currency
        self.types_files = {"debit": debit_types_file, "credit": credit_types_file}
        today = date.today()
        self.year, self.month = today.year, today.month
        self.rows: list[Transaction] = []

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Vertical(id="main"):
            yield Static("M O N T H L Y   O V E R V I E W", id="eyebrow")
            with Horizontal(id="period"):
                yield Label("Year")
                yield Input(str(self.year), id="year", type="integer", max_length=4)
                yield Select(MONTHS, value=self.month, allow_blank=False, id="month")
                yield Button("View month", id="load", variant="primary")
            with Horizontal(id="metrics"):
                yield Static("", id="debit-card", classes="metric")
                yield Static("", id="credit-card", classes="metric")
                yield Static("", id="net-card", classes="metric")
            yield Static("", id="summary", markup=False)
            yield Static("", id="empty", markup=False)
            yield DataTable(id="transactions", cursor_type="row", zebra_stripes=True)
            with Horizontal(classes="buttons"):
                yield Button("+ Add", id="add", variant="success")
                yield Button("Edit", id="edit")
                yield Button("Month chart", id="month-chart")
                yield Button("Year chart", id="year-chart")
            yield Static("", id="status", markup=False)
        yield Footer()

    def on_mount(self):
        self.query_one(DataTable).add_columns(
            "Date", "Direction", "Amount", "Type", "Note"
        )
        self.query_one(DataTable).border_title = "Transaction history"
        self.load_month()
        self.query_one(DataTable).focus()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool:
        # Main-screen shortcuts must not open another form behind an active modal.
        main_actions = {"add", "edit", "month_chart", "year_chart", "reload", "quit"}
        return action not in main_actions or len(self.screen_stack) == 1

    def selected_period(self) -> tuple[int, int]:
        try:
            year = int(self.query_one("#year", Input).value)
            month = int(self.query_one("#month", Select).value)
            validate_month(year, month)
            return year, month
        except (ValueError, TypeError):
            raise LedgerError(
                "Choose a year from 1 to 9999 and a month from 1 to 12."
            ) from None

    @on(Button.Pressed, "#load")
    def load_month(self):
        try:
            year, month = self.selected_period()
            rows = self.store.month(year, month)
        except (LedgerError, OSError) as exc:
            self.notify(str(exc), severity="error", timeout=10)
            return
        self.year, self.month, self.rows = year, month, rows
        table = self.query_one(DataTable)
        table.clear()
        for row in rows:
            table.add_row(
                row.date.isoformat(),
                Text(
                    row.direction.title(),
                    style="#ed8399" if row.direction == "debit" else "#56c8a0",
                ),
                Text(f"{row.amount:,.2f}", justify="right"),
                Text(row.type),
                Text(row.note.replace("\n", " ↵ ")),
                key=row.id,
            )
        debits, debit_average, days = month_summary(rows, year, month)
        credits, credit_average, _ = month_summary(
            rows, year, month, direction="credit"
        )
        average_text = (
            f"debit {debit_average:,.2f}, credit {credit_average:,.2f} {self.currency}"
            if days
            else "N/A"
        )
        self.query_one("#summary", Static).update(
            f"{calendar.month_name[month]} {year:04d}  ·  {len(rows)} transactions\n"
            f"Daily average {average_text} ({days} days)"
        )
        for name, label, value, color in (
            ("debit", "DEBITS · MONEY OUT", debits, "#ed8399"),
            ("credit", "CREDITS · MONEY IN", credits, "#56c8a0"),
            ("net", "NET · CREDIT − DEBIT", credits - debits, "#68a9ef"),
        ):
            card = Text(f"{label}\n", style="#9aadc5")
            card.append(f"{value:,.2f} {self.currency}", style=f"bold {color}")
            self.query_one(f"#{name}-card", Static).update(card)
        self.query_one("#empty", Static).update(
            "" if rows else "No transactions this month. Press A to add a transaction."
        )
        self.query_one("#edit", Button).disabled = not rows
        status = self.query_one("#status", Static)
        status.update(
            f"CSV: {self.store.path(year, month).name} · Enter edits the highlighted row"
        )
        status.tooltip = (
            f"CSV: {self.store.path(year, month)}\n"
            f"Debit types: {self.types_files['debit']}\n"
            f"Credit types: {self.types_files['credit']}"
        )

    def action_reload(self):
        self.load_month()

    def saved(self, transaction: Transaction | None):
        if transaction:
            self.query_one("#year", Input).value = str(transaction.date.year)
            self.query_one("#month", Select).value = transaction.date.month
            self.load_month()
            self.notify("Transaction saved")
            self.query_one(DataTable).focus()

    @on(Button.Pressed, "#add")
    def action_add(self):
        try:
            year, month = self.selected_period()
            today = date.today()
            if (year, month) > (today.year, today.month):
                raise LedgerError(
                    "Select this month or an earlier month to add a transaction."
                )
            initial = (
                today
                if (year, month) == (today.year, today.month)
                else date(year, month, 1)
            )
        except (LedgerError, OSError, UnicodeError) as exc:
            self.notify(str(exc), severity="error", timeout=10)
            return
        self.push_screen(TransactionForm(self.types_files, initial), self.saved)

    @on(Button.Pressed, "#edit")
    def action_edit(self):
        table = self.query_one(DataTable)
        if not self.rows or table.cursor_row >= len(self.rows):
            self.notify("Load a month and highlight a transaction first.")
            return
        original = self.rows[table.cursor_row]
        self.push_screen(
            TransactionForm(self.types_files, original.date, original), self.saved
        )

    @on(DataTable.RowSelected)
    def row_selected(self):
        self.action_edit()

    def show_chart(self, yearly: bool):
        try:
            year, month = self.selected_period()
        except LedgerError as exc:
            self.notify(str(exc), severity="error")
            return
        self.push_screen(
            GraphScreen(year, None if yearly else month, self.store, self.currency)
        )

    @on(Button.Pressed, "#month-chart")
    def action_month_chart(self):
        self.show_chart(False)

    @on(Button.Pressed, "#year-chart")
    def action_year_chart(self):
        self.show_chart(True)


def main():
    parser = argparse.ArgumentParser(
        description="Expense tracker TUI. Run with uv run main."
    )
    parser.add_argument(
        "--data-dir", type=Path, default=ROOT / "data", help="Monthly CSV directory"
    )
    parser.add_argument(
        "--debit-types-file",
        type=Path,
        default=ROOT / "debit_types.txt",
        help="UTF-8 text file containing one debit type per line",
    )
    parser.add_argument(
        "--credit-types-file",
        type=Path,
        default=ROOT / "credit_types.txt",
        help="UTF-8 text file containing one credit type per line",
    )
    parser.add_argument(
        "--currency",
        default="",
        help="Display label, e.g. SGD (no currency conversion)",
    )
    args = parser.parse_args()
    try:
        app = ExpenseApp(
            Store(args.data_dir.expanduser().resolve()),
            args.debit_types_file.expanduser().resolve(),
            args.credit_types_file.expanduser().resolve(),
            args.currency,
        )
        app.run()
    except (OSError, LedgerError) as exc:
        parser.exit(1, f"expense-tracker: {exc}\n")


if __name__ == "__main__":
    main()
