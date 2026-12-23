import asyncio
import os
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
from aiogram.exceptions import (
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.methods import SendMessage
from aiohttp import ClientConnectorError

with patch.dict(
    os.environ,
    DEBUG="false",
    DATABASE_URL="sqlite+aiosqlite:///:memory:",
    BOT_TOKEN="123:fake",
    ADMIN_USER_ID="1",
    ADMIN_CHAT_ID="1",
    MINES_API_TOKEN="fake",
):
    from app import scheduler
    from app.retries import fetch_with_retries, send_notification


def connection_failure():
    error = TelegramNetworkError(method=SendMessage(chat_id=1, text="x"), message="DNS unavailable")
    key = SimpleNamespace(ssl=True, host="api.telegram.org", port=443)
    error.__cause__ = ClientConnectorError(key, OSError("DNS unavailable"))
    return error


class RetryTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sleep = self.enterContext(patch("app.retries.asyncio.sleep", AsyncMock()))
        self.enterContext(patch("app.retries.RETRY_DELAYS", (1, 2)))

    async def test_api_recovers_after_timeout(self):
        fetch = AsyncMock(side_effect=[httpx.ConnectTimeout("offline"), httpx.ReadTimeout("slow"), {"green": 22}])
        assert await fetch_with_retries(fetch) == {"green": 22}
        assert fetch.await_count == 3
        assert [c.args for c in self.sleep.await_args_list] == [(1,), (2,)]

    async def test_api_exhaustion(self):
        fetch = AsyncMock(side_effect=httpx.ConnectTimeout("offline"))
        with self.assertRaises(httpx.ConnectTimeout):
            await fetch_with_retries(fetch)
        assert fetch.await_count == 3

    async def test_api_permanent_failure_not_retried(self):
        error = httpx.HTTPStatusError(
            "unauthorized", request=httpx.Request("GET", "https://example.test"), response=httpx.Response(401)
        )
        fetch = AsyncMock(side_effect=error)
        with self.assertRaises(httpx.HTTPStatusError):
            await fetch_with_retries(fetch)
        fetch.assert_awaited_once()

    async def test_notification_connect_failure_retries_without_extra_send(self):
        send = AsyncMock(side_effect=[connection_failure(), object()])
        await send_notification(send, 1, "report")
        assert send.await_count == 2
        assert send.await_args_list[0] == send.await_args_list[1]

    async def test_notification_retry_limit(self):
        send = AsyncMock(side_effect=connection_failure())
        with self.assertRaises(TelegramNetworkError):
            await send_notification(send, 1, "report")
        assert send.await_count == 3

    async def test_ambiguous_timeout_not_duplicated(self):
        error = TelegramNetworkError(method=SendMessage(chat_id=1, text="x"), message="timeout")
        error.__cause__ = TimeoutError()
        send = AsyncMock(side_effect=error)
        with self.assertRaises(TelegramNetworkError):
            await send_notification(send, 1, "report")
        send.assert_awaited_once()
        self.sleep.assert_not_awaited()

    async def test_rate_limit(self):
        error = TelegramRetryAfter(method=SendMessage(chat_id=1, text="x"), message="limit", retry_after=15)
        send = AsyncMock(side_effect=[error, object()])
        await send_notification(send, 1, "report")
        self.sleep.assert_awaited_once_with(15)

    async def test_forbidden_not_retried(self):
        error = TelegramForbiddenError(method=SendMessage(chat_id=1, text="x"), message="blocked")
        send = AsyncMock(side_effect=error)
        with self.assertRaises(TelegramForbiddenError):
            await send_notification(send, 1, "report")
        send.assert_awaited_once()

    async def test_cancel_stops_retries(self):
        fetch = AsyncMock(side_effect=asyncio.CancelledError)
        with self.assertRaises(asyncio.CancelledError):
            await fetch_with_retries(fetch)
        self.sleep.assert_not_awaited()

    async def test_check_saves_once_and_keeps_other_subscribers(self):
        prices = dict(green=22, blue=65, red=44, violet=68, white=6, cyan=43)
        users = [SimpleNamespace(user_id=i, notification_mode="all", selected_crystals="[]") for i in [1, 2]]
        send = AsyncMock(side_effect=[connection_failure(), object(), object()])
        with (
            patch.object(
                scheduler.mines_api,
                "get_crystal_prices",
                AsyncMock(side_effect=[httpx.ConnectTimeout("offline"), prices]),
            ) as fetch,
            patch.object(scheduler, "get_last_price", AsyncMock(return_value=None)),
            patch.object(scheduler, "save_price", AsyncMock()) as save,
            patch.object(scheduler, "get_all_notification_settings", AsyncMock(return_value=users)),
            patch.object(scheduler.bot, "send_message", send),
        ):
            await scheduler.check_prices_task()
            assert fetch.await_count == 2
            save.assert_awaited_once_with(prices)
            assert send.await_count == 3
            assert sorted(c.args[0] for c in send.await_args_list) == [1, 1, 2]

    async def test_api_exhaustion_does_not_save_or_send(self):
        with (
            patch.object(
                scheduler.mines_api, "get_crystal_prices", AsyncMock(side_effect=httpx.ConnectTimeout("offline"))
            ),
            patch.object(scheduler, "save_price", AsyncMock()) as save,
            patch.object(scheduler.bot, "send_message", AsyncMock()) as send,
        ):
            await scheduler.check_prices_task()
            save.assert_not_awaited()
            send.assert_not_awaited()

    async def test_ambiguous_delivery_does_not_block_other_subscribers(self):
        prices = dict(green=22, blue=65, red=44, violet=68, white=6, cyan=43)
        users = [SimpleNamespace(user_id=i, notification_mode="all", selected_crystals="[]") for i in [1, 2]]
        error = TelegramNetworkError(method=SendMessage(chat_id=1, text="x"), message="timeout")
        error.__cause__ = TimeoutError()
        with (
            patch.object(scheduler.mines_api, "get_crystal_prices", AsyncMock(return_value=prices)),
            patch.object(scheduler, "get_last_price", AsyncMock(return_value=None)),
            patch.object(scheduler, "save_price", AsyncMock()) as save,
            patch.object(scheduler, "get_all_notification_settings", AsyncMock(return_value=users)),
            patch.object(scheduler.bot, "send_message", AsyncMock(side_effect=[error, object()])) as send,
        ):
            await scheduler.check_prices_task()
            save.assert_awaited_once()
            assert [c.args[0] for c in send.await_args_list] == [1, 2]
