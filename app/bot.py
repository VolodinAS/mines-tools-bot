import asyncio
import json
import logging
from datetime import date, datetime, time, timezone as tz
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeChatMember,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.config import CRYSTAL_NAMES, settings
from app.database import (
    get_all_time_max_prices,
    get_history_start,
    get_last_price,
    get_max_prices,
    get_price_history,
    get_recent_prices,
    get_price_cache_ttl_seconds,
    get_price_schedule,
    add_price_schedule_rule,
    ensure_notification_settings,
    get_notification_settings,
    init_db,
    is_price_outdated,
    reset_history_start,
    save_price,
    set_history_start,
    set_price_cache_ttl_seconds,
    save_price_schedule,
    remove_price_schedule_rule,
    reset_price_schedule,
    set_price_schedule_mode,
    update_notification_settings,
)
from app.mines_api import mines_api
from app.price_periods import SAMARA_TZ, get_period_bounds
from app.price_reporting import calculate_deltas, format_price_lines, snapshot_to_dict
from app.price_charts import build_combined_price_chart


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)

bot = Bot(token=settings.BOT_TOKEN)
dp = Dispatcher()
api_update_lock = asyncio.Lock()


class ScheduleWizard(StatesGroup):
    waiting_for_time = State()
    waiting_for_interval = State()


class BotSettingsWizard(StatesGroup):
    waiting_for_history_date = State()
    waiting_for_cache_ttl = State()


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

MAX_PRICE_COMMANDS = {
    "max_today": ("today", "сегодня"),
    "max_week": ("week", "текущую неделю"),
    "max_month": ("month", "текущий месяц"),
    "max_yesterday": ("yesterday", "предыдущий день"),
    "max_prev_week": ("previous_week", "предыдущую неделю"),
    "max_prev_month": ("previous_month", "предыдущий месяц"),
}

CHART_COMMANDS = {
    "chart_today": ("today", "сегодня"),
    "chart_week": ("week", "текущую неделю"),
    "chart_month": ("month", "текущий месяц"),
    "chart_yesterday": ("yesterday", "предыдущий день"),
    "chart_prev_week": ("previous_week", "предыдущую неделю"),
    "chart_prev_month": ("previous_month", "предыдущий месяц"),
}

PUBLIC_BOT_COMMANDS = [
    BotCommand(command="start", description="Проверить состояние бота"),
    BotCommand(command="get_crystal_price", description="Получить текущие цены"),
    BotCommand(command="max_today", description="Максимальные цены за сегодня"),
    BotCommand(command="max_week", description="Максимальные цены за текущую неделю"),
    BotCommand(command="max_month", description="Максимальные цены за текущий месяц"),
    BotCommand(command="max_yesterday", description="Максимальные цены за предыдущий день"),
    BotCommand(command="max_prev_week", description="Максимальные цены за предыдущую неделю"),
    BotCommand(command="max_prev_month", description="Максимальные цены за предыдущий месяц"),
    BotCommand(command="max_all_time", description="Максимальные цены за всё время"),
    BotCommand(command="get_history_start", description="Показать начало истории"),
    BotCommand(command="settings", description="Настройки уведомлений"),
    BotCommand(command="chart_today", description="График цен за сегодня"),
    BotCommand(command="chart_week", description="График цен за текущую неделю"),
    BotCommand(command="chart_month", description="График цен за текущий месяц"),
    BotCommand(command="chart_yesterday", description="График цен за предыдущий день"),
    BotCommand(command="chart_prev_week", description="График цен за предыдущую неделю"),
    BotCommand(command="chart_prev_month", description="График цен за предыдущий месяц"),
    BotCommand(command="chart_all_time", description="График цен за всё время"),
]

BOT_COMMANDS = PUBLIC_BOT_COMMANDS


def _is_admin(message: Message) -> bool:
    return bool(message.from_user and message.from_user.id == settings.ADMIN_USER_ID)


def _parse_schedule_interval(value: str) -> int | None:
    import re

    match = re.fullmatch(r"([1-9][0-9]*)([hm])", value.strip().lower())
    if match is None:
        return None
    amount = int(match.group(1))
    minutes = amount * (60 if match.group(2) == "h" else 1)
    return minutes if minutes >= 1 else None


def _format_schedule_interval(minutes: int) -> str:
    return f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes}m"


def _schedule_draft_text(mode: str, times: list[str], intervals: list[int]) -> str:
    mode_label = "Только пользовательское расписание" if mode == "replace" else "Стандартное + пользовательское"
    time_label = ", ".join(times) or "нет"
    interval_label = ", ".join(_format_schedule_interval(value) for value in intervals) or "нет"
    return (
        "📅 <b>Настройка расписания</b>\n"
        f"Режим: {mode_label}\n"
        f"Стандартные часы: {'отключены' if mode == 'replace' else 'включены (09:00, 15:00, 21:00)'}\n"
        f"Дополнительные времена: {time_label}\n"
        f"Интервалы: {interval_label}\n\n"
        "Интервал отсчитывается от 00:00 по Самаре. Если два правила совпали, опрос будет один раз.\n\n"
        "Выберите действие. Изменения вступят в силу после сохранения."
    )


