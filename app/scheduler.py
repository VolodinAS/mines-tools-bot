import asyncio
import json
import logging
from datetime import datetime, time, timedelta
from datetime import timezone as tz
from zoneinfo import ZoneInfo

from app.database import (
    get_all_notification_settings,
    get_last_price,
    get_price_schedule,
    save_price,
)
from app.mines_api import mines_api
from app.price_reporting import calculate_deltas, format_price_lines, snapshot_to_dict
from app.retries import fetch_with_retries, send_notification
from app.runtime import bot

SAMARA_TZ = ZoneInfo("Europe/Samara")
DEFAULT_SCHEDULE_TIMES = ("09:00", "15:00", "21:00")
schedule_changed = asyncio.Event()
price_check_lock = asyncio.Lock()


def notify_schedule_changed() -> None:
    schedule_changed.set()


def get_next_run(now: datetime, schedule: dict[str, object]) -> datetime:
    """Calculate the next schedule occurrence in Europe/Samara."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=SAMARA_TZ)
    else:
        now = now.astimezone(SAMARA_TZ)

    mode = schedule.get("mode", "default")
    times = set(schedule.get("times", []))
    intervals = set(schedule.get("intervals", []))
    if mode == "default":
        times.update(DEFAULT_SCHEDULE_TIMES)

    candidates: list[datetime] = []
    for day_offset in range(2):
        day = now.date() + timedelta(days=day_offset)
        for value in times:
            hour, minute = map(int, str(value).split(":"))
            candidate = datetime.combine(day, time(hour, minute), tzinfo=SAMARA_TZ)
            if candidate > now:
                candidates.append(candidate)
        for interval in intervals:
            interval_minutes = int(interval)
            day_start = datetime.combine(day, time.min, tzinfo=SAMARA_TZ)
            start_minute = 0
            if day_offset == 0:
                elapsed = now.hour * 60 + now.minute
                start_minute = (elapsed // interval_minutes + 1) * interval_minutes
            minute_of_day = start_minute
            while minute_of_day < 1440:
                candidate = day_start + timedelta(minutes=minute_of_day)
                if candidate > now:
                    candidates.append(candidate)
                minute_of_day += interval_minutes
    if not candidates:
        return (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    return min(candidates)


async def check_prices_task() -> None:
    async with price_check_lock:
        await _check_prices_task()


async def _check_prices_task() -> None:
    """Основная задача: проверяет цены, сравнивает с прошлыми и шлёт алерт."""
    logging.info("Плановая проверка цен началась")
    try:
        current_prices = await fetch_with_retries(mines_api.get_crystal_prices)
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

        async def notify(subscriber):
            selected = json.loads(subscriber.selected_crystals)
            should_notify = subscriber.notification_mode == "all"
            if subscriber.notification_mode == "special":
                should_notify = any(deltas.get(color) is not None and deltas[color] > 0 for color in selected)
            if not should_notify:
                return
            try:
                await send_notification(bot.send_message, subscriber.user_id, msg)
            except Exception:
                logging.exception("Не удалось отправить уведомление пользователю %s", subscriber.user_id)

        await asyncio.gather(*(notify(subscriber) for subscriber in await get_all_notification_settings()))
        logging.info("Плановая проверка цен завершена успешно")
    except Exception:
        logging.exception("Ошибка плановой проверки цен")


async def schedule_loop() -> None:
    """Run checks at the next configured Samara schedule occurrence."""
    while True:
        try:
            schedule = await get_price_schedule()
            now = datetime.now(SAMARA_TZ)
            next_run = get_next_run(now, schedule)
            delay = max(0.0, (next_run - now).total_seconds())
            logging.info("Следующая плановая проверка цен: %s (Самара)", next_run.strftime("%d.%m.%Y %H:%M"))
            try:
                await asyncio.wait_for(schedule_changed.wait(), timeout=delay)
                schedule_changed.clear()
                continue
            except asyncio.TimeoutError:
                pass
            await check_prices_task()
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.exception("Ошибка цикла расписания цен")
            await asyncio.sleep(30)
