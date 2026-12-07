# Expense tracker

A vibecoded Python terminal app for recording debits and credits, editing history, and seeing
cash flow by transaction type. Dependencies are managed by **uv** in `pyproject.toml`, with
resolved versions recorded in `uv.lock`. There is no requirements file.

## Run

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run:

```sh
uv run main
```

uv creates a local `.venv` and installs the declared dependencies if needed. Python 3.11 or
later is supported. Run in an interactive terminal; 100 columns by 35 rows is
comfortable. Forms and charts scroll in smaller windows.

Optional settings:

```sh
uv run main --currency SGD
uv run main --data-dir ~/expenses \
  --debit-types-file ~/debit_types.txt --credit-types-file ~/credit_types.txt
uv run main --help
```

The currency option only labels amounts. Use one currency throughout a data
directory. The default data and types paths are relative to the script, so
starting it from another directory still opens the same history.

## Transactions

Choose the year and month, then **View month** to browse that month's transactions.
Use arrow keys to highlight a row and **Enter** or **E** to edit it. **A** opens a
new transaction. **Tab** and **Shift+Tab** move between controls; **Space** opens
a type or month selector. **Ctrl+S** saves a form; **Esc** cancels it.

Each transaction has a date (`YYYY-MM-DD`), debit/credit direction, amount (up to
two decimal places), type, and optional multiline note. Enter the amount as a
positive magnitude: **debit is money out**, and **credit is money in**. The
direction determines its effect on the net balance. Transactions must be dated today or
earlier. An edit that changes the month moves the transaction to the matching CSV
and displays that month. Dates and calendar calculations use the local system's
date.

Edit `debit_types.txt` and `credit_types.txt` in any text editor, with **one type
per line**. Blank lines and duplicate names are ignored. The form loads the file
for its selected direction, including when you switch direction. Names are case
sensitive. If one file is missing or empty, you can still use the other direction.
The affected direction needs a listed type before you can add a transaction;
existing transactions can still be edited while keeping their saved type.

Types are saved as text in each transaction. Removing or renaming a type in the
text file does not change history. When editing an old transaction, its original
type remains available for its original direction, or you can choose a current
type. Switching direction clears the selection and loads the other list, so you
must choose a type appropriate for that direction. Historical types remain
separate categories in charts.

## Daily average

Select a year/month and **View month**. The dashboard shows separate debit and
credit totals, net change (**credits minus debits**), and daily averages for both.
The monthly chart shows the total and average for its selected direction.

- **Completed month:** total divided by all calendar days, including zero-spend
  days. February in a leap year uses 29 days.
- **Current month:** total through today divided by the day of the month,
  including today and zero-spend days.
- **Future month:** no elapsed days; the summary shows `N/A`.

For example, spending 100.00 through the 10th gives a daily average of 10.00.
Money uses decimal arithmetic; averages round to two decimal places, half up.

## Charts

Choose a year/month with the controls, then select:

- **Month chart / M:** one vertical stacked bar per calendar day of that month.
- **Year chart / Y:** one vertical stacked bar per month of that year.

Use the selector inside the chart to switch between **Debits** and **Credits**.
Each color represents a transaction type from that direction. All calendar slots are shown, even
when no transaction was recorded. In the current month, days after today are empty.
Future entries manually placed in a CSV are excluded from charts and averages.
The legend gives exact type totals. Terminal bars are rounded to cell height,
so very small segments may only be visible in the PNG.

Opening a chart generates a temporary PNG and displays a terminal chart of the
same data. **Open PNG / O** displays the image in the system's default image
viewer (requires a desktop and `xdg-open` on Linux). The terminal chart also works
over SSH without a desktop. Keep the chart screen open while viewing the PNG;
**Back / Esc** removes the temporary image. Normal app shutdown also cleans it up.

**R** reloads the selected month; **Q** quits from the main screen. Buttons also
work with the mouse.

## Storage and recovery

History is UTF-8 CSV, one file per month:

```text
data/
  202610.csv
  202611.csv
debit_types.txt
credit_types.txt
```

CSV columns are `id,date,amount,direction,type,note`, with `direction` saved as
`debit` or `credit`. Older CSVs without `direction` remain readable: their
transactions are treated as debits. A month gains the new column when you next
save a transaction in that month. The old `transaction_types.txt` has been renamed
to `debit_types.txt`; use the new filenames for type changes.

IDs are generated once and kept during
edits. Notes containing commas, quotes, or newlines are CSV-escaped. Files are
created only when saving a transaction. Moving the last transaction out of a
month leaves a CSV with just the header. `data/` is excluded from Git.

Writes use a process lock and atomic file replacement. A short-lived
`.pending-write.json` journal lets the app finish an interrupted save or
cross-month move on the next read. Do not delete that file if a write failed.
Malformed CSV files produce an error and are not silently replaced or skipped.
Conflicting edits from another instance are rejected so you can reload first.
The app does not delete transactions. Back up your data directory regularly.

## Tests

```sh
uv run python -m unittest discover -s tests -v
uv run ruff check expense_tracker.py ledger.py charts.py tests
```

Tests cover CSV round trips, cross-month edits and interrupted-write recovery,
type preservation, conflicting edits, validation, leap years, daily averages,
calendar chart aggregation, PNG creation/cleanup, debit/credit isolation, legacy
CSV compatibility, direction changes, and keyboard-driven TUI flows.
