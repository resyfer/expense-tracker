"""CSV storage and calendar arithmetic, independent of the terminal UI."""

from __future__ import annotations

import calendar
import csv
import json
import os
import re
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

LEGACY_FIELDS = ("id", "date", "amount", "type", "note")
FIELDS = ("id", "date", "amount", "direction", "type", "note")
DIRECTIONS = ("debit", "credit")
ZERO = Decimal("0.00")
CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("999999999999.99")


class LedgerError(ValueError):
    """Invalid input or damaged ledger data which must not be overwritten."""


def parse_amount(value: str) -> Decimal:
    value = value.strip()
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        raise LedgerError("Enter a valid amount, such as 12.50 (without commas).")
    try:
        amount = Decimal(value)
        if not amount.is_finite() or not ZERO < amount <= MAX_AMOUNT:
            raise LedgerError("Amount must be positive and at most 999999999999.99.")
        rounded = amount.quantize(CENT)
        if amount != rounded:
            raise LedgerError("Amount can have at most two decimal places.")
        return rounded
    except InvalidOperation as exc:
        raise LedgerError(
            "Enter a valid amount, such as 12.50 (without commas)."
        ) from exc


def validate_month(year: int, month: int) -> None:
    try:
        date(year, month, 1)
    except ValueError as exc:
        raise LedgerError(
            "Choose a year from 1 to 9999 and a month from 1 to 12."
        ) from exc


def validate_direction(direction: str) -> None:
    if direction not in DIRECTIONS:
        raise LedgerError("Direction must be debit or credit.")


@dataclass(frozen=True)
class Transaction:
    id: str
    date: date
    amount: Decimal
    type: str
    note: str = ""
    direction: str = "debit"

    @classmethod
    def create(
        cls,
        day: str,
        amount: str,
        kind: str,
        note: str = "",
        *,
        direction: str = "debit",
        transaction_id: str | None = None,
        today: date | None = None,
    ) -> Transaction:
        try:
            parsed = date.fromisoformat(day)
            if parsed.isoformat() != day:
                raise ValueError
        except ValueError as exc:
            raise LedgerError(
                "Date must be YYYY-MM-DD, for example 2026-10-31."
            ) from exc
        if parsed > (today or date.today()):
            raise LedgerError("A transaction date cannot be in the future.")
        validate_direction(direction)
        if not kind.strip() or "\n" in kind or "\r" in kind:
            raise LedgerError("Choose a transaction type (one line of text).")
        return cls(
            transaction_id or uuid4().hex,
            parsed,
            parse_amount(amount),
            kind,
            note,
            direction,
        )

    def row(self) -> dict[str, str]:
        return dict(
            zip(
                FIELDS,
                (
                    self.id,
                    self.date.isoformat(),
                    f"{self.amount:.2f}",
                    self.direction,
                    self.type,
                    self.note,
                ),
            )
        )


