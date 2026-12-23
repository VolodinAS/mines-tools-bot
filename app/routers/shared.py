from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.config import settings
from app.runtime import bot


def is_admin(message: Message) -> bool:
    return bool(message.from_user and message.from_user.id == settings.ADMIN_USER_ID)


async def edit_state_message(state: FSMContext, text: str, **kwargs) -> None:
    data = await state.get_data()
    await bot.edit_message_text(
        chat_id=data["ui_chat_id"],
        message_id=data["ui_message_id"],
        text=text,
        **kwargs,
    )
