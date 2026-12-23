from datetime import date, datetime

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
from app.database import (
    get_history_start,
    get_price_cache_ttl_seconds,
    reset_history_start,
    set_history_start,
    set_price_cache_ttl_seconds,
)
from app.price_periods import SAMARA_TZ
from app.routers.shared import edit_state_message, is_admin

router = Router(name=__name__)


class BotSettingsWizard(StatesGroup):
    waiting_for_history_date = State()
    waiting_for_cache_ttl = State()


@router.callback_query(lambda query: query.data == "settings:bot_other")
async def callback_bot_other_settings(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.clear()
    await _show_bot_other_settings(query.message)


async def _show_bot_other_settings(target) -> None:
    history_start = await get_history_start()
    ttl_seconds = await get_price_cache_ttl_seconds()
    if history_start:
        history_text = f"с {date.fromisoformat(history_start):%d.%m.%Y} 00:00 (Самара)"
    else:
        history_text = "вся доступная история"
    if ttl_seconds == 0:
        ttl_text = "выключен — каждый запрос цен идёт в API"
    elif ttl_seconds % 3600 == 0:
        ttl_text = f"{ttl_seconds // 3600} ч"
    elif ttl_seconds % 60 == 0:
        ttl_text = f"{ttl_seconds // 60} мин"
    else:
        ttl_text = f"{ttl_seconds} сек"
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📅 Изменить начало истории", callback_data="bot_settings:history")],
            [InlineKeyboardButton(text="♻️ Учитывать всю историю", callback_data="bot_settings:history_reset")],
            [InlineKeyboardButton(text="⏱ Изменить срок кеша", callback_data="bot_settings:ttl")],
            [InlineKeyboardButton(text="🚫 Отключить кеш", callback_data="bot_settings:ttl_off")],
            [InlineKeyboardButton(text="↩️ Назад", callback_data="settings:bot_admin")],
        ]
    )
    await target.edit_text(
        "🗂 <b>История и срок кеша</b>\n\n"
        f"Начало учитываемой истории: <b>{history_text}</b>\n"
        f"Срок актуальности цен: <b>{ttl_text}</b>\n\n"
        "Выберите настройку кнопкой ниже.",
        reply_markup=keyboard,
        parse_mode="HTML",
    )


@router.callback_query(lambda query: query.data == "bot_settings:history")
async def callback_bot_settings_history(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.set_state(BotSettingsWizard.waiting_for_history_date)
    await state.update_data(ui_chat_id=query.message.chat.id, ui_message_id=query.message.message_id)
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="✖️ Отмена", callback_data="bot_settings:cancel")]]
    )
    await query.message.edit_text(
        "Введите дату начала истории в формате <code>YYYY-MM-DD</code>, например <code>2026-01-01</code>. Будущую дату указать нельзя.",
        reply_markup=keyboard,
        parse_mode="HTML",
    )


def _return_keyboard(*, saved: bool = False) -> InlineKeyboardMarkup:
    button = InlineKeyboardButton(
        text="↩️ Назад" if saved else "✖️ Отмена",
        callback_data="settings:bot_other" if saved else "bot_settings:cancel",
    )
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


@router.message(BotSettingsWizard.waiting_for_history_date)
async def bot_settings_receive_history_date(message: Message, state: FSMContext) -> None:
    if not is_admin(message):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    try:
        selected = date.fromisoformat((message.text or "").strip())
    except ValueError:
        await edit_state_message(
            state,
            "Дата не распознана. Используйте формат <code>YYYY-MM-DD</code>, например <code>2026-01-01</code>.",
            reply_markup=_return_keyboard(),
            parse_mode="HTML",
        )
        return
    if selected > datetime.now(SAMARA_TZ).date():
        await edit_state_message(
            state,
            "Дата не может быть в будущем. Введите другую дату или нажмите «Отмена».",
            reply_markup=_return_keyboard(),
        )
        return
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Сохранить дату", callback_data=f"bot_settings:history_save:{selected.isoformat()}"
                )
            ],
            [InlineKeyboardButton(text="✖️ Отмена", callback_data="bot_settings:cancel")],
        ]
    )
    await state.update_data(history_date=selected.isoformat())
    await state.set_state(None)
    await edit_state_message(
        state,
        f"Установить начало истории с <b>{selected:%d.%m.%Y}</b> (Самара)?",
        reply_markup=keyboard,
        parse_mode="HTML",
    )