def read_types(path: Path) -> list[str]:
    """Keep order, ignoring blank lines and duplicate names; never change old rows."""
    return list(
        dict.fromkeys(
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    )


def elapsed_days(year: int, month: int, today: date | None = None) -> int:
    validate_month(year, month)
    today = today or date.today()
    if (year, month) > (today.year, today.month):
        return 0
    if (year, month) == (today.year, today.month):
        return today.day
    return calendar.monthrange(year, month)[1]


def month_summary(
    rows: list[Transaction],
    year: int,
    month: int,
    today: date | None = None,
    *,
    direction: str = "debit",
) -> tuple[Decimal, Decimal, int]:
    validate_direction(direction)
    days = elapsed_days(year, month, today)
    total = sum(
        (
            row.amount
            for row in rows
            if (row.date.year, row.date.month) == (year, month)
            and row.date.day <= days
            and row.direction == direction
        ),
        ZERO,
    )
    average = (total / days).quantize(CENT, rounding=ROUND_HALF_UP) if days else ZERO
    return total, average, days


def chart_series(
    rows: list[Transaction],
    year: int,
    month: int | None = None,
    today: date | None = None,
    *,
    direction: str = "debit",
) -> tuple[list[str], dict[str, list[Decimal]]]:
    validate_direction(direction)
    validate_month(year, month or 1)
    today = today or date.today()
    labels = (
        [str(day) for day in range(1, calendar.monthrange(year, month)[1] + 1)]
        if month
        else list(calendar.month_abbr)[1:]
    )
    series: dict[str, list[Decimal]] = {}
    for row in rows:
        if (
            row.date.year != year
            or (month and row.date.month != month)
            or row.date > today
            or row.direction != direction
        ):
            continue
        values = series.setdefault(row.type, [ZERO] * len(labels))
        index = row.date.day - 1 if month else row.date.month - 1
        values[index] += row.amount
    return labels, dict(sorted(series.items(), key=lambda item: item[0].casefold()))


class Store:
    """Serialized writes, atomic replacement, and recovery for cross-month edits.

    A write-ahead journal makes an interrupted edit recoverable even when the
    transaction's date changes the CSV it belongs in. Never silently skip bad CSV.
    """

    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def path(self, year: int, month: int) -> Path:
        validate_month(year, month)
        return self.directory / f"{year:04d}{month:02d}.csv"

    @contextmanager
    def _locked(self):
        with (self.directory / ".lock").open("a+b") as handle:
            if os.name == "nt":
                import msvcrt

                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                self._recover()
                yield
            finally:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    def _sync_directory(self):
        if os.name != "nt":
            fd = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def _atomic_text(self, path: Path, content: str):
        fd, temporary = tempfile.mkstemp(prefix=".write-", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            self._sync_directory()
        finally:
            Path(temporary).unlink(missing_ok=True)

    def _recover(self):
        journal = self.directory / ".pending-write.json"
        if not journal.exists():
            return
        try:
            pending = json.loads(journal.read_text(encoding="utf-8"))
            if not isinstance(pending, dict) or not pending:
                raise ValueError
            for name, content in pending.items():
                if (
                    len(name) != 10
                    or not name[:6].isascii()
                    or not name[:6].isdigit()
                    or name[6:] != ".csv"
                    or not isinstance(content, str)
                ):
                    raise ValueError
                validate_month(int(name[:4]), int(name[4:6]))
        except (ValueError, TypeError) as exc:
            raise LedgerError(
                f"Invalid recovery journal: {journal}. Keep it for recovery."
            ) from exc
        for name, content in pending.items():
            self._atomic_text(self.directory / name, content)
        journal.unlink()
        self._sync_directory()

    def _read(self, year: int, month: int) -> list[Transaction]:
        path = self.path(year, month)
        if not path.exists():
            return []
        try:
            with path.open(encoding="utf-8", newline="") as handle:
                reader = csv.DictReader(handle)
                if reader.fieldnames not in (list(FIELDS), list(LEGACY_FIELDS)):
                    raise LedgerError(f"Expected CSV columns: {', '.join(FIELDS)}.")
                rows = []
                ids = set()
                for line, item in enumerate(reader, 2):
                    if set(item) != set(reader.fieldnames) or any(
                        v is None for v in item.values()
                    ):
                        raise LedgerError(f"Wrong number of columns on row {line}.")
                    day = date.fromisoformat(item["date"])
                    if (day.year, day.month) != (year, month):
                        raise LedgerError(f"Row {line} belongs to another month.")
                    if not item["id"] or item["id"] in ids or not item["type"].strip():
                        raise LedgerError(
                            f"Missing or duplicate ID, or missing type on row {line}."
                        )
                    ids.add(item["id"])
                    direction = item.get("direction", "debit")
                    validate_direction(direction)
                    rows.append(
                        Transaction(
                            item["id"],
                            day,
                            parse_amount(item["amount"]),
                            item["type"],
                            item["note"],
                            direction,
                        )
                    )
        except (ValueError, csv.Error, UnicodeError) as exc:
            raise LedgerError(
                f"Cannot read {path.name}: {exc} No data was changed."
            ) from exc
        return sorted(rows, key=lambda row: (row.date, row.id), reverse=True)

    def month(self, year: int, month: int) -> list[Transaction]:
        with self._locked():
            return self._read(year, month)

    def year(self, year: int) -> list[Transaction]:
        with self._locked():
            rows = [row for month in range(1, 13) for row in self._read(year, month)]
            return sorted(rows, key=lambda row: (row.date, row.id), reverse=True)

    def save(self, transaction: Transaction, original: Transaction | None = None):
        import io

        # Validate even when the storage API is used without the TUI.
        transaction = Transaction.create(
            transaction.date.isoformat(),
            str(transaction.amount),
            transaction.type,
            transaction.note,
            direction=transaction.direction,
            transaction_id=transaction.id,
        )
        destination = (transaction.date.year, transaction.date.month)
        with self._locked():
            changes = {destination: self._read(*destination)}
            if original:
                source = (original.date.year, original.date.month)
                changes.setdefault(source, self._read(*source))
                actual = next(
                    (row for row in changes[source] if row.id == original.id), None
                )
                if actual != original or transaction.id != original.id:
                    raise LedgerError(
                        "This transaction changed elsewhere. Reload the month and try again."
                    )
                changes[source] = [
                    row for row in changes[source] if row.id != original.id
                ]
            if any(row.id == transaction.id for row in changes[destination]):
                raise LedgerError("A transaction with this ID already exists.")
            changes[destination].append(transaction)
            pending = {}
            for (year, month), rows in changes.items():
                output = io.StringIO(newline="")
                writer = csv.DictWriter(output, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows(
                    row.row()
                    for row in sorted(rows, key=lambda row: (row.date, row.id), reverse=True)
                )
                pending[self.path(year, month).name] = output.getvalue()
            self._atomic_text(
                self.directory / ".pending-write.json", json.dumps(pending)
            )
            self._recover()
