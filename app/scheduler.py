from datetime import datetime, timezone as tz
import json
import logging
from zoneinfo import ZoneInfo

from aiocron import crontab

from app.bot import bot
from app.database import ensure_notification_settings, get_all_notification_settings, get_last_price, save_price
from app.mines_api import mines_api
from app.price_reporting import calculate_deltas, format_price_lines, snapshot_to_dict


# Расписание: 0 минут, 9, 15 и 21 час. Часовой пояс: Самара (UTC+4).
@crontab("0 9,15,21 * * *", tz=ZoneInfo("Europe/Samara"))
async def check_prices_task() -> None:
    """Основная задача: проверяет цены, сравнивает с прошлыми и шлёт алерт."""
    logging.info("Плановая проверка цен началась")
    try:
        current_prices = await mines_api.get_crystal_prices()
        last_price = await get_last_price()
    
        deltas = calculate_deltas(current_prices, snapshot_to_dict(last_price))
        report_lines = format_price_lines(current_prices, deltas)
    
    # Форматируем текущее время для Самары
        samara_tz = ZoneInfo("Europe/Samara")
        current_time = datetime.now(tz.utc).astimezone(samara_tz).strftime("%d.%m.%Y %H:%M:%S")
    
    # Формируем сообщение
        msg = "📊 <b>Текущие цены на кристаллы:</b>\n" + "\n".join(report_lines)
    
    # Добавляем время проверки
        msg += f"\n\n <b>Время проверки:</b> {current_time} (Самара)"
    
        await save_price(current_prices)

        for subscriber in await get_all_notification_settings():
            selected = json.loads(subscriber.selected_crystals)
            should_notify = subscriber.notification_mode == "all"
            if subscriber.notification_mode == "special":
                should_notify = any(
                    deltas.get(color) is not None and deltas[color] > 0
                    for color in selected
                )
            if not should_notify:
                continue
            try:
                await bot.send_message(subscriber.user_id, msg, parse_mode="HTML")
            except Exception:
                logging.exception("Не удалось отправить уведомление пользователю %s", subscriber.user_id)

        logging.info("Плановая проверка цен завершена успешно")
    except Exception:
        logging.exception("Ошибка плановой проверки цен")