def _schedule_draft_keyboard(mode: str, times: list[str], intervals: list[int]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить время", callback_data="schedule_wizard:add_time")],
        [InlineKeyboardButton(text="➕ Добавить интервал", callback_data="schedule_wizard:add_interval")],
        [InlineKeyboardButton(text="➖ Удалить время", callback_data="schedule_wizard:remove_time")],
        [InlineKeyboardButton(text="➖ Удалить интервал", callback_data="schedule_wizard:remove_interval")],
        [InlineKeyboardButton(text="✅ Сохранить расписание", callback_data="schedule_wizard:save")],
        [InlineKeyboardButton(text="✖️ Отмена", callback_data="schedule_wizard:cancel")],
    ])


async def _show_schedule_draft(target, state: FSMContext) -> None:
    data = await state.get_data()
    await target.edit_text(
        _schedule_draft_text(data["mode"], data["times"], data["intervals"]),
        reply_markup=_schedule_draft_keyboard(data["mode"], data["times"], data["intervals"]),
        parse_mode="HTML",
    )


async def _edit_state_message(state: FSMContext, text: str, **kwargs) -> None:
    data = await state.get_data()
    await bot.edit_message_text(
        chat_id=data["ui_chat_id"],
        message_id=data["ui_message_id"],
        text=text,
        **kwargs,
    )


async def _schedule_changed() -> None:
    from app.scheduler import notify_schedule_changed

    notify_schedule_changed()


def _schedule_arguments(message: Message) -> list[str]:
    parts = (message.text or "").split()
    return parts[1:] if parts else []


@dp.message(Command("schedule_show"))
async def cmd_schedule_show(message: Message) -> None:
    if not _is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    schedule = await get_price_schedule()
    base = "09:00, 15:00, 21:00"
    custom_times = ", ".join(schedule["times"]) or "нет"
    intervals = ", ".join(_format_schedule_interval(int(value)) for value in schedule["intervals"]) or "нет"
    active = "только пользовательское" if schedule["mode"] == "replace" else "базовое + пользовательское"
    await message.answer(
        f"🕒 <b>Расписание проверок (Самара)</b>\nРежим: {active}\nБаза: {base}\n"
        f"Дополнительные часы: {custom_times}\nИнтервалы: {intervals}", parse_mode="HTML"
    )


@dp.message(Command("schedule_add_time"))
async def cmd_schedule_add_time(message: Message) -> None:
    if not _is_admin(message):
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
    await _schedule_changed()
    await message.answer(f"✅ Добавлен запуск в {value} (Самара).")


@dp.message(Command("schedule_add_interval"))
async def cmd_schedule_add_interval(message: Message) -> None:
    if not _is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    args = _schedule_arguments(message)
    minutes = _parse_schedule_interval(args[0]) if len(args) == 1 else None
    if minutes is None:
        await message.answer("Формат: /schedule_add_interval 2h или 90m; минимум 1m.")
        return
    await add_price_schedule_rule("interval", minutes)
    await _schedule_changed()
    await message.answer(f"✅ Добавлен запуск каждые {_format_schedule_interval(minutes)} от полуночи (Самара).")


@dp.message(Command("schedule_remove_time"))
async def cmd_schedule_remove_time(message: Message) -> None:
    if not _is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    args = _schedule_arguments(message)
    import re

    if len(args) != 1 or re.fullmatch(r"([01][0-9]|2[0-3]):([0-5][0-9])", args[0]) is None:
        await message.answer("Формат: /schedule_remove_time HH:MM")
        return
    value = args[0]
    schedule = await get_price_schedule()
    if schedule["mode"] == "replace" and len(schedule["times"]) == 1 and not schedule["intervals"] and value in schedule["times"]:
        await message.answer("Нельзя удалить последнее правило в режиме замены. Сначала добавьте другое или верните расписание по умолчанию.")
        return
    if await remove_price_schedule_rule("time", value):
        await _schedule_changed()
        await message.answer(f"✅ Дополнительный запуск {value} удалён.")
    else:
        await message.answer(f"Дополнительный запуск {value} не найден.")


@dp.message(Command("schedule_remove_interval"))
async def cmd_schedule_remove_interval(message: Message) -> None:
    if not _is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    args = _schedule_arguments(message)
    minutes = _parse_schedule_interval(args[0]) if len(args) == 1 else None
    if minutes is None:
        await message.answer("Формат: /schedule_remove_interval 2h или 90m.")
        return
    schedule = await get_price_schedule()
    if schedule["mode"] == "replace" and len(schedule["intervals"]) == 1 and not schedule["times"] and minutes in schedule["intervals"]:
        await message.answer("Нельзя удалить последнее правило в режиме замены. Сначала добавьте другое или верните расписание по умолчанию.")
        return
    if await remove_price_schedule_rule("interval", minutes):
        await _schedule_changed()
        await message.answer(f"✅ Интервал {_format_schedule_interval(minutes)} удалён.")
    else:
        await message.answer("Такой интервал не найден.")


