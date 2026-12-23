"""Exercise the actual /settings keyboards through aiogram without network access."""

import json
import os
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from aiogram.types import Update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

with patch.dict(
    os.environ,
    DEBUG="false",
    DATABASE_URL="sqlite+aiosqlite:///:memory:",
    BOT_TOKEN="123:fake",
    ADMIN_USER_ID="1",
    ADMIN_CHAT_ID="1",
    MINES_API_TOKEN="fake",
):
    from app import database as db
    from app.bot import bot, dp, mines_api
    from app.config import settings
    from app.scheduler import schedule_changed


class SettingsTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        self.enterContext(patch.object(db, "engine", engine))
        self.enterContext(
            patch.object(db, "AsyncSessionLocal", async_sessionmaker(engine, expire_on_commit=False))
        )
        self.enterContext(patch.object(settings, "ADMIN_USER_ID", 1))
        self.enterContext(
            patch.object(mines_api, "get_crystal_prices", side_effect=AssertionError("Unexpected API call"))
        )
        self.request = self.enterContext(patch.object(bot.session, "make_request", AsyncMock(return_value=True)))
        self.addCleanup(schedule_changed.clear)
        await db.init_db()
        self.user = {"id": 1, "is_bot": False, "first_name": "Test"}
        self.command = {
            "message_id": 7,
            "chat": {"id": 1, "type": "private"},
            "date": 1700000000,
            "from": self.user,
            "text": "/settings",
        }
        self.card = dict(self.command, message_id=11, reply_to_message=self.command, text="Menu")
        self.card["from"] = {"id": bot.id, "is_bot": True, "first_name": "Bot"}
        self.state = dp.fsm.get_context(bot=bot, chat_id=1, user_id=1)
        self.addAsyncCleanup(self.state.clear)
        await self.open_menu()

    async def open_menu(self):
        await dp.feed_update(bot, Update(update_id=1, message=self.command))
        self.screen = self.request.await_args.args[1]
        assert self.screen.reply_parameters.message_id == 7

    @property
    def buttons(self):
        return [b.callback_data for row in self.screen.reply_markup.inline_keyboard for b in row]

    async def click(self, data, *, edit=True, forged=False):
        if not forged:
            self.assertIn(data, self.buttons)
        self.request.reset_mock()
        await dp.feed_update(
            bot,
            Update(
                update_id=2,
                callback_query={
                    "id": "1",
                    "from": self.user,
                    "message": self.card,
                    "chat_instance": "1",
                    "data": data,
                },
            ),
        )
        methods = [c.args[1] for c in self.request.await_args_list]
        replies = [m for m in methods if m.__api_method__ == "answerCallbackQuery"]
        self.assertEqual(len(replies), 1, data)
        edits = [m for m in methods if m.__api_method__ == "editMessageText"]
        self.assertEqual(len(edits), int(edit), data)
        assert not any(m.__api_method__ == "sendMessage" for m in methods)
        if edit:
            self.screen = edits[0]
            assert self.screen.message_id == 11
        return replies[0]

    async def path(self, actions):
        """Use unique button suffixes, '-' for the last button and '=' for text input."""
        for action in actions.split():
            if action.startswith("="):
                self.request.reset_mock()
                await dp.feed_update(
                    bot, Update(update_id=3, message=dict(self.command, message_id=12, text=action[1:]))
                )
                assert self.request.await_count == 1, action
                self.screen = self.request.await_args.args[1]
                assert self.screen.__api_method__ == "editMessageText" and self.screen.message_id == 11
            elif action == "-":
                await self.click(self.buttons[-1])
            else:
                matches = [d for d in self.buttons if d.endswith(":" + action)]
                assert len(matches) == 1, (action, self.buttons)
                await self.click(matches[0])

    async def test_notifications(self):
        await self.path("notifications:7")
        await self.click("notify:mode:all:7", edit=False)
        for mode in ["none", "special", "all"]:
            await self.path(mode + ":7")
            assert (await db.get_notification_settings(1)).notification_mode == mode
            if mode == "special":
                for color in ["green", "blue", "red", "violet", "white", "cyan"]:
                    for expected in [True, False]:
                        await self.path(color + ":7")
                        selected = json.loads((await db.get_notification_settings(1)).selected_crystals)
                        assert (color in selected) == expected
            await self.path("- notifications:7")

    async def test_navigation_and_close(self):
        await self.path("bot_admin bot_other - schedule - - notifications:7 -")
        await self.click("settings:close:7", edit=False)
        assert [c.args[1].message_id for c in self.request.await_args_list[-2:]] == [11, 7]

    async def test_close_when_menu_deletion_fails(self):
        self.request.side_effect = [True, RuntimeError("Delete denied"), True]
        with self.assertLogs(level="ERROR"):
            await self.click("settings:close:7", edit=False)
        assert self.request.await_args.args[1].message_id == 7

    async def test_legacy_menu_without_command(self):
        await self.path("bot_admin")
        self.card.pop("reply_to_message")
        await self.path("-")
        await self.click("settings:close:0", edit=False)
        assert self.request.await_count == 2
        assert self.request.await_args.args[1].message_id == 11

    async def test_normal_user(self):
        self.user["id"] = 2
        await self.open_menu()
        assert "settings:bot_admin" not in self.buttons
        await self.path("notifications:7 none:7 -")
        assert (await db.get_notification_settings(2)).notification_mode == "none"
        assert (await db.get_notification_settings(1)).notification_mode == "all"
        for action in [
            "settings:bot_admin",
            "settings:schedule",
            "settings:bot_other",
            "bot_settings:history_reset",
            "bot_settings:ttl_off",
            "schedule_wizard:default",
        ]:
            assert (await self.click(action, edit=False, forged=True)).show_alert

    async def test_history(self):
        await self.path("bot_admin bot_other")
        await self.click("bot_settings:history_reset", edit=False)
        for actions in ["history -", "history =bad -", "history =2099-01-01 -", "history =2020-01-01 -"]:
            await self.path(actions)
            assert await db.get_history_start() is None
            assert await self.state.get_state() is None
        await self.path("history =bad =2021-01-01")
        assert await db.get_history_start() is None
        await self.path("2021-01-01")
        assert await db.get_history_start() == "2021-01-01"
        await self.path("history_reset")
        assert await db.get_history_start() is None

    async def test_cache(self):
        await self.path("bot_admin bot_other")
        for actions in ["ttl -", "ttl ttl_custom -", "ttl ttl_custom =bad -", "ttl =59s -"]:
            await self.path(actions)
            assert await db.get_price_cache_ttl_seconds() == 21600
            assert await self.state.get_state() is None
        for action, seconds in [
            ("1m", 60),
            ("5m", 300),
            ("1h", 3600),
            ("ttl_custom =2h", 7200),
            ("=0", 0),
            ("=90s", 90),
            ("=60s", 60),
        ]:
            await self.path(f"ttl {action} -")
            assert await db.get_price_cache_ttl_seconds() == seconds
        await self.path("ttl_off")
        assert await db.get_price_cache_ttl_seconds() == 0
        await self.click("bot_settings:ttl_off", edit=False)

    async def test_schedule(self):
        await self.path("bot_admin schedule start - schedule start replace")
        assert (await self.click("schedule_wizard:save", edit=False)).show_alert
        for kind in ["time", "interval"]:
            await self.path(f"add_{kind} - add_{kind} =bad - remove_{kind} -")
            assert await self.state.get_state() is None
        await self.path("add_time =12:30 add_interval =1h add_interval =60m remove_time - remove_interval -")
        default = {"mode": "default", "times": [], "intervals": []}
        assert await db.get_price_schedule() == default
        assert not schedule_changed.is_set()
        await self.path("save")
        assert schedule_changed.is_set()
        assert await db.get_price_schedule() == {"mode": "replace", "times": ["12:30"], "intervals": [60]}
        await self.path("schedule start default remove_time 12:30 remove_interval 60 save")
        assert await db.get_price_schedule() == default
        await self.path("bot_admin schedule start default add_time =08:00 cancel schedule")
        assert await db.get_price_schedule() == default
        await self.path("start default add_time =08:00 save schedule default schedule - -")
        assert await db.get_price_schedule() == default

    async def test_expired_buttons(self):
        await self.path("bot_admin schedule start default add_time")
        await self.open_menu()
        assert await self.state.get_state() is None
        for action in [
            "bot_settings:ttl_preset:1m",
            "bot_settings:history_save:2020-01-01",
            "schedule_wizard:add_time",
            "schedule_wizard:remove_interval",
            "schedule_wizard:save",
            "schedule_wizard:cancel_input",
        ]:
            assert (await self.click(action, edit=False, forged=True)).show_alert
        assert await db.get_history_start() is None
        assert await db.get_price_cache_ttl_seconds() == 21600
