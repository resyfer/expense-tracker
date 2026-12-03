"""Readable terminal bars and a temporary high-resolution PNG of the same data."""

from decimal import Decimal
from pathlib import Path

from rich.text import Text

COLORS = (
    "#56c8a0",
    "#68a9ef",
    "#e9ba68",
    "#b49aef",
    "#ed8399",
    "#69c9da",
    "#bdcf71",
    "#eb9c67",
    "#a3acbd",
    "#c889b5",
    "#75ac8d",
    "#929ae6",
)


def terminal_chart(
    labels: list[str],
    series: dict[str, list[Decimal]],
    *,
    monthly: bool,
    currency: str = "",
) -> Text:
    height = 14
    slot = 2 if monthly else 5
    totals = [
        sum((values[i] for values in series.values()), Decimal(0))
        for i in range(len(labels))
    ]
    peak = max(totals, default=Decimal(0))
    scale = peak or Decimal(1)
    result = Text()
    result.append(f"Amount {currency}\n", style="bold")
    for level in range(height, 0, -1):
        threshold = scale * Decimal(level - 0.5) / height
        tick = (
            f"{scale * level / height:,.0f}" if level in (height, height // 2) else ""
        )
        result.append(f"{tick:>9} │", style="#8292a5")
        for i in range(len(labels)):
            bottom = Decimal(0)
            color = None
            for n, values in enumerate(series.values()):
                top = bottom + values[i]
                if bottom < threshold <= top:
                    color = COLORS[n % len(COLORS)]
                    break
                bottom = top
            result.append(
                "█" * (slot - 1) if color else " " * (slot - 1), style=color or ""
            )
            result.append(" ")
        result.append("\n")
    result.append("        0 └" + "─" * (len(labels) * slot) + "\n", style="#8292a5")
    result.append("           ")
    for label in labels:
        result.append(f"{label:^{slot}}", style="#c5d1de")
    result.append("\n\n")
    if not series:
        result.append("No transactions in this view.\n", style="dim")
    else:
        for n, (kind, values) in enumerate(series.items()):
            result.append("  ■ ", style=COLORS[n % len(COLORS)])
            result.append(f"{kind}: {sum(values):,.2f} {currency}\n")
    result.append(
        "\nBars are scaled to terminal cells. The PNG has full detail.", style="dim"
    )
    return result


def save_png(
    path: Path,
    title: str,
    labels: list[str],
    series: dict[str, list[Decimal]],
    currency: str = "",
) -> None:
    # No GUI backend is required; the TUI remains usable over SSH.
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.ticker import MaxNLocator

    figure = Figure(figsize=(13, 6.5), layout="constrained", facecolor="#111b29")
    FigureCanvasAgg(figure)
    axis = figure.add_subplot(facecolor="#111b29")
    bottom = [0.0] * len(labels)
    positions = list(range(len(labels)))
    for n, (kind, values) in enumerate(series.items()):
        heights = [float(value) for value in values]
        axis.bar(
            positions,
            heights,
            bottom=bottom,
            label=kind,
            width=0.72,
            color=COLORS[n % len(COLORS)],
        )
        bottom = [a + b for a, b in zip(bottom, heights)]
    axis.set_xticks(positions, labels)
    axis.set_xlim(-0.7, len(labels) - 0.3)
    axis.set_ylim(bottom=0, top=max(bottom, default=0) * 1.12 or 1)
    axis.set_title(title, color="#e7edf5", fontsize=17, loc="left", pad=20)
    axis.set_ylabel(f"Amount ({currency})" if currency else "Amount", color="#b4c1d1")
    axis.tick_params(colors="#b4c1d1")
    axis.yaxis.set_major_locator(MaxNLocator(nbins=6))
    axis.set_axisbelow(True)
    axis.grid(axis="y", color="#2b3b4e", linewidth=0.6)
    for spine in axis.spines.values():
        spine.set_color("#344457")
    if series:
        axis.legend(
            loc="upper left",
            bbox_to_anchor=(1.01, 1),
            frameon=False,
            labelcolor="#d9e3ed",
            fontsize=9,
        )
    else:
        axis.text(
            0.5,
            0.5,
            "No transactions in this view",
            transform=axis.transAxes,
            ha="center",
            color="#b4c1d1",
            fontsize=14,
        )
    figure.savefig(path, dpi=160)
    figure.clear()
