from datetime import date, datetime, time
from datetime import timezone as tz

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, Message

from app.database import get_history_start, get_price_history
from app.price_charts import build_combined_price_chart
from app.price_periods import SAMARA_TZ, get_period_bounds

router = Router(name=__name__)


CHART_COMMANDS = {
    "chart_today": ("today", "сегодня"),
    "chart_week": ("week", "текущую неделю"),
    "chart_month": ("month", "текущий месяц"),
    "chart_yesterday": ("yesterday", "предыдущий день"),
    "chart_prev_week": ("previous_week", "предыдущую неделю"),
    "chart_prev_month": ("previous_month", "предыдущий месяц"),
}


async def _send_price_charts(message: Message, period: str | None, period_name: str) -> None:
    if period is None:
        history_start = await get_history_start()
        start = None
        if history_start:
            start = datetime.combine(date.fromisoformat(history_start), time.min, tzinfo=SAMARA_TZ)
        end = datetime.now(tz.utc)
    else:
        start, end = get_period_bounds(period)
    rows = await get_price_history(start, end)
    if not rows:
        await message.answer(f"📊 За период «{period_name}» сохранённых цен нет.")
        return

    chart = build_combined_price_chart(rows, period_name)
    await message.answer_photo(
        BufferedInputFile(chart.getvalue(), filename="crystal_prices.png"),
        caption=f"📈 Динамика цен — {period_name}",
    )


def _register_chart_handlers() -> None:
    for command, (period, period_name) in CHART_COMMANDS.items():

        async def handler(message: Message, p=period, n=period_name) -> None:
            await _send_price_charts(message, p, n)

        router.message.register(handler, Command(command))


_register_chart_handlers()


@router.message(Command("chart_all_time"))
async def cmd_chart_all_time(message: Message) -> None:
    await _send_price_charts(message, None, "всё время")