@dp.message(Command("schedule_replace"))
async def cmd_schedule_replace(message: Message) -> None:
    if not _is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    schedule = await get_price_schedule()
    if not schedule["times"] and not schedule["intervals"]:
        await message.answer("Сначала добавьте хотя бы одно время или интервал, затем включите замену.")
        return
    await set_price_schedule_mode("replace")
    await _schedule_changed()
    await message.answer("✅ Включено пользовательское расписание. Базовые 09:00, 15:00 и 21:00 отключены.")


@dp.message(Command("schedule_use_default"))
async def cmd_schedule_use_default(message: Message) -> None:
    if not _is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return
    await reset_price_schedule()
    await _schedule_changed()
    await message.answer("✅ Возвращено расписание по умолчанию: 09:00, 15:00 и 21:00 (Самара).")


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
        [InlineKeyboardButton(text=mark("all") + "Любые изменения", callback_data=f"notify:mode:all:{command_message_id}")],
        [InlineKeyboardButton(text=mark("none") + "Не оповещать", callback_data=f"notify:mode:none:{command_message_id}")],
        [InlineKeyboardButton(text=mark("special") + "Особые изменения", callback_data=f"notify:mode:special:{command_message_id}")],
    ]
    if mode == "special":
        for color, label in CRYSTAL_LABELS.items():
            prefix = "✅ " if color in selected else "⬜ "
            rows.append([InlineKeyboardButton(text=prefix + label, callback_data=f"notify:toggle:{color}:{command_message_id}")])
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data=f"settings:back:{command_message_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_notifications(target, user_id: int, command_message_id: int = 0) -> None:
    setting = await get_notification_settings(user_id)
    selected = json.loads(setting.selected_crystals)
    text = "🔔 <b>Оповещения</b>\n\nВыберите режим уведомлений."
    if setting.notification_mode == "special":
        names = ", ".join(CRYSTAL_LABELS[color] for color in selected) or "кристаллы не выбраны"
        text += f"\n\nРост выбранных: {names}"
    await target.edit_text(text, reply_markup=_notifications_keyboard(setting.notification_mode, selected, command_message_id), parse_mode="HTML")


async def _register_bot_commands() -> None:
    """Register public commands globally and clear hidden admin commands from admin scope."""
    try:
        await bot.set_my_commands(PUBLIC_BOT_COMMANDS)
        admin_chat = await bot.get_chat(settings.ADMIN_CHAT_ID)
        if admin_chat.type == "private":
            scope = BotCommandScopeChat(chat_id=settings.ADMIN_CHAT_ID)
        else:
            scope = BotCommandScopeChatMember(
                chat_id=settings.ADMIN_CHAT_ID,
                user_id=settings.ADMIN_USER_ID,
            )
        await bot.set_my_commands(PUBLIC_BOT_COMMANDS, scope=scope)
        logging.info("Список команд Telegram зарегистрирован")
    except Exception:
        logging.exception("Не удалось зарегистрировать список команд Telegram; polling продолжится")


async def _send_max_prices(message: Message, period: str, period_name: str) -> None:
    start, end = get_period_bounds(period)
    prices = await get_max_prices(start, end)
    if prices is None:
        await message.answer(f"📊 За период «{period_name}» сохранённых цен нет.")
        return

    report_lines = [
        f"💎 {CRYSTAL_NAMES.get(color, color.capitalize())}: {price}"
        for color, price in prices.items()
    ]
    await message.answer(
        f"📈 <b>Максимальные цены за {period_name}:</b>\n" + "\n".join(report_lines),
        parse_mode="HTML",
    )


def _register_max_price_handlers() -> None:
    for command, (period, period_name) in MAX_PRICE_COMMANDS.items():
        async def handler(message: Message, p=period, n=period_name) -> None:
            await _send_max_prices(message, p, n)

        dp.message.register(handler, Command(command))


_register_max_price_handlers()


async def _send_price_charts(message: Message, period: str | None, period_name: str) -> None:
    if period is None:
        history_start = await get_history_start()
        start = None
        if history_start:
            start = datetime.combine(date.fromisoformat(history_start), time.min, tzinfo=SAMARA_TZ)
        end = datetime.now(tz.utc)
    else:
        start, end = get_period_bounds(period)
    rows = await get_price_history(start, end)
    if not rows:
        await message.answer(f"📊 За период «{period_name}» сохранённых цен нет.")
        return

    chart = build_combined_price_chart(rows, period_name)
    await message.answer_photo(
        BufferedInputFile(chart.getvalue(), filename="crystal_prices.png"),
        caption=f"📈 Динамика цен — {period_name}",
    )


