import asyncio
from datetime import date, datetime, time
from datetime import timezone as tz
from zoneinfo import ZoneInfo

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.config import CRYSTAL_NAMES
from app.database import (
    ensure_notification_settings,
    get_all_time_max_prices,
    get_history_start,
    get_last_price,
    get_max_prices,
    get_recent_prices,
    is_price_outdated,
    save_price,
)
from app.mines_api import mines_api
from app.price_periods import SAMARA_TZ, get_period_bounds
from app.price_reporting import calculate_deltas, format_price_lines, snapshot_to_dict

router = Router(name=__name__)


api_update_lock = asyncio.Lock()


MAX_PRICE_COMMANDS = {
    "max_today": ("today", "сегодня"),
    "max_week": ("week", "текущую неделю"),
    "max_month": ("month", "текущий месяц"),
    "max_yesterday": ("yesterday", "предыдущий день"),
    "max_prev_week": ("previous_week", "предыдущую неделю"),
    "max_prev_month": ("previous_month", "предыдущий месяц"),
}


async def _send_max_prices(message: Message, period: str, period_name: str) -> None:
    start, end = get_period_bounds(period)
    prices = await get_max_prices(start, end)
    if prices is None:
        await message.answer(f"📊 За период «{period_name}» сохранённых цен нет.")
        return

    report_lines = [
        f"💎 {CRYSTAL_NAMES.get(color, color.capitalize())}: {price}" for color, price in prices.items()
    ]
    await message.answer(
        f"📈 <b>Максимальные цены за {period_name}:</b>\n" + "\n".join(report_lines),
        parse_mode="HTML",
    )


def _register_max_price_handlers() -> None:
    for command, (period, period_name) in MAX_PRICE_COMMANDS.items():

        async def handler(message: Message, p=period, n=period_name) -> None:
            await _send_max_prices(message, p, n)

        router.message.register(handler, Command(command))


_register_max_price_handlers()


@router.message(Command("max_all_time"))
async def cmd_max_all_time(message: Message) -> None:
    history_start = await get_history_start()
    start = None
    if history_start:
        start = datetime.combine(date.fromisoformat(history_start), time.min, tzinfo=SAMARA_TZ)
    prices = await get_all_time_max_prices(start)
    if prices is None:
        await message.answer("📊 Сохранённых цен пока нет.")
        return

    report_lines = [
        f"💎 {CRYSTAL_NAMES.get(color, color.capitalize())}: {price}" for color, price in prices.items()
    ]
    await message.answer(
        "📈 <b>Максимальные цены за всё время:</b>\n" + "\n".join(report_lines),
        parse_mode="HTML",
    )


@router.message(Command("start"))
async def cmd_start(message: Message) -> None:
    """Простая команда для проверки работоспособности бота."""
    if message.from_user:
        await ensure_notification_settings(message.from_user.id)
    await message.answer("✅ Бот следит за ценами на кристаллы по расписанию (09:00, 15:00, 21:00).")


@router.message(Command("get_crystal_price"))
async def cmd_get_crystal_price(message: Message) -> None:
    """Получает актуальные цены на кристаллы (из БД или API)."""
    # Проверяем, нужно ли запрашивать API
    if await is_price_outdated():
        async with api_update_lock:
            if await is_price_outdated():
                await message.answer("⏳ Данные устарели, запрашиваю API...")
                previous_obj = await get_last_price()
                current_prices = await mines_api.get_crystal_prices()
                deltas = calculate_deltas(current_prices, snapshot_to_dict(previous_obj))
                await save_price(current_prices)
                last_update_time = datetime.now(tz.utc)
            else:
                recent_prices = await get_recent_prices(2)
                current_prices_obj = recent_prices[0]
                current_prices = snapshot_to_dict(current_prices_obj)
                deltas = calculate_deltas(
                    current_prices,
                    snapshot_to_dict(recent_prices[1]) if len(recent_prices) > 1 else None,
                )
                last_update_time = current_prices_obj.timestamp
    else:
        recent_prices = await get_recent_prices(2)
        current_prices_obj = recent_prices[0]
        current_prices = snapshot_to_dict(current_prices_obj)
        deltas = calculate_deltas(
            current_prices, snapshot_to_dict(recent_prices[1]) if len(recent_prices) > 1 else None
        )
        last_update_time = current_prices_obj.timestamp

    # Форматируем время в читаемый вид (UTC+4 для Самары)
    samara_tz = ZoneInfo("Europe/Samara")
    formatted_time = last_update_time.astimezone(samara_tz).strftime("%d.%m.%Y %H:%M:%S")

    # Формируем сообщение с русскими названиями
    report_lines = format_price_lines(current_prices, deltas)

    msg = "📊 <b>Текущие цены на кристаллы:</b>\n"
    msg += "\n".join(report_lines)
    msg += f"\n\n🕐 <b>Последнее обновление:</b> {formatted_time} (Самара)"

    await message.answer(msg, parse_mode="HTML")


@router.message(Command("get_history_start"))
async def cmd_get_history_start(message: Message) -> None:
    value = await get_history_start()
    if value is None:
        await message.answer("📅 Ограничение истории не установлено. Учитывается вся доступная история.")
    else:
        selected = date.fromisoformat(value)
        await message.answer(f"📅 История цен учитывается с {selected:%d.%m.%Y} 00:00 (Самара).")