@router.callback_query(lambda query: query.data and query.data.startswith("bot_settings:history_save:"))
async def callback_bot_settings_history_save(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    value = query.data.rsplit(":", 1)[1]
    data = await state.get_data()
    if data.get("history_date") != value or data.get("ui_message_id") != query.message.message_id:
        await query.answer("Подтверждение устарело. Выберите дату заново.", show_alert=True)
        return
    await set_history_start(value)
    await state.clear()
    await query.answer("Дата сохранена")
    await _show_bot_other_settings(query.message)


@router.callback_query(lambda query: query.data == "bot_settings:history_reset")
async def callback_bot_settings_history_reset(query: CallbackQuery) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    if await get_history_start() is None:
        await query.answer("Уже учитывается вся история")
        return
    await reset_history_start()
    await query.answer("Теперь учитывается вся история")
    await _show_bot_other_settings(query.message)


@router.callback_query(lambda query: query.data == "bot_settings:ttl")
async def callback_bot_settings_ttl(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.set_state(BotSettingsWizard.waiting_for_cache_ttl)
    await state.update_data(ui_chat_id=query.message.chat.id, ui_message_id=query.message.message_id)
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="1 мин", callback_data="bot_settings:ttl_preset:1m"),
                InlineKeyboardButton(text="5 мин", callback_data="bot_settings:ttl_preset:5m"),
                InlineKeyboardButton(text="1 час", callback_data="bot_settings:ttl_preset:1h"),
            ],
            [InlineKeyboardButton(text="✍️ Свой срок", callback_data="bot_settings:ttl_custom")],
            [
                InlineKeyboardButton(text="✖️ Отмена", callback_data="bot_settings:cancel"),
            ],
        ]
    )
    await query.message.edit_text(
        "⏱ <b>Срок кеша</b>\n\nКак долго считать сохранённые цены актуальными? "
        "Можно выбрать готовый срок или ввести свой (например, <code>30m</code>). Минимум — 1m.",
        reply_markup=keyboard,
        parse_mode="HTML",
    )


async def _save_cache_ttl_from_value(state: FSMContext, value: str) -> None:
    normalized = value.strip().lower()
    if normalized == "0":
        seconds = 0
    else:
        import re

        match = re.fullmatch(r"([1-9][0-9]*)([hms])", normalized)
        if match is None:
            await edit_state_message(
                state,
                "Формат не распознан. Примеры: <code>5h</code>, <code>30m</code>. Минимум — 1m.",
                parse_mode="HTML",
                reply_markup=_return_keyboard(),
            )
            return
        seconds = int(match.group(1)) * {"h": 3600, "m": 60, "s": 1}[match.group(2)]
        if seconds < 60:
            await edit_state_message(
                state, "Минимальный срок кеша — 1m. Для отключения введите 0.", reply_markup=_return_keyboard()
            )
            return
    await set_price_cache_ttl_seconds(seconds)
    if seconds == 0:
        text = "✅ Кеш отключён. Каждый запрос текущих цен будет обращаться к API."
    else:
        text = f"✅ Срок кеша сохранён: {normalized}."
    await edit_state_message(state, text, reply_markup=_return_keyboard(saved=True))
    await state.clear()


async def _expired_input(query: CallbackQuery, state: FSMContext) -> bool:
    action = query.data or ""
    if action not in {"bot_settings:cancel", "bot_settings:ttl_custom"} and not action.startswith(
        "bot_settings:ttl_preset:"
    ):
        return False
    data = await state.get_data()
    if query.message is None or data.get("ui_message_id") != query.message.message_id:
        return True
    if action == "bot_settings:cancel":
        return "mode" in data
    return await state.get_state() != BotSettingsWizard.waiting_for_cache_ttl.state


@router.callback_query(_expired_input)
async def expired_input(query: CallbackQuery) -> None:
    await query.answer("Эта кнопка устарела. Откройте настройки заново.", show_alert=True)


@router.callback_query(lambda query: query.data and query.data.startswith("bot_settings:ttl_preset:"))
async def callback_bot_settings_ttl_preset(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    value = query.data.rsplit(":", 1)[1]
    await query.answer()
    await _save_cache_ttl_from_value(state, value)


@router.callback_query(lambda query: query.data == "bot_settings:ttl_custom")
async def callback_bot_settings_ttl_custom(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.set_state(BotSettingsWizard.waiting_for_cache_ttl)
    await state.update_data(ui_chat_id=query.message.chat.id, ui_message_id=query.message.message_id)
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="✖️ Отмена", callback_data="bot_settings:cancel")]]
    )
    await query.message.edit_text(
        "Введите срок: <code>5h</code>, <code>30m</code> или <code>90s</code>. Минимум — <code>1m</code>.",
        reply_markup=keyboard,
        parse_mode="HTML",
    )


@router.message(BotSettingsWizard.waiting_for_cache_ttl)
async def bot_settings_receive_cache_ttl(message: Message, state: FSMContext) -> None:
    if not is_admin(message):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    await _save_cache_ttl_from_value(state, message.text or "")


@router.callback_query(lambda query: query.data == "bot_settings:ttl_off")
async def callback_bot_settings_ttl_off(query: CallbackQuery) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    if await get_price_cache_ttl_seconds() == 0:
        await query.answer("Кеш уже отключён")
        return
    await set_price_cache_ttl_seconds(0)
    await query.answer("Кеш отключён")
    await _show_bot_other_settings(query.message)


@router.callback_query(lambda query: query.data == "bot_settings:cancel")
async def callback_bot_settings_cancel(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await state.clear()
    await query.answer("Отменено")
    await _show_bot_other_settings(query.message)