def _register_chart_handlers() -> None:
    for command, (period, period_name) in CHART_COMMANDS.items():
        async def handler(message: Message, p=period, n=period_name) -> None:
            await _send_price_charts(message, p, n)

        dp.message.register(handler, Command(command))


_register_chart_handlers()


@dp.message(Command("chart_all_time"))
async def cmd_chart_all_time(message: Message) -> None:
    await _send_price_charts(message, None, "всё время")


@dp.message(Command("max_all_time"))
async def cmd_max_all_time(message: Message) -> None:
    history_start = await get_history_start()
    start = None
    if history_start:
        start = datetime.combine(date.fromisoformat(history_start), time.min, tzinfo=SAMARA_TZ)
    prices = await get_all_time_max_prices(start)
    if prices is None:
        await message.answer("📊 Сохранённых цен пока нет.")
        return

    report_lines = [
        f"💎 {CRYSTAL_NAMES.get(color, color.capitalize())}: {price}"
        for color, price in prices.items()
    ]
    await message.answer(
        "📈 <b>Максимальные цены за всё время:</b>\n" + "\n".join(report_lines),
        parse_mode="HTML",
    )


@dp.message(Command("start"))
async def cmd_start(message: Message) -> None:
    """Простая команда для проверки работоспособности бота."""
    if message.from_user:
        await ensure_notification_settings(message.from_user.id)
    await message.answer(
        "✅ Бот следит за ценами на кристаллы по расписанию (09:00, 15:00, 21:00)."
    )


@dp.message(Command("settings"))
async def cmd_settings(message: Message) -> None:
    if not message.from_user:
        return
    await ensure_notification_settings(message.from_user.id)
    is_admin = message.from_user.id == settings.ADMIN_USER_ID
    await message.answer(
        "⚙️ <b>Настройки</b>",
        reply_markup=_settings_keyboard(is_admin, message.message_id),
        parse_mode="HTML",
    )


@dp.callback_query(lambda query: query.data == "settings:bot_admin")
async def callback_bot_admin_settings(query: CallbackQuery) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 Расписание опроса API", callback_data="settings:schedule")],
        [InlineKeyboardButton(text="🗂 История и срок кеша", callback_data="settings:bot_other")],
        [InlineKeyboardButton(text="↩️ Назад", callback_data="settings:back")],
    ])
    await query.message.edit_text("🛠 <b>Настройки бота</b>\n\nВыберите, что настроить:", reply_markup=keyboard, parse_mode="HTML")


@dp.callback_query(lambda query: query.data == "settings:bot_other")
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
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 Изменить начало истории", callback_data="bot_settings:history")],
        [InlineKeyboardButton(text="♻️ Учитывать всю историю", callback_data="bot_settings:history_reset")],
        [InlineKeyboardButton(text="⏱ Изменить срок кеша", callback_data="bot_settings:ttl")],
        [InlineKeyboardButton(text="🚫 Отключить кеш", callback_data="bot_settings:ttl_off")],
        [InlineKeyboardButton(text="↩️ Назад", callback_data="settings:bot_admin")],
    ])
    await target.edit_text(
        "🗂 <b>История и срок кеша</b>\n\n"
        f"Начало учитываемой истории: <b>{history_text}</b>\n"
        f"Срок актуальности цен: <b>{ttl_text}</b>\n\n"
        "Выберите настройку кнопкой ниже.", reply_markup=keyboard, parse_mode="HTML",
    )


@dp.callback_query(lambda query: query.data == "bot_settings:history")
async def callback_bot_settings_history(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.set_state(BotSettingsWizard.waiting_for_history_date)
    await state.update_data(ui_chat_id=query.message.chat.id, ui_message_id=query.message.message_id)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✖️ Отмена", callback_data="bot_settings:cancel")]])
    await query.message.edit_text(
        "Введите дату начала истории в формате <code>YYYY-MM-DD</code>, например <code>2026-01-01</code>. Будущую дату указать нельзя.",
        reply_markup=keyboard, parse_mode="HTML",
    )


@dp.message(BotSettingsWizard.waiting_for_history_date)
async def bot_settings_receive_history_date(message: Message, state: FSMContext) -> None:
    if not _is_admin(message):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    try:
        selected = date.fromisoformat((message.text or "").strip())
    except ValueError:
        await _edit_state_message(state, "Дата не распознана. Используйте формат <code>YYYY-MM-DD</code>, например <code>2026-01-01</code>.", parse_mode="HTML")
        return
    if selected > datetime.now(SAMARA_TZ).date():
        await _edit_state_message(state, "Дата не может быть в будущем. Введите другую дату или нажмите «Отмена».")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Сохранить дату", callback_data=f"bot_settings:history_save:{selected.isoformat()}")],
        [InlineKeyboardButton(text="✖️ Отмена", callback_data="bot_settings:cancel")],
    ])
    await _edit_state_message(state, f"Установить начало истории с <b>{selected:%d.%m.%Y}</b> (Самара)?", reply_markup=keyboard, parse_mode="HTML")


