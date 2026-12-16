from datetime import timezone as tz
from io import BytesIO

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt

from app.config import CRYSTAL_NAMES
from app.price_periods import SAMARA_TZ
from app.price_reporting import PRICE_FIELDS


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
