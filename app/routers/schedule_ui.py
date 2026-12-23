from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def parse_schedule_interval(value: str) -> int | None:
    import re

    match = re.fullmatch(r"([1-9][0-9]*)([hm])", value.strip().lower())
    if match is None:
        return None
    amount = int(match.group(1))
    minutes = amount * (60 if match.group(2) == "h" else 1)
    return minutes if minutes >= 1 else None


def format_schedule_interval(minutes: int) -> str:
    return f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes}m"


def schedule_draft_text(mode: str, times: list[str], intervals: list[int]) -> str:
    mode_label = "Только пользовательское расписание" if mode == "replace" else "Стандартное + пользовательское"
    time_label = ", ".join(times) or "нет"
    interval_label = ", ".join(format_schedule_interval(value) for value in intervals) or "нет"
    return (
        "📅 <b>Настройка расписания</b>\n"
        f"Режим: {mode_label}\n"
        f"Стандартные часы: {'отключены' if mode == 'replace' else 'включены (09:00, 15:00, 21:00)'}\n"
        f"Дополнительные времена: {time_label}\n"
        f"Интервалы: {interval_label}\n\n"
        "Интервал отсчитывается от 00:00 по Самаре. Если два правила совпали, опрос будет один раз.\n\n"
        "Выберите действие. Изменения вступят в силу после сохранения."
    )


def schedule_draft_keyboard(mode: str, times: list[str], intervals: list[int]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Добавить время", callback_data="schedule_wizard:add_time")],
            [InlineKeyboardButton(text="➕ Добавить интервал", callback_data="schedule_wizard:add_interval")],
            [InlineKeyboardButton(text="➖ Удалить время", callback_data="schedule_wizard:remove_time")],
            [InlineKeyboardButton(text="➖ Удалить интервал", callback_data="schedule_wizard:remove_interval")],
            [InlineKeyboardButton(text="✅ Сохранить расписание", callback_data="schedule_wizard:save")],
            [InlineKeyboardButton(text="✖️ Отмена", callback_data="schedule_wizard:cancel")],
        ]
    )


async def show_schedule_draft(target, state: FSMContext) -> None:
    data = await state.get_data()
    await target.edit_text(
        schedule_draft_text(data["mode"], data["times"], data["intervals"]),
        reply_markup=schedule_draft_keyboard(data["mode"], data["times"], data["intervals"]),
        parse_mode="HTML",
    )


async def schedule_changed() -> None:
    from app.scheduler import notify_schedule_changed

    notify_schedule_changed()
