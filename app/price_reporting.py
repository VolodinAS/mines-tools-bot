from collections.abc import Mapping

from app.config import CRYSTAL_NAMES


PRICE_FIELDS = ("green", "blue", "red", "violet", "white", "cyan")


def snapshot_to_dict(snapshot) -> dict[str, int] | None:
    if snapshot is None:
        return None
    return {field: int(getattr(snapshot, field)) for field in PRICE_FIELDS}


def calculate_deltas(
    current: Mapping[str, int], previous: Mapping[str, int] | None
) -> dict[str, int | None]:
    if previous is None:
        return {field: None for field in PRICE_FIELDS}
    return {field: int(current[field]) - int(previous[field]) for field in PRICE_FIELDS}


def format_price_lines(
    prices: Mapping[str, int], deltas: Mapping[str, int | None] | None = None
) -> list[str]:
    lines = []
    for color in PRICE_FIELDS:
        line = f"💎 {CRYSTAL_NAMES.get(color, color.capitalize())}: {prices[color]}"
        if deltas is not None:
            delta = deltas[color]
            line += " (нет предыдущих данных)" if delta is None else f" ({delta:+d})"
        lines.append(line)
    return lines