@dp.callback_query(lambda query: query.data and query.data.startswith("bot_settings:history_save:"))
async def callback_bot_settings_history_save(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    value = query.data.rsplit(":", 1)[1]
    await set_history_start(value)
    await state.clear()
    await query.answer("Дата сохранена")
    await _show_bot_other_settings(query.message)


@dp.callback_query(lambda query: query.data == "bot_settings:history_reset")
async def callback_bot_settings_history_reset(query: CallbackQuery) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await reset_history_start()
    await query.answer("Теперь учитывается вся история")
    await _show_bot_other_settings(query.message)


@dp.callback_query(lambda query: query.data == "bot_settings:ttl")
async def callback_bot_settings_ttl(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.set_state(BotSettingsWizard.waiting_for_cache_ttl)
    await state.update_data(ui_chat_id=query.message.chat.id, ui_message_id=query.message.message_id)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="1 мин", callback_data="bot_settings:ttl_preset:1m"),
        InlineKeyboardButton(text="5 мин", callback_data="bot_settings:ttl_preset:5m"),
        InlineKeyboardButton(text="1 час", callback_data="bot_settings:ttl_preset:1h"),
    ], [InlineKeyboardButton(text="✍️ Свой срок", callback_data="bot_settings:ttl_custom")], [
        InlineKeyboardButton(text="✖️ Отмена", callback_data="bot_settings:cancel"),
    ]])
    await query.message.edit_text(
        "⏱ <b>Срок кеша</b>\n\nКак долго считать сохранённые цены актуальными? "
        "Можно выбрать готовый срок или ввести свой (например, <code>30m</code>). Минимум — 1m.",
        reply_markup=keyboard, parse_mode="HTML",
    )


async def _save_cache_ttl_from_value(target, value: str) -> None:
    normalized = value.strip().lower()
    if normalized == "0":
        seconds = 0
    else:
        import re
        match = re.fullmatch(r"([1-9][0-9]*)([hms])", normalized)
        if match is None:
            await target("Формат не распознан. Примеры: <code>5h</code>, <code>30m</code>. Минимум — 1m.", parse_mode="HTML")
            return
        seconds = int(match.group(1)) * {"h": 3600, "m": 60, "s": 1}[match.group(2)]
        if seconds < 60:
            await target("Минимальный срок кеша — 1m. Для отключения выберите отдельную кнопку.")
            return
    await set_price_cache_ttl_seconds(seconds)
    if seconds == 0:
        await target("✅ Кеш отключён. Каждый запрос текущих цен будет обращаться к API.")
    else:
        await target(f"✅ Срок кеша сохранён: {normalized}.")


