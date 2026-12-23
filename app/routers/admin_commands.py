from datetime import date, datetime

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.database import (
    reset_history_start,
    set_history_start,
    set_price_cache_ttl_seconds,
)
from app.price_periods import SAMARA_TZ
from app.routers.shared import is_admin

router = Router(name=__name__)


@router.message(Command("set_history_start"))
async def cmd_set_history_start(message: Message) -> None:
    if not is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Формат: /set_history_start YYYY-MM-DD")
        return
    try:
        selected = date.fromisoformat(parts[1].strip())
    except ValueError:
        await message.answer("Некорректная дата. Используйте формат YYYY-MM-DD.")
        return
    if selected > datetime.now(SAMARA_TZ).date():
        await message.answer("Дата начала истории не может быть в будущем.")
        return

    await set_history_start(selected.isoformat())
    await message.answer(f"✅ История цен теперь учитывается с {selected:%d.%m.%Y} (Самара).")


@router.message(Command("set_cache_ttl"))
async def cmd_set_cache_ttl(message: Message) -> None:
    if not is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Формат: /set_cache_ttl <число и единица: 5h, 3m, 2s; 0 — отключить кеш>")
        return

    value = parts[1].strip().lower()
    if value == "0":
        ttl_seconds = 0
    else:
        import re

        match = re.fullmatch(r"([1-9][0-9]*)([hms])", value)
        if match is None:
            await message.answer("Некорректный формат. Примеры: 5h, 3m, 2s; используйте минимум 1m или 0.")
            return
        amount = int(match.group(1))
        unit_seconds = {"h": 3600, "m": 60, "s": 1}[match.group(2)]
        ttl_seconds = amount * unit_seconds
        if ttl_seconds < 60:
            await message.answer("Минимальный срок кеша — 1m. Для отключения кеша укажите 0.")
            return

    await set_price_cache_ttl_seconds(ttl_seconds)
    if ttl_seconds == 0:
        await message.answer(
            "✅ Кеширование отключено. Цены будут запрашиваться заново при каждом запросе и запуске."
        )
    else:
        await message.answer(f"✅ Срок актуальности кеша установлен: {value}.")


@router.message(Command("reset_history_start"))
async def cmd_reset_history_start(message: Message) -> None:
    if not is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return

    await reset_history_start()
    await message.answer("✅ Ограничение сброшено. Теперь учитывается вся доступная история.")
