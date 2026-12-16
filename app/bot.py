import asyncio
import logging
from datetime import datetime, timezone as tz
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher
from aiogram.filters import Command
from aiogram.types import BotCommand, Message

from app.config import CRYSTAL_NAMES, settings
from app.database import (
    get_all_time_max_prices,
    get_last_price,
    get_max_prices,
    init_db,
    is_price_outdated,
    save_price,
)
from app.mines_api import mines_api
from app.price_periods import get_period_bounds


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)

bot = Bot(token=settings.BOT_TOKEN)
dp = Dispatcher()

MAX_PRICE_COMMANDS = {
    "max_today": ("today", "сегодня"),
    "max_week": ("week", "текущую неделю"),
    "max_month": ("month", "текущий месяц"),
    "max_yesterday": ("yesterday", "предыдущий день"),
    "max_prev_week": ("previous_week", "предыдущую неделю"),
    "max_prev_month": ("previous_month", "предыдущий месяц"),
}

BOT_COMMANDS = [
    BotCommand(command="start", description="Проверить состояние бота"),
    BotCommand(command="get_crystal_price", description="Получить текущие цены"),
    BotCommand(command="max_today", description="Максимальные цены за сегодня"),
    BotCommand(command="max_week", description="Максимальные цены за текущую неделю"),
    BotCommand(command="max_month", description="Максимальные цены за текущий месяц"),
    BotCommand(command="max_yesterday", description="Максимальные цены за предыдущий день"),
    BotCommand(command="max_prev_week", description="Максимальные цены за предыдущую неделю"),
    BotCommand(command="max_prev_month", description="Максимальные цены за предыдущий месяц"),
    BotCommand(command="max_all_time", description="Максимальные цены за всё время"),
]


async def _send_max_prices(message: Message, period: str, period_name: str) -> None:
    if message.chat.id != settings.ADMIN_CHAT_ID:
        await message.answer("⛔ Доступ запрещён.")
        return

    start, end = get_period_bounds(period)
    prices = await get_max_prices(start, end)
    if prices is None:
        await message.answer(f"📊 За период «{period_name}» сохранённых цен нет.")
        return

    report_lines = [
        f"💎 {CRYSTAL_NAMES.get(color, color.capitalize())}: {price}"
        for color, price in prices.items()
    ]
    await message.answer(
        f"📈 <b>Максимальные цены за {period_name}:</b>\n" + "\n".join(report_lines),
        parse_mode="HTML",
    )


def _register_max_price_handlers() -> None:
    for command, (period, period_name) in MAX_PRICE_COMMANDS.items():
        async def handler(message: Message, p=period, n=period_name) -> None:
            await _send_max_prices(message, p, n)

        dp.message.register(handler, Command(command))


_register_max_price_handlers()


@dp.message(Command("max_all_time"))
async def cmd_max_all_time(message: Message) -> None:
    if message.chat.id != settings.ADMIN_CHAT_ID:
        await message.answer("⛔ Доступ запрещён.")
        return

    prices = await get_all_time_max_prices()
    if prices is None:
        await message.answer("📊 Сохранённых цен пока нет.")
        return

    report_lines = [
        f"💎 {CRYSTAL_NAMES.get(color, color.capitalize())}: {price}"
        for color, price in prices.items()
    ]
    await message.answer(
        "📈 <b>Максимальные цены за всё время:</b>\n" + "\n".join(report_lines),
        parse_mode="HTML",
    )


@dp.message(Command("start"))
async def cmd_start(message: Message) -> None:
    """Простая команда для проверки работоспособности бота."""
    if message.chat.id == settings.ADMIN_CHAT_ID:
        await message.answer(
            "✅ Бот запущен и следит за ценами на кристаллы по расписанию (09:00, 15:00, 21:00)."
        )
    else:
        await message.answer("⛔ Доступ запрещён.")


@dp.message(Command("get_crystal_price"))
async def cmd_get_crystal_price(message: Message) -> None:
    """Получает актуальные цены на кристаллы (из БД или API)."""
    if message.chat.id != settings.ADMIN_CHAT_ID:
        await message.answer(" Доступ запрещён.")
        return
    
    # Проверяем, нужно ли запрашивать API
    if await is_price_outdated():
        await message.answer("⏳ Данные устарели, запрашиваю API...")
        current_prices = await mines_api.get_crystal_prices()
        await save_price(current_prices)
        last_update_time = datetime.now(tz.utc)
    else:
        current_prices_obj = await get_last_price()
        current_prices = {
            "green": current_prices_obj.green,
            "blue": current_prices_obj.blue,
            "red": current_prices_obj.red,
            "violet": current_prices_obj.violet,
            "white": current_prices_obj.white,
            "cyan": current_prices_obj.cyan,
        }
        last_update_time = current_prices_obj.timestamp
    
    # Форматируем время в читаемый вид (UTC+4 для Самары)
    samara_tz = ZoneInfo("Europe/Samara")
    formatted_time = last_update_time.astimezone(samara_tz).strftime("%d.%m.%Y %H:%M:%S")
    
    # Формируем сообщение с русскими названиями
    report_lines = []
    for color, price in current_prices.items():
        russian_name = CRYSTAL_NAMES.get(color, color.capitalize())
        report_lines.append(f"💎 {russian_name}: {price}")
    
    msg = f"📊 <b>Текущие цены на кристаллы:</b>\n"
    msg += "\n".join(report_lines)
    msg += f"\n\n🕐 <b>Последнее обновление:</b> {formatted_time} (Самара)"
    
    await message.answer(msg, parse_mode="HTML")


async def check_prices_on_startup() -> None:
    """Проверяет цены при запуске бота, если данные устарели."""
    logging.info("Проверка актуальности данных о ценах при запуске...")
    if await is_price_outdated():
        logging.info("Данные устарели, запрашиваю API...")
        current_prices = await mines_api.get_crystal_prices()
        await save_price(current_prices)
        logging.info("Цены успешно обновлены и сохранены в БД.")
    else:
        logging.info("Данные актуальны, запрос к API не требуется.")


async def main() -> None:
    """Инициализация БД, проверка цен и запуск polling."""
    await init_db()
    await check_prices_on_startup()

    # Импортируем планировщик после создания bot/dispatcher и внутри работающего
    # event loop. Декоратор aiocron при импорте регистрирует задачу расписания;
    # без этого app.scheduler никогда не загружался и автоматических проверок не было.
    import app.scheduler  # noqa: F401

    await bot.set_my_commands(BOT_COMMANDS)
    logging.info("Список команд Telegram зарегистрирован")
    logging.info("Планировщик цен запущен: 09:00, 15:00, 21:00 (Europe/Samara)")
    logging.info("База данных инициализирована. Запуск бота...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