@dp.callback_query(lambda query: query.data and query.data.startswith("bot_settings:ttl_preset:"))
async def callback_bot_settings_ttl_preset(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    value = query.data.rsplit(":", 1)[1]
    await _save_cache_ttl_from_value(lambda text, **kwargs: query.message.edit_text(text, **kwargs), value)
    await state.clear()


@dp.callback_query(lambda query: query.data == "bot_settings:ttl_custom")
async def callback_bot_settings_ttl_custom(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.set_state(BotSettingsWizard.waiting_for_cache_ttl)
    await state.update_data(ui_chat_id=query.message.chat.id, ui_message_id=query.message.message_id)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✖️ Отмена", callback_data="bot_settings:cancel")]])
    await query.message.edit_text("Введите срок: <code>5h</code>, <code>30m</code> или <code>90s</code>. Минимум — <code>1m</code>.", reply_markup=keyboard, parse_mode="HTML")


@dp.message(BotSettingsWizard.waiting_for_cache_ttl)
async def bot_settings_receive_cache_ttl(message: Message, state: FSMContext) -> None:
    if not _is_admin(message):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    value = (message.text or "").strip()
    normalized = value.lower()
    import re
    match = re.fullmatch(r"([1-9][0-9]*)([hms])", normalized)
    valid = normalized == "0" or (match is not None and int(match.group(1)) * {"h": 3600, "m": 60, "s": 1}[match.group(2)] >= 60)
    await _save_cache_ttl_from_value(lambda text, **kwargs: _edit_state_message(state, text, **kwargs), value)
    if valid:
        await state.clear()


@dp.callback_query(lambda query: query.data == "bot_settings:ttl_off")
async def callback_bot_settings_ttl_off(query: CallbackQuery) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await set_price_cache_ttl_seconds(0)
    await query.answer("Кеш отключён")
    await _show_bot_other_settings(query.message)


@dp.callback_query(lambda query: query.data == "bot_settings:cancel")
async def callback_bot_settings_cancel(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await state.clear()
    await query.answer("Отменено")
    await _show_bot_other_settings(query.message)


@dp.callback_query(lambda query: query.data == "settings:schedule")
async def callback_schedule_settings(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await state.clear()
    await query.answer()
    schedule = await get_price_schedule()
    mode = "только пользовательское" if schedule["mode"] == "replace" else "базовое + пользовательское"
    times = ", ".join(schedule["times"]) or "нет"
    intervals = ", ".join(_format_schedule_interval(int(item)) for item in schedule["intervals"]) or "нет"
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🧭 Настроить расписание", callback_data="schedule_wizard:start")],
        [InlineKeyboardButton(text="🔄 Вернуть расписание по умолчанию", callback_data="schedule_wizard:default")],
        [InlineKeyboardButton(text="↩️ Назад", callback_data="settings:bot_admin")],
    ])
    await query.message.edit_text(
        "📅 <b>Расписание опроса (Самара)</b>\n"
        f"Режим: {mode}\n"
        f"Стандартные часы: {'отключены' if schedule['mode'] == 'replace' else 'включены: 09:00, 15:00, 21:00'}\n"
        f"Дополнительные времена: {times}\nИнтервалы: {intervals}\n\n"
        "Интервал отсчитывается от 00:00. Например, 1h означает каждый час ровно в начале часа. "
        "Совпадающие правила дают один опрос, не два.",
        reply_markup=keyboard, parse_mode="HTML",
    )


@dp.callback_query(lambda query: query.data == "schedule_wizard:start")
async def callback_schedule_wizard_start(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    schedule = await get_price_schedule()
    await state.clear()
    await state.update_data(mode=schedule["mode"], times=list(schedule["times"]), intervals=list(schedule["intervals"]))
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Оставить базовые и добавить", callback_data="schedule_wizard:mode:default")],
        [InlineKeyboardButton(text="🔁 Полностью заменить базовые", callback_data="schedule_wizard:mode:replace")],
        [InlineKeyboardButton(text="✖️ Отмена", callback_data="schedule_wizard:cancel")],
    ])
    await query.message.edit_text(
        "🧭 <b>Шаг 1 из 2 — режим</b>\n\n"
        "Выберите, оставить ли стандартные 09:00, 15:00 и 21:00 вместе с вашими правилами, "
        "или полностью перейти на пользовательское расписание.",
        reply_markup=keyboard, parse_mode="HTML",
    )


@dp.callback_query(lambda query: query.data and query.data.startswith("schedule_wizard:mode:"))
async def callback_schedule_wizard_mode(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    mode = query.data.rsplit(":", 1)[1]
    await state.update_data(mode=mode)
    data = await state.get_data()
    if mode == "replace" and not data["times"] and not data["intervals"]:
        await query.answer("В этом режиме добавьте хотя бы одно правило.", show_alert=True)
        return
    await query.answer()
    await _show_schedule_draft(query.message, state)


@dp.callback_query(lambda query: query.data == "schedule_wizard:add_time")
async def callback_schedule_wizard_add_time(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.set_state(ScheduleWizard.waiting_for_time)
    await state.update_data(ui_chat_id=query.message.chat.id, ui_message_id=query.message.message_id)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="↩️ Назад к расписанию", callback_data="schedule_wizard:cancel_input")],
    ])
    await query.message.edit_text("Введите время ежедневного запуска в формате <code>HH:MM</code>, например <code>12:30</code>.", reply_markup=keyboard, parse_mode="HTML")


@dp.message(ScheduleWizard.waiting_for_time)
async def schedule_wizard_receive_time(message: Message, state: FSMContext) -> None:
    if not _is_admin(message):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    import re

    value = (message.text or "").strip()
    match = re.fullmatch(r"([01][0-9]|2[0-3]):([0-5][0-9])", value)
    if match is None:
        await _edit_state_message(state, "Не распознал время. Введите его как <code>HH:MM</code>, например <code>08:45</code>.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="↩️ Назад", callback_data="schedule_wizard:cancel_input")]]), parse_mode="HTML")
        return
    value = f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"
    data = await state.get_data()
    times = sorted(set(data["times"] + [value]))
    await state.update_data(times=times)
    await state.set_state(None)
    await _edit_state_message(state, _schedule_draft_text(data["mode"], times, data["intervals"]), reply_markup=_schedule_draft_keyboard(data["mode"], times, data["intervals"]), parse_mode="HTML")


@dp.callback_query(lambda query: query.data == "schedule_wizard:add_interval")
async def callback_schedule_wizard_add_interval(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.set_state(ScheduleWizard.waiting_for_interval)
    await state.update_data(ui_chat_id=query.message.chat.id, ui_message_id=query.message.message_id)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="↩️ Назад к расписанию", callback_data="schedule_wizard:cancel_input")],
    ])
    await query.message.edit_text("Как часто опрашивать API? Введите интервал, например <code>1h</code> или <code>90m</code> (минимум 1m).", reply_markup=keyboard, parse_mode="HTML")


