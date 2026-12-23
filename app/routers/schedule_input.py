from aiogram import Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.config import settings
from app.routers.schedule_ui import (
    parse_schedule_interval,
    schedule_draft_keyboard,
    schedule_draft_text,
)
from app.routers.shared import edit_state_message, is_admin

router = Router(name=__name__)


class ScheduleWizard(StatesGroup):
    waiting_for_time = State()
    waiting_for_interval = State()


@router.callback_query(lambda query: query.data == "schedule_wizard:add_time")
async def callback_schedule_wizard_add_time(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.set_state(ScheduleWizard.waiting_for_time)
    await state.update_data(ui_chat_id=query.message.chat.id, ui_message_id=query.message.message_id)
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="↩️ Назад к расписанию", callback_data="schedule_wizard:cancel_input")],
        ]
    )
    await query.message.edit_text(
        "Введите время ежедневного запуска в формате <code>HH:MM</code>, например <code>12:30</code>.",
        reply_markup=keyboard,
        parse_mode="HTML",
    )


@router.message(ScheduleWizard.waiting_for_time)
async def schedule_wizard_receive_time(message: Message, state: FSMContext) -> None:
    if not is_admin(message):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    import re

    value = (message.text or "").strip()
    match = re.fullmatch(r"([01][0-9]|2[0-3]):([0-5][0-9])", value)
    if match is None:
        await edit_state_message(
            state,
            "Не распознал время. Введите его как <code>HH:MM</code>, например <code>08:45</code>.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="↩️ Назад", callback_data="schedule_wizard:cancel_input")]
                ]
            ),
            parse_mode="HTML",
        )
        return
    value = f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"
    data = await state.get_data()
    times = sorted(set(data["times"] + [value]))
    await state.update_data(times=times)
    await state.set_state(None)
    await edit_state_message(
        state,
        schedule_draft_text(data["mode"], times, data["intervals"]),
        reply_markup=schedule_draft_keyboard(data["mode"], times, data["intervals"]),
        parse_mode="HTML",
    )


@router.callback_query(lambda query: query.data == "schedule_wizard:add_interval")
async def callback_schedule_wizard_add_interval(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.set_state(ScheduleWizard.waiting_for_interval)
    await state.update_data(ui_chat_id=query.message.chat.id, ui_message_id=query.message.message_id)
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="↩️ Назад к расписанию", callback_data="schedule_wizard:cancel_input")],
        ]
    )
    await query.message.edit_text(
        "Как часто опрашивать API? Введите интервал, например <code>1h</code> или <code>90m</code> (минимум 1m).",
        reply_markup=keyboard,
        parse_mode="HTML",
    )


@router.message(ScheduleWizard.waiting_for_interval)
async def schedule_wizard_receive_interval(message: Message, state: FSMContext) -> None:
    if not is_admin(message):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    minutes = parse_schedule_interval((message.text or "").strip())
    if minutes is None:
        await edit_state_message(
            state,
            "Не распознал интервал. Введите, например, <code>1h</code> или <code>90m</code>.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="↩️ Назад", callback_data="schedule_wizard:cancel_input")]
                ]
            ),
            parse_mode="HTML",
        )
        return
    data = await state.get_data()
    intervals = sorted(set(data["intervals"] + [minutes]))
    await state.update_data(intervals=intervals)
    await state.set_state(None)
    await edit_state_message(
        state,
        schedule_draft_text(data["mode"], data["times"], intervals),
        reply_markup=schedule_draft_keyboard(data["mode"], data["times"], intervals),
        parse_mode="HTML",
    )


@router.callback_query(lambda query: query.data == "schedule_wizard:cancel_input")
async def callback_schedule_wizard_cancel_input(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.set_state(None)
    data = await state.get_data()
    await query.message.edit_text(
        schedule_draft_text(data["mode"], data["times"], data["intervals"]),
        reply_markup=schedule_draft_keyboard(data["mode"], data["times"], data["intervals"]),
        parse_mode="HTML",
    )
