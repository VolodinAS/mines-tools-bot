import logging

from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeChatMember

from app.config import settings
from app.runtime import bot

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


async def register_bot_commands() -> None:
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