@dp.message(ScheduleWizard.waiting_for_interval)
async def schedule_wizard_receive_interval(message: Message, state: FSMContext) -> None:
    if not _is_admin(message):
        await state.clear()
        await message.answer("⛔ Доступ запрещён.")
        return
    minutes = _parse_schedule_interval((message.text or "").strip())
    if minutes is None:
        await _edit_state_message(state, "Не распознал интервал. Введите, например, <code>1h</code> или <code>90m</code>.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="↩️ Назад", callback_data="schedule_wizard:cancel_input")]]), parse_mode="HTML")
        return
    data = await state.get_data()
    intervals = sorted(set(data["intervals"] + [minutes]))
    await state.update_data(intervals=intervals)
    await state.set_state(None)
    await _edit_state_message(state, _schedule_draft_text(data["mode"], data["times"], intervals), reply_markup=_schedule_draft_keyboard(data["mode"], data["times"], intervals), parse_mode="HTML")


@dp.callback_query(lambda query: query.data == "schedule_wizard:cancel_input")
async def callback_schedule_wizard_cancel_input(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await state.set_state(None)
    data = await state.get_data()
    await query.message.edit_text(_schedule_draft_text(data["mode"], data["times"], data["intervals"]), reply_markup=_schedule_draft_keyboard(data["mode"], data["times"], data["intervals"]), parse_mode="HTML")


@dp.callback_query(lambda query: query.data == "schedule_wizard:remove_time")
async def callback_schedule_wizard_remove_time(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    data = await state.get_data()
    rows = [[InlineKeyboardButton(text=f"🗑 {value}", callback_data=f"schedule_wizard:drop_time:{value}")] for value in data["times"]]
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="schedule_wizard:back_draft")])
    await query.message.edit_text("Выберите дополнительное время для удаления (формат HH:MM, например 12:30):", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@dp.callback_query(lambda query: query.data and query.data.startswith("schedule_wizard:drop_time:"))
async def callback_schedule_wizard_drop_time(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    value = query.data.rsplit(":", 1)[1]
    data = await state.get_data()
    times = [item for item in data["times"] if item != value]
    await state.update_data(times=times)
    await query.answer()
    await _show_schedule_draft(query.message, state)


@dp.callback_query(lambda query: query.data == "schedule_wizard:remove_interval")
async def callback_schedule_wizard_remove_interval(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    data = await state.get_data()
    rows = [[InlineKeyboardButton(text=f"🗑 {_format_schedule_interval(int(value))}", callback_data=f"schedule_wizard:drop_interval:{value}")] for value in data["intervals"]]
    rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="schedule_wizard:back_draft")])
    await query.message.edit_text("Выберите интервал для удаления:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@dp.callback_query(lambda query: query.data and query.data.startswith("schedule_wizard:drop_interval:"))
async def callback_schedule_wizard_drop_interval(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    value = int(query.data.rsplit(":", 1)[1])
    data = await state.get_data()
    intervals = [item for item in data["intervals"] if int(item) != value]
    await state.update_data(intervals=intervals)
    await query.answer()
    await _show_schedule_draft(query.message, state)


@dp.callback_query(lambda query: query.data == "schedule_wizard:back_draft")
async def callback_schedule_wizard_back_draft(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    await _show_schedule_draft(query.message, state)


@dp.callback_query(lambda query: query.data == "schedule_wizard:save")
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
    await _schedule_changed()
    await query.answer("Расписание сохранено")
    await query.message.edit_text("✅ Расписание сохранено и применено без перезапуска.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 К настройкам расписания", callback_data="settings:schedule")],
        [InlineKeyboardButton(text="⚙️ В настройки бота", callback_data="settings:bot_admin")],
    ]))


@dp.callback_query(lambda query: query.data == "schedule_wizard:default")
async def callback_schedule_wizard_default(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await reset_price_schedule()
    await state.clear()
    await _schedule_changed()
    await query.answer("Расписание по умолчанию восстановлено")
    await query.message.edit_text("✅ Возвращено расписание: 09:00, 15:00 и 21:00 (Самара).", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 К настройкам расписания", callback_data="settings:schedule")],
    ]))


@dp.callback_query(lambda query: query.data == "schedule_wizard:cancel")
async def callback_schedule_wizard_cancel(query: CallbackQuery, state: FSMContext) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await state.clear()
    await query.answer("Изменения отменены")
    await query.message.edit_text("Настройка расписания отменена. Сохранённое расписание не изменилось.", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 К настройкам расписания", callback_data="settings:schedule")],
    ]))


