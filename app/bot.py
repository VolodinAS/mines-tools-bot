import asyncio
import json
import logging
from datetime import date, datetime, time, timezone as tz
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher
from aiogram.filters import Command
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


def _settings_keyboard(is_admin: bool = False) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="🔔 Оповещения", callback_data="settings:notifications")]]
    if is_admin:
        rows.append([InlineKeyboardButton(text="🛠 Настройки бота", callback_data="settings:bot_admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _notifications_keyboard(mode: str, selected: list[str]) -> InlineKeyboardMarkup:
    def mark(value: str) -> str:
        return "✅ " if mode == value else "⬜ "

    rows = [
        [InlineKeyboardButton(text=mark("all") + "Любые изменения", callback_data="notify:mode:all")],
        [InlineKeyboardButton(text=mark("none") + "Не оповещать", callback_data="notify:mode:none")],
        [InlineKeyboardButton(text=mark("special") + "Особые изменения", callback_data="notify:mode:special")],
    ]
    if mode == "special":
        for color, label in CRYSTAL_LABELS.items():
            prefix = "✅ " if color in selected else "⬜ "
            rows.append([InlineKeyboardButton(text=prefix + label, callback_data=f"notify:toggle:{color}")])
        rows.append([InlineKeyboardButton(text="↩️ Назад", callback_data="settings:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_notifications(target, user_id: int) -> None:
    setting = await get_notification_settings(user_id)
    selected = json.loads(setting.selected_crystals)
    text = "🔔 <b>Оповещения</b>\n\nВыберите режим уведомлений."
    if setting.notification_mode == "special":
        names = ", ".join(CRYSTAL_LABELS[color] for color in selected) or "кристаллы не выбраны"
        text += f"\n\nРост выбранных: {names}"
    await target.edit_text(text, reply_markup=_notifications_keyboard(setting.notification_mode, selected), parse_mode="HTML")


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
    await message.answer("⚙️ <b>Настройки</b>", reply_markup=_settings_keyboard(is_admin), parse_mode="HTML")


@dp.callback_query(lambda query: query.data == "settings:bot_admin")
async def callback_bot_admin_settings(query: CallbackQuery) -> None:
    if query.from_user.id != settings.ADMIN_USER_ID or query.message is None:
        await query.answer("Доступ запрещён", show_alert=True)
        return
    await query.answer()
    text = (
        "🛠 <b>Настройки бота</b>\n\n"
        "Команды доступны только администратору. Отправьте нужную команду сообщением:\n\n"
        "<b>История цен</b>\n"
        "<code>/set_history_start 2026-01-01</code> — задать дату начала истории\n"
        "<code>/reset_history_start</code> — учитывать всю историю\n\n"
        "<b>Срок кеша</b>\n"
        "<code>/set_cache_ttl 5h</code> — пример срока; доступны h, m, s, минимум 1m, 0 отключает кеш\n\n"
        "<b>Расписание опроса</b>\n"
        "<code>/schedule_show</code> — показать расписание\n"
        "<code>/schedule_add_time 12:30</code> — добавить ежедневное время\n"
        "<code>/schedule_add_interval 2h</code> — добавить интервал\n"
        "<code>/schedule_remove_time 12:30</code> — удалить время\n"
        "<code>/schedule_remove_interval 2h</code> — удалить интервал\n"
        "<code>/schedule_replace</code> — оставить пользовательское расписание\n"
        "<code>/schedule_use_default</code> — вернуть 09:00, 15:00, 21:00"
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="↩️ Назад", callback_data="settings:back")],
    ])
    await query.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")


@dp.callback_query(lambda query: query.data == "settings:notifications")
async def callback_notifications(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None:
        return
    await query.answer()
    await _show_notifications(query.message, query.from_user.id)


@dp.callback_query(lambda query: query.data == "settings:back")
async def callback_settings_back(query: CallbackQuery) -> None:
    if query.message is None:
        return
    await query.answer()
    await query.message.edit_text(
        "⚙️ <b>Настройки</b>",
        reply_markup=_settings_keyboard(query.from_user.id == settings.ADMIN_USER_ID),
        parse_mode="HTML",
    )


@dp.callback_query(lambda query: query.data and query.data.startswith("notify:mode:"))
async def callback_notification_mode(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None or query.data is None:
        return
    mode = query.data.rsplit(":", 1)[1]
    setting = await get_notification_settings(query.from_user.id)
    selected = json.loads(setting.selected_crystals)
    await update_notification_settings(query.from_user.id, mode, selected)
    await query.answer("Настройки сохранены")
    await _show_notifications(query.message, query.from_user.id)


@dp.callback_query(lambda query: query.data and query.data.startswith("notify:toggle:"))
async def callback_notification_crystal(query: CallbackQuery) -> None:
    if query.from_user is None or query.message is None or query.data is None:
        return
    color = query.data.rsplit(":", 1)[1]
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
    await _show_notifications(query.message, query.from_user.id)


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
