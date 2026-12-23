import json
import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.config import settings
from app.database import (
    ensure_notification_settings,
    get_notification_settings,
    update_notification_settings,
)
from app.runtime import bot

router = Router(name=__name__)


CRYSTAL_LABELS = {
    "green": "🟢 Зеленый",
    "blue": "🔵 Синий",
    "red": "🔴 Красный",
    "violet": "🟣 Фиолетовый",
    "white": "⚪ Белый",
    "cyan": "🩵 Голубой",
}


def _settings_keyboard(is_admin: bool = False, command_message_id: int | None = None) -> InlineKeyboardMarkup:
    close_id = command_message_id if command_message_id is not None else 0
    rows = [[InlineKeyboardButton(text="🔔 Оповещения", callback_data=f"settings:notifications:{close_id}")]]
    if is_admin:
        rows.append([InlineKeyboardButton(text="🛠 Настройки бота", callback_data="settings:bot_admin")])
    if command_message_id is not None:
        rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data=f"settings:close:{command_message_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _notifications_keyboard(mode: str, selected: list[str], command_message_id: int = 0) -> InlineKeyboardMarkup:
    def mark(value: str) -> str:
        return "✅ " if mode == value else "⬜ "

    rows = [
        [
            InlineKeyboardButton(
                text=mark("all") + "Любые изменения", callback_data=f"notify:mode:all:{command_message_id}"
            )
        ],
        [
            InlineKeyboardButton(
                text=mark("none") + "Не оповещать", callback_data=f"notify:mode:none:{command_message_id}"
            )
        ],
        [
            InlineKeyboardButton(
                text=mark("special") + "Особые изменения",
                callback_data=f"notify:mode:special:{command_message_id}",
            )
        ],
    ]
    if mode == "special":
        for color, label in CRYSTAL_LABELS.items():
            prefix = "✅ " if color in selected else "⬜ "
            rows.append(
                [
                    InlineKeyboardButton(
                        text=prefix + label, callback_data=f"notify:toggle:{color}:{command_message_id}"
                    )
                ]
            )
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data=f"settings:back:{command_message_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_notifications(target, user_id: int, command_message_id: int = 0) -> None:
    setting = await get_notification_settings(user_id)
    selected = json.loads(setting.selected_crystals)
    text = "🔔 <b>Оповещения</b>\n\nВыберите режим уведомлений."
    if setting.notification_mode == "special":
        names = ", ".join(CRYSTAL_LABELS[color] for color in selected) or "кристаллы не выбраны"
        text += f"\n\nРост выбранных: {names}"
    await target.edit_text(
        text,
        reply_markup=_notifications_keyboard(setting.notification_mode, selected, command_message_id),
        parse_mode="HTML",
    )


@router.message(Command("settings"))
async def cmd_settings(message: Message, state: FSMContext) -> None:
    if not message.from_user:
        return
    await state.clear()
    await ensure_notification_settings(message.from_user.id)
    is_admin = message.from_user.id == settings.ADMIN_USER_ID
    # Telegram сохраняет связь с командой при редактировании карточки и смене FSM.
    await message.reply(
        "⚙️ <b>Настройки</b>",
        reply_markup=_settings_keyboard(is_admin, message.message_id),
        parse_mode="HTML",
    )


@router.callback_query(lambda query: query.data == "settings:bot_admin")
async def callback_bot_admin_settings(query: CallbackQuery) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📅 Расписание опроса API", callback_data="settings:schedule")],
            [InlineKeyboardButton(text="🗂 История и срок кеша", callback_data="settings:bot_other")],
            [InlineKeyboardButton(text="↩️ Назад", callback_data="settings:back")],
        ]
    )
    await query.message.edit_text(
        "🛠 <b>Настройки бота</b>\n\nВыберите, что настроить:", reply_markup=keyboard, parse_mode="HTML"
    )


@router.callback_query(lambda query: query.data and query.data.startswith("settings:notifications:"))
async def callback_notifications(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None:
        return
    await query.answer()
    command_message_id = int(query.data.rsplit(":", 1)[1])
    await _show_notifications(query.message, query.from_user.id, command_message_id)


@router.callback_query(lambda query: query.data == "settings:back")
@router.callback_query(lambda query: query.data and query.data.startswith("settings:back:"))
async def callback_settings_back(query: CallbackQuery) -> None:
    if not isinstance(query.message, Message):
        await query.answer("Откройте /settings заново.")
        return
    if query.data == "settings:back":
        if query.from_user.id != settings.ADMIN_USER_ID:
            await query.answer("Доступ запрещён", show_alert=True)
            return
        # У карточек, созданных до обновления, исходная команда неизвестна.
        original = query.message.reply_to_message
        command_id = original.message_id if original else 0
    else:
        command_id = int(query.data.rsplit(":", 1)[1])
    await query.answer()
    await query.message.edit_text(
        "⚙️ <b>Настройки</b>",
        reply_markup=_settings_keyboard(query.from_user.id == settings.ADMIN_USER_ID, command_id),
        parse_mode="HTML",
    )


@router.callback_query(lambda query: query.data and query.data.startswith("settings:close:"))
async def callback_settings_close(query: CallbackQuery) -> None:
    if query.message is None or query.data is None:
        return
    await query.answer()
    command_message_id = int(query.data.rsplit(":", 1)[1])
    chat_id = query.message.chat.id
    for message_id, label in (
        (query.message.message_id, "меню настроек"),
        (command_message_id, "команду /settings"),
    ):
        if not message_id:
            continue
        try:
            await bot.delete_message(chat_id, message_id)
        except Exception:
            logging.exception("Не удалось удалить сообщение %s (%s)", message_id, label)


@router.callback_query(lambda query: query.data and query.data.startswith("notify:mode:"))
async def callback_notification_mode(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None or query.data is None:
        return
    parts = query.data.split(":")
    if len(parts) != 4 or parts[2] not in {"all", "none", "special"} or not parts[3].isdigit():
        await query.answer("Откройте /settings заново.", show_alert=True)
        return
    _, _, mode, command_id = parts
    setting = await get_notification_settings(query.from_user.id)
    if setting.notification_mode == mode:
        await query.answer("Этот режим уже выбран")
        return
    selected = json.loads(setting.selected_crystals)
    await update_notification_settings(query.from_user.id, mode, selected)
    await query.answer("Настройки сохранены")
    await _show_notifications(query.message, query.from_user.id, int(command_id))


@router.callback_query(lambda query: query.data and query.data.startswith("notify:toggle:"))
async def callback_notification_crystal(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None or query.data is None:
        return
    parts = query.data.split(":")
    if len(parts) != 4 or not parts[3].isdigit():
        await query.answer("Откройте /settings заново.", show_alert=True)
        return
    _, _, color, command_id = parts
    if color not in CRYSTAL_LABELS:
        await query.answer("Неизвестный кристалл", show_alert=True)
        return
    setting = await get_notification_settings(query.from_user.id)
    selected = json.loads(setting.selected_crystals)
    if color in selected:
        selected.remove(color)
    else:
        selected.append(color)
    await update_notification_settings(query.from_user.id, "special", selected)
    await query.answer("Выбор сохранён")
    await _show_notifications(query.message, query.from_user.id, int(command_id))