@dp.callback_query(lambda query: query.data and query.data.startswith("settings:notifications:"))
async def callback_notifications(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None:
        return
    await query.answer()
    command_message_id = int(query.data.rsplit(":", 1)[1])
    await _show_notifications(query.message, query.from_user.id, command_message_id)


@dp.callback_query(lambda query: query.data and query.data.startswith("settings:back:"))
async def callback_settings_back(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None:
        return
    await query.answer()
    await query.message.edit_text(
        "⚙️ <b>Настройки</b>",
        reply_markup=_settings_keyboard(query.from_user.id == settings.ADMIN_USER_ID, int(query.data.rsplit(":", 1)[1])),
        parse_mode="HTML",
    )


@dp.callback_query(lambda query: query.data and query.data.startswith("settings:close:"))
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
        try:
            await bot.delete_message(chat_id, message_id)
        except Exception:
            logging.exception("Не удалось удалить сообщение %s (%s)", message_id, label)


@dp.callback_query(lambda query: query.data and query.data.startswith("notify:mode:"))
async def callback_notification_mode(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None or query.data is None:
        return
    _, _, mode, command_id = query.data.split(":", 3)
    setting = await get_notification_settings(query.from_user.id)
    selected = json.loads(setting.selected_crystals)
    await update_notification_settings(query.from_user.id, mode, selected)
    await query.answer("Настройки сохранены")
    await _show_notifications(query.message, query.from_user.id, int(command_id))


@dp.callback_query(lambda query: query.data and query.data.startswith("notify:toggle:"))
async def callback_notification_crystal(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None or query.data is None:
        return
    _, _, color, command_id = query.data.split(":", 3)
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


@dp.message(Command("get_crystal_price"))
async def cmd_get_crystal_price(message: Message) -> None:
    """Получает актуальные цены на кристаллы (из БД или API)."""
    # Проверяем, нужно ли запрашивать API
    if await is_price_outdated():
        async with api_update_lock:
            if await is_price_outdated():
                await message.answer("⏳ Данные устарели, запрашиваю API...")
                previous_obj = await get_last_price()
                current_prices = await mines_api.get_crystal_prices()
                deltas = calculate_deltas(current_prices, snapshot_to_dict(previous_obj))
                await save_price(current_prices)
                last_update_time = datetime.now(tz.utc)
            else:
                recent_prices = await get_recent_prices(2)
                current_prices_obj = recent_prices[0]
                current_prices = snapshot_to_dict(current_prices_obj)
                deltas = calculate_deltas(
                    current_prices,
                    snapshot_to_dict(recent_prices[1]) if len(recent_prices) > 1 else None,
                )
                last_update_time = current_prices_obj.timestamp
    else:
        recent_prices = await get_recent_prices(2)
        current_prices_obj = recent_prices[0]
        current_prices = snapshot_to_dict(current_prices_obj)
        deltas = calculate_deltas(current_prices, snapshot_to_dict(recent_prices[1]) if len(recent_prices) > 1 else None)
        last_update_time = current_prices_obj.timestamp
    
    # Форматируем время в читаемый вид (UTC+4 для Самары)
    samara_tz = ZoneInfo("Europe/Samara")
    formatted_time = last_update_time.astimezone(samara_tz).strftime("%d.%m.%Y %H:%M:%S")
    
    # Формируем сообщение с русскими названиями
    report_lines = format_price_lines(current_prices, deltas)
    
    msg = f"📊 <b>Текущие цены на кристаллы:</b>\n"
    msg += "\n".join(report_lines)
    msg += f"\n\n🕐 <b>Последнее обновление:</b> {formatted_time} (Самара)"
    
    await message.answer(msg, parse_mode="HTML")


@dp.message(Command("set_history_start"))
async def cmd_set_history_start(message: Message) -> None:
    if not _is_admin(message):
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


@dp.message(Command("set_cache_ttl"))
async def cmd_set_cache_ttl(message: Message) -> None:
    if not _is_admin(message):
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
        await message.answer("✅ Кеширование отключено. Цены будут запрашиваться заново при каждом запросе и запуске.")
    else:
        await message.answer(f"✅ Срок актуальности кеша установлен: {value}.")


@dp.message(Command("get_history_start"))
async def cmd_get_history_start(message: Message) -> None:
    value = await get_history_start()
    if value is None:
        await message.answer("📅 Ограничение истории не установлено. Учитывается вся доступная история.")
    else:
        selected = date.fromisoformat(value)
        await message.answer(f"📅 История цен учитывается с {selected:%d.%m.%Y} 00:00 (Самара).")


@dp.message(Command("reset_history_start"))
async def cmd_reset_history_start(message: Message) -> None:
    if not _is_admin(message):
        await message.answer("⛔ Доступ запрещён.")
        return

    await reset_history_start()
    await message.answer("✅ Ограничение сброшено. Теперь учитывается вся доступная история.")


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

    await _register_bot_commands()
    logging.info("Планировщик цен запущен (Europe/Samara)")
    logging.info("База данных инициализирована. Запуск бота...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
