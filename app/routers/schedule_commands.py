from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.database import (
    add_price_schedule_rule,
    get_price_schedule,
    remove_price_schedule_rule,
    reset_price_schedule,
    set_price_schedule_mode,
)
from app.routers.schedule_ui import (
    format_schedule_interval,
    parse_schedule_interval,
    schedule_changed,
)
from app.routers.shared import is_admin

router = Router(name=__name__)


def _schedule_arguments(message: Message) -> list[str]:
    parts = (message.text or "").split()
    return parts[1:] if parts else []


@router.message(Command("schedule_show"))
async def cmd_schedule_show(message: Message) -> None:
    if not is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    schedule = await get_price_schedule()
    base = "09:00, 15:00, 21:00"
    custom_times = ", ".join(schedule["times"]) or "нет"
    intervals = ", ".join(format_schedule_interval(int(value)) for value in schedule["intervals"]) or "нет"
    active = "только пользовательское" if schedule["mode"] == "replace" else "базовое + пользовательское"
    await message.answer(
        f"🕒 <b>Расписание проверок (Самара)</b>\nРежим: {active}\nБаза: {base}\n"
        f"Дополнительные часы: {custom_times}\nИнтервалы: {intervals}",
        parse_mode="HTML",
    )


@router.message(Command("schedule_add_time"))
async def cmd_schedule_add_time(message: Message) -> None:
    if not is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    args = _schedule_arguments(message)
    if len(args) != 1:
        await message.answer("Формат: /schedule_add_time HH:MM")
        return
    import re

    value = args[0]
    match = re.fullmatch(r"([01][0-9]|2[0-3]):([0-5][0-9])", value)
    if match is None:
        await message.answer("Укажите время в формате HH:MM, например 12:30.")
        return
    value = f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"
    await add_price_schedule_rule("time", value)
    await schedule_changed()
    await message.answer(f"✅ Добавлен запуск в {value} (Самара).")


@router.message(Command("schedule_add_interval"))
async def cmd_schedule_add_interval(message: Message) -> None:
    if not is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    args = _schedule_arguments(message)
    minutes = parse_schedule_interval(args[0]) if len(args) == 1 else None
    if minutes is None:
        await message.answer("Формат: /schedule_add_interval 2h или 90m; минимум 1m.")
        return
    await add_price_schedule_rule("interval", minutes)
    await schedule_changed()
    await message.answer(f"✅ Добавлен запуск каждые {format_schedule_interval(minutes)} от полуночи (Самара).")


@router.message(Command("schedule_remove_time"))
async def cmd_schedule_remove_time(message: Message) -> None:
    if not is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    args = _schedule_arguments(message)
    import re

    if len(args) != 1 or re.fullmatch(r"([01][0-9]|2[0-3]):([0-5][0-9])", args[0]) is None:
        await message.answer("Формат: /schedule_remove_time HH:MM")
        return
    value = args[0]
    schedule = await get_price_schedule()
    if (
        schedule["mode"] == "replace"
        and len(schedule["times"]) == 1
        and not schedule["intervals"]
        and value in schedule["times"]
    ):
        await message.answer(
            "Нельзя удалить последнее правило в режиме замены. Сначала добавьте другое или верните расписание по умолчанию."
        )
        return
    if await remove_price_schedule_rule("time", value):
        await schedule_changed()
        await message.answer(f"✅ Дополнительный запуск {value} удалён.")
    else:
        await message.answer(f"Дополнительный запуск {value} не найден.")


@router.message(Command("schedule_remove_interval"))
async def cmd_schedule_remove_interval(message: Message) -> None:
    if not is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    args = _schedule_arguments(message)
    minutes = parse_schedule_interval(args[0]) if len(args) == 1 else None
    if minutes is None:
        await message.answer("Формат: /schedule_remove_interval 2h или 90m.")
        return
    schedule = await get_price_schedule()
    if (
        schedule["mode"] == "replace"
        and len(schedule["intervals"]) == 1
        and not schedule["times"]
        and minutes in schedule["intervals"]
    ):
        await message.answer(
            "Нельзя удалить последнее правило в режиме замены. Сначала добавьте другое или верните расписание по умолчанию."
        )
        return
    if await remove_price_schedule_rule("interval", minutes):
        await schedule_changed()
        await message.answer(f"✅ Интервал {format_schedule_interval(minutes)} удалён.")
    else:
        await message.answer("Такой интервал не найден.")


@router.message(Command("schedule_replace"))
async def cmd_schedule_replace(message: Message) -> None:
    if not is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    schedule = await get_price_schedule()
    if not schedule["times"] and not schedule["intervals"]:
        await message.answer("Сначала добавьте хотя бы одно время или интервал, затем включите замену.")
        return
    await set_price_schedule_mode("replace")
    await schedule_changed()
    await message.answer("✅ Включено пользовательское расписание. Базовые 09:00, 15:00 и 21:00 отключены.")


@router.message(Command("schedule_use_default"))
async def cmd_schedule_use_default(message: Message) -> None:
    if not is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    await reset_price_schedule()
    await schedule_changed()
    await message.answer("✅ Возвращено расписание по умолчанию: 09:00, 15:00 и 21:00 (Самара).")
