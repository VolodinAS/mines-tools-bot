from datetime import timezone as tz
from io import BytesIO

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt

from app.config import CRYSTAL_NAMES
from app.price_periods import SAMARA_TZ
from app.price_reporting import PRICE_FIELDS

CHART_COLORS = {
    "green": "#2e9d50",
    "blue": "#2878b5",
    "red": "#d94141",
    "violet": "#8e44ad",
    "white": "#f5f5f5",
    "cyan": "#18b9c9",
}


def build_price_chart(snapshot_rows, color: str, period_name: str) -> BytesIO:
    """Build one PNG chart for a crystal and return it as an in-memory stream."""
    timestamps = []
    values = []
    for row in snapshot_rows:
        timestamp = row.timestamp
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=tz.utc)
        timestamps.append(timestamp.astimezone(SAMARA_TZ))
        values.append(getattr(row, color))

    figure, axis = plt.subplots(figsize=(10, 5), dpi=140)
    axis.plot(timestamps, values, marker="o", linewidth=2, color="#2878b5")
    axis.set_title(f"Динамика цены: {CRYSTAL_NAMES.get(color, color)}\n{period_name}")
    axis.set_xlabel("Время (Самара)")
    axis.set_ylabel("Цена")
    axis.grid(True, alpha=0.3)
    axis.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m %H:%M", tz=SAMARA_TZ))
    figure.autofmt_xdate()
    figure.tight_layout()

    output = BytesIO()
    figure.savefig(output, format="png")
    plt.close(figure)
    output.seek(0)
    return output


def build_all_price_charts(snapshot_rows, period_name: str) -> list[tuple[str, BytesIO]]:
    return [(color, build_price_chart(snapshot_rows, color, period_name)) for color in PRICE_FIELDS]


def build_combined_price_chart(snapshot_rows, period_name: str) -> BytesIO:
    """Build one 2x3 PNG containing the price chart for every crystal."""
    figure, axes = plt.subplots(2, 3, figsize=(15, 9), dpi=140, squeeze=False)
    figure.suptitle(f"Динамика цен на кристаллы — {period_name}", fontsize=16)

    timestamps = []
    for row in snapshot_rows:
        timestamp = row.timestamp
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=tz.utc)
        timestamps.append(timestamp.astimezone(SAMARA_TZ))

    for axis, color in zip(axes.flat, PRICE_FIELDS):
        values = [getattr(row, color) for row in snapshot_rows]
        line_color = CHART_COLORS[color]
        edge_color = "#333333" if color == "white" else line_color
        axis.set_facecolor("#eeeeee" if color == "white" else "white")
        axis.plot(
            timestamps,
            values,
            marker="o",
            linewidth=2,
            color=line_color,
            markeredgecolor=edge_color,
        )
        axis.set_title(CRYSTAL_NAMES.get(color, color.capitalize()))
        axis.set_ylabel("Цена")
        axis.grid(True, alpha=0.3)
        axis.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m %H:%M", tz=SAMARA_TZ))
        axis.tick_params(axis="x", labelrotation=35)

    figure.tight_layout(rect=(0, 0, 1, 0.96))
    output = BytesIO()
    figure.savefig(output, format="png", facecolor="white")
    plt.close(figure)
    output.seek(0)
    return output
