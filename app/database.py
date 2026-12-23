from datetime import datetime, timedelta, timezone as tz
import json

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.models import Base, BotSetting, CrystalPrice, UserNotificationSetting
from app.price_periods import to_utc_naive


engine = create_async_engine(settings.database_url, echo=False)
AsyncSessionLocal = async_sessionmaker(bind=engine, expire_on_commit=False)

DEFAULT_PRICE_TTL_SECONDS = 6 * 60 * 60
PRICE_TTL_SETTING_KEY = "price_cache_ttl_seconds"
SCHEDULE_MODE_KEY = "price_schedule_mode"
SCHEDULE_TIMES_KEY = "price_schedule_times"
SCHEDULE_INTERVALS_KEY = "price_schedule_intervals"


async def init_db() -> None:
    """Создаёт таблицы в БД при первом запуске."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_last_price() -> CrystalPrice | None:
    """Возвращает последнюю записанную запись о ценах."""
    async with AsyncSessionLocal() as session:
        stmt = select(CrystalPrice).order_by(CrystalPrice.timestamp.desc()).limit(1)
        result = await session.execute(stmt)
        return result.scalar_one_or_none()


async def get_recent_prices(limit: int = 2) -> list[CrystalPrice]:
    """Return the newest price snapshots, newest first."""
    async with AsyncSessionLocal() as session:
        stmt = select(CrystalPrice).order_by(CrystalPrice.timestamp.desc()).limit(limit)
        result = await session.execute(stmt)
        return list(result.scalars().all())


async def get_price_history(start=None, end=None) -> list[CrystalPrice]:
    """Return price snapshots for an optional half-open UTC interval."""
    async with AsyncSessionLocal() as session:
        stmt = select(CrystalPrice)
        if start is not None:
            stmt = stmt.where(CrystalPrice.timestamp >= to_utc_naive(start))
        if end is not None:
            stmt = stmt.where(CrystalPrice.timestamp < to_utc_naive(end))
        stmt = stmt.order_by(CrystalPrice.timestamp.asc(), CrystalPrice.id.asc())
        result = await session.execute(stmt)
        return list(result.scalars().all())


async def is_price_outdated() -> bool:
    """Проверяет актуальность последней цены согласно сохранённому TTL."""
    ttl_seconds = await get_price_cache_ttl_seconds()
    if ttl_seconds == 0:
        return True
    last_price = await get_last_price()
    if last_price is None:
        return True
    
    now = datetime.now(tz.utc)
    cutoff_time = now - timedelta(seconds=ttl_seconds)
    
    # СТРАХОВКА: если в БД записано naive-время, делаем его aware (предполагая, что это UTC)
    last_ts = last_price.timestamp
    if last_ts.tzinfo is None:
        last_ts = last_ts.replace(tzinfo=tz.utc)
    
    return last_ts < cutoff_time


async def get_price_cache_ttl_seconds() -> int:
    async with AsyncSessionLocal() as session:
        setting = await session.get(BotSetting, PRICE_TTL_SETTING_KEY)
    return int(setting.value) if setting is not None else DEFAULT_PRICE_TTL_SECONDS


async def set_price_cache_ttl_seconds(value: int) -> None:
    async with AsyncSessionLocal() as session:
        setting = await session.get(BotSetting, PRICE_TTL_SETTING_KEY)
        if setting is None:
            session.add(BotSetting(key=PRICE_TTL_SETTING_KEY, value=str(value)))
        else:
            setting.value = str(value)
        await session.commit()


async def _get_bot_setting(key: str, default: str) -> str:
    async with AsyncSessionLocal() as session:
        setting = await session.get(BotSetting, key)
    return setting.value if setting is not None else default


async def _set_bot_setting(key: str, value: str) -> None:
    async with AsyncSessionLocal() as session:
        setting = await session.get(BotSetting, key)
        if setting is None:
            session.add(BotSetting(key=key, value=value))
        else:
            setting.value = value
        await session.commit()


async def get_price_schedule() -> dict[str, object]:
    """Return schedule mode, explicit times, and interval minutes."""
    mode = await _get_bot_setting(SCHEDULE_MODE_KEY, "default")
    times_raw = await _get_bot_setting(SCHEDULE_TIMES_KEY, "[]")
    intervals_raw = await _get_bot_setting(SCHEDULE_INTERVALS_KEY, "[]")
    return {
        "mode": mode if mode in {"default", "replace"} else "default",
        "times": json.loads(times_raw),
        "intervals": json.loads(intervals_raw),
    }


async def add_price_schedule_rule(rule_type: str, value: str | int) -> None:
    key = SCHEDULE_TIMES_KEY if rule_type == "time" else SCHEDULE_INTERVALS_KEY
    async with AsyncSessionLocal() as session:
        setting = await session.get(BotSetting, key)
        values = json.loads(setting.value) if setting is not None else []
        if value not in values:
            values.append(value)
        serialized = json.dumps(sorted(values), separators=(",", ":"))
        if setting is None:
            session.add(BotSetting(key=key, value=serialized))
        else:
            setting.value = serialized
        await session.commit()


async def remove_price_schedule_rule(rule_type: str, value: str | int) -> bool:
    key = SCHEDULE_TIMES_KEY if rule_type == "time" else SCHEDULE_INTERVALS_KEY
    async with AsyncSessionLocal() as session:
        setting = await session.get(BotSetting, key)
        values = json.loads(setting.value) if setting is not None else []
        if value not in values:
            return False
        values.remove(value)
        if setting is None:
            return False
        setting.value = json.dumps(sorted(values), separators=(",", ":"))
        await session.commit()
        return True


async def set_price_schedule_mode(mode: str) -> None:
    await _set_bot_setting(SCHEDULE_MODE_KEY, mode)


async def save_price_schedule(mode: str, times: list[str], intervals: list[int]) -> None:
    """Atomically persist a complete user-edited schedule."""
    async with AsyncSessionLocal() as session:
        values = {
            SCHEDULE_MODE_KEY: mode,
            SCHEDULE_TIMES_KEY: json.dumps(sorted(set(times)), separators=(",", ":")),
            SCHEDULE_INTERVALS_KEY: json.dumps(sorted(set(intervals)), separators=(",", ":")),
        }
        for key, value in values.items():
            setting = await session.get(BotSetting, key)
            if setting is None:
                session.add(BotSetting(key=key, value=value))
            else:
                setting.value = value
        await session.commit()


async def reset_price_schedule() -> None:
    async with AsyncSessionLocal() as session:
        await session.execute(delete(BotSetting).where(BotSetting.key.in_((SCHEDULE_MODE_KEY, SCHEDULE_TIMES_KEY, SCHEDULE_INTERVALS_KEY))))
        await session.commit()


async def save_price(prices: dict[str, int]) -> None:
    """Сохраняет новые цены в базу данных."""
    async with AsyncSessionLocal() as session:
        new_price = CrystalPrice(
            green=prices.get("green", 0),
            blue=prices.get("blue", 0),
            red=prices.get("red", 0),
            violet=prices.get("violet", 0),
            white=prices.get("white", 0),
            cyan=prices.get("cyan", 0),
        )
        session.add(new_price)
        await session.commit()


async def get_max_prices(start, end) -> dict[str, int] | None:
    """Return per-crystal maxima for the half-open UTC interval [start, end)."""
    columns = ("green", "blue", "red", "violet", "white", "cyan")
    start_utc = to_utc_naive(start)
    end_utc = to_utc_naive(end)

    async with AsyncSessionLocal() as session:
        stmt = select(*(func.max(getattr(CrystalPrice, name)).label(name) for name in columns)).where(
            CrystalPrice.timestamp >= start_utc,
            CrystalPrice.timestamp < end_utc,
        )
        row = (await session.execute(stmt)).one()

    if row.green is None:
        return None
    return {name: int(getattr(row, name)) for name in columns}


async def get_all_time_max_prices(start=None) -> dict[str, int] | None:
    """Return per-crystal maxima, optionally starting at an inclusive datetime."""
    columns = ("green", "blue", "red", "violet", "white", "cyan")
    async with AsyncSessionLocal() as session:
        stmt = select(*(func.max(getattr(CrystalPrice, name)).label(name) for name in columns))
        if start is not None:
            stmt = stmt.where(CrystalPrice.timestamp >= to_utc_naive(start))
        row = (await session.execute(stmt)).one()

    if row.green is None:
        return None
    return {name: int(getattr(row, name)) for name in columns}


async def get_history_start() -> str | None:
    async with AsyncSessionLocal() as session:
        setting = await session.get(BotSetting, "history_start_date")
    return setting.value if setting else None


async def set_history_start(value: str) -> None:
    async with AsyncSessionLocal() as session:
        setting = await session.get(BotSetting, "history_start_date")
        if setting is None:
            session.add(BotSetting(key="history_start_date", value=value))
        else:
            setting.value = value
        await session.commit()


async def reset_history_start() -> None:
    async with AsyncSessionLocal() as session:
        await session.execute(delete(BotSetting).where(BotSetting.key == "history_start_date"))
        await session.commit()


async def ensure_notification_settings(user_id: int) -> UserNotificationSetting:
    async with AsyncSessionLocal() as session:
        setting = await session.get(UserNotificationSetting, user_id)
        if setting is None:
            setting = UserNotificationSetting(user_id=user_id)
            session.add(setting)
            await session.commit()
            await session.refresh(setting)
        return setting


async def get_notification_settings(user_id: int) -> UserNotificationSetting:
    return await ensure_notification_settings(user_id)


async def update_notification_settings(
    user_id: int, mode: str, selected_crystals: list[str]
) -> None:
    async with AsyncSessionLocal() as session:
        setting = await session.get(UserNotificationSetting, user_id)
        if setting is None:
            setting = UserNotificationSetting(user_id=user_id)
            session.add(setting)
        setting.notification_mode = mode
        setting.selected_crystals = json.dumps(selected_crystals, ensure_ascii=False)
        await session.commit()


async def get_all_notification_settings() -> list[UserNotificationSetting]:
    async with AsyncSessionLocal() as session:
        result = await session.execute(select(UserNotificationSetting))
        return list(result.scalars().all())
