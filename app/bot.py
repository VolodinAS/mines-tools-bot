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
    ensure_notification_settings,
    get_notification_settings,
    init_db,
    is_price_outdated,
    reset_history_start,
    save_price,
    set_history_start,
    set_price_cache_ttl_seconds,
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

ADMIN_ONLY_BOT_COMMANDS = [
    BotCommand(command="set_history_start", description="Установить начало истории"),
    BotCommand(command="reset_history_start", description="Сбросить начало истории"),
    BotCommand(command="set_cache_ttl", description="Настроить срок кеша цен"),
]

BOT_COMMANDS = PUBLIC_BOT_COMMANDS + ADMIN_ONLY_BOT_COMMANDS


def _is_admin(message: Message) -> bool:
    return bool(message.from_user and message.from_user.id == settings.ADMIN_USER_ID)


CRYSTAL_LABELS = {
    "green": "🟢 Зеленый",
    "blue": "🔵 Синий",
    "red": "🔴 Красный",
    "violet": "🟣 Фиолетовый",
    "white": "⚪ Белый",
    "cyan": "🩵 Голубой",
}


def _settings_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔔 Оповещения", callback_data="settings:notifications")],
    ])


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
    """Register public commands globally and admin commands in the admin chat."""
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
        await bot.set_my_commands(BOT_COMMANDS, scope=scope)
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
    await message.answer("⚙️ <b>Настройки</b>", reply_markup=_settings_keyboard(), parse_mode="HTML")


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
    await query.message.edit_text("⚙️ <b>Настройки</b>", reply_markup=_settings_keyboard(), parse_mode="HTML")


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

    # Импортируем планировщик после создания bot/dispatcher и внутри работающего
    # event loop. Декоратор aiocron при импорте регистрирует задачу расписания;
    # без этого app.scheduler никогда не загружался и автоматических проверок не было.
    import app.scheduler  # noqa: F401

    await _register_bot_commands()
    logging.info("Планировщик цен запущен: 09:00, 15:00, 21:00 (Europe/Samara)")
    logging.info("База данных инициализирована. Запуск бота...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
