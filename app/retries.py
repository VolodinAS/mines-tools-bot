"""Bounded retries for reads and notification delivery with known-safe outcomes."""

import asyncio
import logging

import httpx
from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter
from aiohttp import ClientConnectorError

RETRY_DELAYS = (30, 60, 120, 300, 600, 600)


async def fetch_with_retries(fetch):
    """Retry a read for up to about 30 minutes without repeating DB writes."""
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            return await fetch()
        except httpx.TransportError:
            if attempt == len(RETRY_DELAYS):
                raise
            delay = RETRY_DELAYS[attempt]
            logging.warning("Mines API network failure, retry %s in %ss", attempt + 1, delay)
            await asyncio.sleep(delay)


async def send_notification(send, user_id: int, text: str):
    """Retry only when Telegram certainly has not accepted the message.

    Timeouts and disconnects after connecting have an unknown delivery outcome.
    Bot API sendMessage has no idempotency key, so retrying these can duplicate.
    """
    for attempt in range(len(RETRY_DELAYS) + 1):
        try:
            return await send(user_id, text, parse_mode="HTML")
        except (TelegramNetworkError, TelegramRetryAfter) as error:
            safe = isinstance(error, TelegramRetryAfter) or isinstance(error.__cause__, ClientConnectorError)
            if not safe:
                logging.error("Notification delivery unknown for user %s, automatic resend suppressed", user_id)
                raise
            if attempt == len(RETRY_DELAYS):
                raise
            delay = RETRY_DELAYS[attempt]
            if isinstance(error, TelegramRetryAfter):
                delay = max(delay, error.retry_after)
            logging.warning("Notification not accepted for user %s, retry %s in %ss", user_id, attempt + 1, delay)
            await asyncio.sleep(delay)
