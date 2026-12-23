from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)

from app.config import settings
from app.database import get_price_schedule, reset_price_schedule, save_price_schedule
from app.routers.schedule_ui import (
    format_schedule_interval,
    schedule_changed,
    show_schedule_draft,
)

router = Router(name=__name__)


async def _expired_draft(query: CallbackQuery, state: FSMContext) -> bool:
    action = query.data or ""
    if not action.startswith("schedule_wizard:") or action in {
        "schedule_wizard:start", "schedule_wizard:default"
    }:
        return False
    data = await state.get_data()
    return (
        query.message is None
        or data.get("ui_message_id") != query.message.message_id
        or not {"mode", "times", "intervals"}.issubset(data)
    )


@router.callback_query(_expired_draft)
async def expired_schedule(query: CallbackQuery) -> None:
    await query.answer("Черновик устарел. Откройте настройки заново.", show_alert=True)


@router.callback_query(lambda query: query.data == "settings:schedule")
async def callback_schedule_settings(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await state.clear()
    await query.answer()
    schedule = await get_price_schedule()
    mode = "только пользовательское" if schedule["mode"] == "replace" else "базовое + пользовательское"
    times = ", ".join(schedule["times"]) or "нет"
    intervals = ", ".join(format_schedule_interval(int(item)) for item in schedule["intervals"]) or "нет"
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🧭 Настроить расписание", callback_data="schedule_wizard:start")],
            [
                InlineKeyboardButton(
                    text="🔄 Вернуть расписание по умолчанию", callback_data="schedule_wizard:default"
                )
            ],
            [InlineKeyboardButton(text="↩️ Назад", callback_data="settings:bot_admin")],
        ]
    )
    await query.message.edit_text(
        "📅 <b>Расписание опроса (Самара)</b>\n"
        f"Режим: {mode}\n"
        f"Стандартные часы: {'отключены' if schedule['mode'] == 'replace' else 'включены: 09:00, 15:00, 21:00'}\n"
        f"Дополнительные времена: {times}\nИнтервалы: {intervals}\n\n"
        "Интервал отсчитывается от 00:00. Например, 1h означает каждый час ровно в начале часа. "
        "Совпадающие правила дают один опрос, не два.",
        reply_markup=keyboard,
        parse_mode="HTML",
    )


@router.callback_query(lambda query: query.data == "schedule_wizard:start")
async def callback_schedule_wizard_start(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    schedule = await get_price_schedule()
    await state.clear()
    await state.update_data(
        mode=schedule["mode"],
        times=list(schedule["times"]),
        intervals=list(schedule["intervals"]),
        ui_message_id=query.message.message_id,
    )
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ Оставить базовые и добавить", callback_data="schedule_wizard:mode:default"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔁 Полностью заменить базовые", callback_data="schedule_wizard:mode:replace"
                )
            ],
            [InlineKeyboardButton(text="✖️ Отмена", callback_data="schedule_wizard:cancel")],
        ]
    )
    await query.message.edit_text(
        "🧭 <b>Шаг 1 из 2 — режим</b>\n\n"
        "Выберите, оставить ли стандартные 09:00, 15:00 и 21:00 вместе с вашими правилами, "
        "или полностью перейти на пользовательское расписание.",
        reply_markup=keyboard,
        parse_mode="HTML",
    )


@router.callback_query(lambda query: query.data and query.data.startswith("schedule_wizard:mode:"))
async def callback_schedule_wizard_mode(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    mode = query.data.rsplit(":", 1)[1]
    await state.update_data(mode=mode)
    await query.answer()
    await show_schedule_draft(query.message, state)


@router.callback_query(lambda query: query.data == "schedule_wizard:remove_time")
async def callback_schedule_wizard_remove_time(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    data = await state.get_data()
    rows = [
        [InlineKeyboardButton(text=f"🗑 {value}", callback_data=f"schedule_wizard:drop_time:{value}")]
        for value in data["times"]
    ]
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="schedule_wizard:back_draft")])
    await query.message.edit_text(
        "Выберите дополнительное время для удаления (формат HH:MM, например 12:30):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(lambda query: query.data and query.data.startswith("schedule_wizard:drop_time:"))
async def callback_schedule_wizard_drop_time(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    value = query.data.removeprefix("schedule_wizard:drop_time:")
    data = await state.get_data()
    times = [item for item in data["times"] if item != value]
    await state.update_data(times=times)
    await query.answer()
    await show_schedule_draft(query.message, state)


@router.callback_query(lambda query: query.data == "schedule_wizard:remove_interval")
async def callback_schedule_wizard_remove_interval(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    data = await state.get_data()
    rows = [
        [
            InlineKeyboardButton(
                text=f"🗑 {format_schedule_interval(int(value))}",
                callback_data=f"schedule_wizard:drop_interval:{value}",
            )
        ]
        for value in data["intervals"]
    ]
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="schedule_wizard:back_draft")])
    await query.message.edit_text(
        "Выберите интервал для удаления:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
    )


@router.callback_query(lambda query: query.data and query.data.startswith("schedule_wizard:drop_interval:"))
async def callback_schedule_wizard_drop_interval(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    value = int(query.data.rsplit(":", 1)[1])
    data = await state.get_data()
    intervals = [item for item in data["intervals"] if int(item) != value]
    await state.update_data(intervals=intervals)
    await query.answer()
    await show_schedule_draft(query.message, state)


@router.callback_query(lambda query: query.data == "schedule_wizard:back_draft")
@router.callback_query(lambda query: query.data == "schedule_wizard:cancel_input")
async def callback_schedule_wizard_back_draft(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await state.set_state(None)
    await query.answer()
    await show_schedule_draft(query.message, state)


@router.callback_query(lambda query: query.data == "schedule_wizard:save")
async def callback_schedule_wizard_save(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    data = await state.get_data()
    if data["mode"] == "replace" and not data["times"] and not data["intervals"]:
        await query.answer("Добавьте хотя бы одно время или интервал.", show_alert=True)
        return
    await save_price_schedule(data["mode"], data["times"], data["intervals"])
    await state.clear()
    await schedule_changed()
    await query.answer("Расписание сохранено")
    await query.message.edit_text(
        "✅ Расписание сохранено и применено без перезапуска.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📅 К настройкам расписания", callback_data="settings:schedule")],
                [InlineKeyboardButton(text="⚙️ В настройки бота", callback_data="settings:bot_admin")],
            ]
        ),
    )


@router.callback_query(lambda query: query.data == "schedule_wizard:default")
async def callback_schedule_wizard_default(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await reset_price_schedule()
    await state.clear()
    await schedule_changed()
    await query.answer("Расписание по умолчанию восстановлено")
    await query.message.edit_text(
        "✅ Возвращено расписание: 09:00, 15:00 и 21:00 (Самара).",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📅 К настройкам расписания", callback_data="settings:schedule")],
            ]
        ),
    )


@router.callback_query(lambda query: query.data == "schedule_wizard:cancel")
async def callback_schedule_wizard_cancel(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await state.clear()
    await query.answer("Изменения отменены")
    await query.message.edit_text(
        "Настройка расписания отменена. Сохранённое расписание не изменилось.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📅 К настройкам расписания", callback_data="settings:schedule")],
            ]
        ),
    )
