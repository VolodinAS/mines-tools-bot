import asyncio
import logging
from datetime import datetime
from datetime import timezone as tz

from aiogram import Dispatcher

from app.commands import register_bot_commands
from app.config import settings
from app.database import (
    ensure_notification_settings,
    init_db,
    is_price_outdated,
    save_price,
)
from app.mines_api import mines_api
from app.price_periods import SAMARA_TZ
from app.routers import (
    admin_commands,
    admin_settings,
    charts,
    prices,
    schedule,
    schedule_commands,
    schedule_input,
)
from app.routers import settings as settings_menu
from app.runtime import bot

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")


dp = Dispatcher()
dp.include_routers(
    schedule_commands.router,
    prices.router,
    charts.router,
    settings_menu.router,
    admin_commands.router,
    admin_settings.router,
    schedule.router,
    schedule_input.router,
)


@dp.startup()
async def notify_admin_bot_started() -> None:
    """Notify the administrator after polling startup has completed."""
    started_at = datetime.now(tz.utc).astimezone(SAMARA_TZ).strftime("%d.%m.%Y %H:%M:%S")
    try:
        await bot.send_message(
            settings.ADMIN_CHAT_ID,
            f"✅ Бот запущен и готов принимать команды.\n🕒 Время запуска: {started_at} (Самара).",
        )
    except Exception:
        logging.exception("Не удалось отправить администратору уведомление о запуске бота")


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
    await ensure_notification_settings(settings.ADMIN_USER_ID)
    await check_prices_on_startup()

    # Импортируем после инициализации БД и запускаем динамический async scheduler.
    from app.scheduler import schedule_loop

    asyncio.create_task(schedule_loop(), name="price-schedule-loop")

    await register_bot_commands()
    logging.info("Планировщик цен запущен (Europe/Samara)")
    logging.info("База данных инициализирована. Запуск бота...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
