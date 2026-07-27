import asyncio
import html
import logging
import aiohttp
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import CommandObject
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, KeyboardButton, Message, ReplyKeyboardMarkup
from sqlalchemy import delete, func, or_, select, true, update

import database
from config import load_config
from keyboards import (
    BACK_BUTTON,
    CITIES,
    accepted_order_keyboard,
    admin_analysis_keyboard,
    admin_order_keyboard,
    admin_contacts_keyboard,
    admin_driver_keyboard,
    admin_driver_manage_keyboard,
    back_button,
    assistant_keyboard,
    broadcast_target_keyboard,
    channel_order_keyboard,
    channel_trip_keyboard,
    city_keyboard,
    city_country,
    complaint_reason_keyboard,
    completion_confirmation_keyboard,
    country_code,
    country_keyboard,
    date_keyboard,
    driver_services_keyboard,
    language_keyboard,
    location_keyboard,
    main_menu,
    max_price_keyboard,
    order_keyboard,
    passenger_order_keyboard,
    order_type_keyboard,
    opposite_country,
    phone_keyboard,
    price_keyboard,
    rating_keyboard,
    skip_keyboard,
    subscribe_keyboard,
    time_keyboard,
    tr_button,
    trip_select_keyboard,
    weather_keyboard,
    yes_no_keyboard,
)
from models import AppAdmin, Complaint, Driver, DriverPhoto, DriverTrip, Order, OrderLocation, OrderMessage, Rating, User, WeatherSubscription


router = Router()
config = load_config()
PRIMARY_ADMIN_ID = config.admin_ids[0] if config.admin_ids else None
NEGOTIABLE_TIME = "Келишилади"
PARCEL_PRICE_PER_KG_RUB = 200


class SubscriptionMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        if not config.channel_id:
            return await handler(event, data)

        user = getattr(event, "from_user", None)
        if not user:
            return await handler(event, data)

        if isinstance(event, CallbackQuery) and event.data.startswith("check_sub"):
            return await handler(event, data)

        bot: Bot = data["bot"]
        if await is_channel_member(bot, user.id):
            return await handler(event, data)

        text = (
            "Ботдан фойдаланиш учун аввал каналимизга аъзо бўлинг.\n\n"
            f"Канал: {config.channel_id}\n"
            "Аъзо бўлгач, ✅ Текшириш тугмасини босинг."
        )
        resume = None
        if isinstance(event, Message) and event.text:
            parts = event.text.split(maxsplit=1)
            if len(parts) == 2 and parts[0].startswith("/start"):
                candidate = parts[1].strip()
                if re.fullmatch(r"(?:trip|order)_\d+", candidate):
                    resume = candidate
        if isinstance(event, CallbackQuery):
            await event.answer("Аввал каналга аъзо бўлинг.", show_alert=True)
            await event.message.answer(text, reply_markup=subscribe_keyboard(config.channel_id, resume))
        elif isinstance(event, Message):
            await event.answer(text, reply_markup=subscribe_keyboard(config.channel_id, resume))
        return None


class RateLimitMiddleware(BaseMiddleware):
    def __init__(self) -> None:
        self.events: dict[int, deque[float]] = defaultdict(deque)

    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if not user:
            return await handler(event, data)

        now = time.monotonic()
        history = self.events[user.id]
        while history and now - history[0] > 60:
            history.popleft()
        recent_ten_seconds = sum(1 for timestamp in history if now - timestamp <= 10)
        if len(history) >= 40 or recent_ten_seconds >= 12:
            if isinstance(event, CallbackQuery):
                await event.answer("Жуда тез босаяпсиз. Бироз кутиб қайта урининг.", show_alert=True)
            elif isinstance(event, Message):
                await event.answer("Жуда кўп сўров юборилди. Бироз кутиб қайта урининг.")
            return None
        history.append(now)
        return await handler(event, data)


async def is_channel_member(bot: Bot, user_id: int) -> bool:
    if not config.channel_id:
        return True
    try:
        member = await bot.get_chat_member(config.channel_id, user_id)
    except Exception as exc:
        logging.warning("Kanal a'zoligi tekshirilmadi: %s", exc)
        return False
    if member.status in {"creator", "administrator", "member"}:
        return True
    return member.status == "restricted" and bool(getattr(member, "is_member", False))


class PassengerOrder(StatesGroup):
    phone = State()
    order_type = State()
    from_country = State()
    from_city = State()
    to_city = State()
    location = State()
    date = State()
    time = State()
    passengers_count = State()
    parcel_weight = State()
    has_female_passenger = State()
    roof_luggage = State()
    max_price = State()
    comment = State()


class DriverRegister(StatesGroup):
    phone = State()
    full_name = State()
    car_model = State()
    car_color = State()
    car_number = State()
    seats_count = State()
    car_front_photo = State()
    car_back_photo = State()
    car_side_photo = State()
    driver_license_photo = State()
    tech_passport_photo = State()


class DriverTripCreate(StatesGroup):
    from_country = State()
    from_city = State()
    to_city = State()
    date = State()
    time = State()
    client_time = State()
    available_seats = State()
    price_per_person = State()
    roof_luggage = State()
    has_female_passenger = State()
    comment = State()


class AdminBroadcast(StatesGroup):
    target = State()
    text = State()


class AdminSearch(StatesGroup):
    query = State()


class ComplaintFlow(StatesGroup):
    comment = State()


class HelpAssistant(StatesGroup):
    question = State()


class AdminAdd(StatesGroup):
    telegram_id = State()


class WeatherSetup(StatesGroup):
    location = State()


async def get_or_create_user(message: Message) -> User:
    return await get_or_create_telegram_user(message.from_user)


async def get_or_create_telegram_user(telegram_user: Any) -> User:
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(User).where(User.telegram_id == telegram_user.id)
        )
        user = result.scalar_one_or_none()
        if user:
            return user

        full_name = telegram_user.full_name or telegram_user.username or "Фойдаланувчи"
        user = User(telegram_id=telegram_user.id, full_name=full_name)
        session.add(user)
        await session.commit()
        await session.refresh(user)
        return user


def is_admin(telegram_id: int) -> bool:
    return telegram_id in config.admin_ids


async def load_persisted_admins() -> None:
    async with database.SessionLocal() as session:
        result = await session.execute(select(AppAdmin.telegram_id))
        for telegram_id in result.scalars().all():
            if telegram_id not in config.admin_ids:
                config.admin_ids.append(telegram_id)


WEATHER_URL = (
    "https://customer-api.open-meteo.com/v1/forecast"
    if config.weather_api_key else
    "https://api.open-meteo.com/v1/forecast"
)


async def fetch_weather(latitude: float, longitude: float) -> dict[str, Any]:
    params = {
        "latitude": latitude,
        "longitude": longitude,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "timezone": "auto",
        "forecast_days": 1,
    }
    if config.weather_api_key:
        params["apikey"] = config.weather_api_key
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(WEATHER_URL, params=params) as response:
            response.raise_for_status()
            return await response.json()


def weather_description(code: int, lang: str) -> str:
    if code == 0:
        return "Очиқ" if lang == "uz" else "Ясно"
    if code in {1, 2, 3}:
        return "Булутли" if lang == "uz" else "Облачно"
    if code in {45, 48}:
        return "Туман" if lang == "uz" else "Туман"
    if code in {51, 53, 55, 56, 57}:
        return "Майда ёмғир" if lang == "uz" else "Морось"
    if code in {61, 63, 65, 66, 67, 80, 81, 82}:
        return "Ёмғир" if lang == "uz" else "Дождь"
    if code in {71, 73, 75, 77, 85, 86}:
        return "Қор" if lang == "uz" else "Снег"
    if code in {95, 96, 99}:
        return "Момақалдироқ" if lang == "uz" else "Гроза"
    return "Ўзгарувчан" if lang == "uz" else "Переменная погода"


def format_weather(data: dict[str, Any], lang: str = "uz") -> str:
    current = data.get("current", {})
    daily = data.get("daily", {})
    code = int(current.get("weather_code", -1))
    maximum = (daily.get("temperature_2m_max") or ["-"])[0]
    minimum = (daily.get("temperature_2m_min") or ["-"])[0]
    rain_chance = (daily.get("precipitation_probability_max") or ["-"])[0]
    if lang == "ru":
        return (
            "🌤 <b>Погода в вашей локации</b>\n\n"
            f"{weather_description(code, lang)}\n"
            f"🌡 Сейчас: {current.get('temperature_2m', '-')} °C\n"
            f"🤲 Ощущается: {current.get('apparent_temperature', '-')} °C\n"
            f"💧 Влажность: {current.get('relative_humidity_2m', '-')}%\n"
            f"💨 Ветер: {current.get('wind_speed_10m', '-')} км/ч\n"
            f"📈 Сегодня: {minimum}…{maximum} °C\n"
            f"☔ Вероятность осадков: {rain_chance}%\n"
            "ℹ️ Источник: Open-Meteo"
        )
    return (
        "🌤 <b>Сиз турган жойдаги об-ҳаво</b>\n\n"
        f"{weather_description(code, lang)}\n"
        f"🌡 Ҳозир: {current.get('temperature_2m', '-')} °C\n"
        f"🤲 Ҳис қилиниши: {current.get('apparent_temperature', '-')} °C\n"
        f"💧 Намлик: {current.get('relative_humidity_2m', '-')}%\n"
        f"💨 Шамол: {current.get('wind_speed_10m', '-')} км/соат\n"
        f"📈 Бугун: {minimum}…{maximum} °C\n"
        f"☔ Ёғингарчилик эҳтимоли: {rain_chance}%\n"
        "ℹ️ Манба: Open-Meteo"
    )


async def get_user_language(telegram_id: int) -> str:
    async with database.SessionLocal() as session:
        result = await session.execute(select(User).where(User.telegram_id == telegram_id))
        user = result.scalar_one_or_none()
        return user.language if user and user.language in {"uz", "ru"} else "uz"


async def user_main_menu(telegram_id: int) -> ReplyKeyboardMarkup:
    lang = await get_user_language(telegram_id)
    return main_menu(is_admin(telegram_id), lang)


async def get_driver_status(telegram_id: int) -> str | None:
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(Driver)
            .join(User, Driver.user_id == User.id)
            .where(User.telegram_id == telegram_id)
        )
        driver = result.scalar_one_or_none()
        return driver.status if driver else None


async def answer_existing_driver_status(message: Message, telegram_id: int, lang: str) -> bool:
    status = await get_driver_status(telegram_id)
    if status == "active":
        text = (
            "Сиз ҳайдовчи сифатида тасдиқлангансиз.\n"
            "Йўналиш қўшиш учун менюдан фойдаланинг."
            if lang == "uz"
            else "Вы подтверждены как водитель.\n"
            "Используйте меню, чтобы добавить маршрут."
        )
        await message.answer(text, reply_markup=driver_menu(lang))
        return True
    if status == "pending":
        await message.answer(
            "Аризангиз админга юборилган. Тасдиқланишини кутинг."
            if lang == "uz"
            else "Ваша заявка отправлена админу. Ожидайте подтверждения."
        )
        return True
    return False


def is_yes(text: str | None) -> bool:
    return text in {"Ҳа", "Да", "Ha"}


def is_no(text: str | None) -> bool:
    return text in {"Йўқ", "Нет", "Yo'q"}


def is_skip_comment(text: str | None) -> bool:
    return text in {"Изоҳ йўқ", "Без комментария", "Izoh yo'q"}


def is_any_price(text: str | None) -> bool:
    return text in {"Фарқи йўқ", "Не важно", "Farqi yo'q"}


STATUS_LABELS = {
    "searching_driver": "Ҳайдовчи кутилмоқда",
    "accepted": "Қабул қилинган",
    "completed": "Якунланган",
    "cancelled": "Бекор қилинган",
    "rejected": "Рад этилган",
    "expired": "Муддати ўтган",
    "active": "Фаол",
    "pending": "Тасдиқ кутмоқда",
    "blocked": "Блокланган",
    "full": "Жой қолмаган",
    "disputed": "Шикоятли",
}

STATUS_LABELS_RU = {
    "searching_driver": "Поиск водителя",
    "accepted": "Принят",
    "completed": "Завершён",
    "cancelled": "Отменён",
    "rejected": "Отклонён",
    "expired": "Истёк",
    "active": "Активен",
    "pending": "На проверке",
    "blocked": "Заблокирован",
    "full": "Мест нет",
    "disputed": "Есть жалоба",
}

ROLE_LABELS = {
    "passenger": "Йўловчи",
    "driver": "Ҳайдовчи",
    "admin": "Админ",
}

ROLE_LABELS_RU = {
    "passenger": "Пассажир",
    "driver": "Водитель",
    "admin": "Админ",
}


def status_label(value: str | None, lang: str = "uz") -> str:
    labels = STATUS_LABELS_RU if lang == "ru" else STATUS_LABELS
    return labels.get(value or "", value or "-")


def role_label(value: str | None, lang: str = "uz") -> str:
    labels = ROLE_LABELS_RU if lang == "ru" else ROLE_LABELS
    return labels.get(value or "", value or "-")


def choice_label(value: str | None, lang: str = "uz") -> str:
    if value in {"Ha", "Ҳа", "Да"}:
        return "Да" if lang == "ru" else "Ҳа"
    if value in {"Yo'q", "Йўқ", "Нет"}:
        return "Нет" if lang == "ru" else "Йўқ"
    return value or "-"


def clean_int(text: str) -> int | None:
    digits = "".join(ch for ch in text if ch.isdigit())
    return int(digits) if digits else None


def clean_weight(text: str | None) -> float | None:
    if not text:
        return None
    normalized = text.lower().replace("кг", "").replace("kg", "").replace(",", ".").strip()
    try:
        return float(normalized)
    except ValueError:
        return None


def format_weight(weight: float | None) -> str:
    if weight is None:
        return "-"
    return f"{weight:g}"


def parse_date_choice(text: str | None) -> str | None:
    if not text:
        return None
    raw_text = text.strip()
    date_part = raw_text.split(" - ")[-1].strip() if " - " in raw_text else raw_text
    try:
        return datetime.strptime(date_part, "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None


def normalize_phone(text: str | None) -> str | None:
    if not text:
        return None
    digits = "".join(character for character in text if character.isdigit())
    if not 9 <= len(digits) <= 15:
        return None
    return f"+{digits}"


def normalize_time_choice(text: str | None) -> str | None:
    if not text:
        return None
    value = text.strip()
    if value in {"⚡ Шошилинч", "⚡ Срочно", "⚡ Srochniy", "🕐 Мижоз вақти", "🕐 Время клиента", "🕐 Klient vaqti"}:
        return value
    try:
        return datetime.strptime(value, "%H:%M").strftime("%H:%M")
    except ValueError:
        return None


def valid_text(text: str | None, minimum: int, maximum: int) -> str | None:
    value = (text or "").strip()
    return value if minimum <= len(value) <= maximum else None


def maps_link(latitude: float, longitude: float) -> str:
    return f"https://maps.google.com/?q={latitude},{longitude}"


def intro_text(lang: str | None = None) -> str:
    uz = (
        f"✨ Ассалому алайкум! {config.bot_name} ботига хуш келибсиз.\n\n"
        "🌍 Бу бот орқали 🇺🇿 Ўзбекистон ↔ 🇷🇺 Россия йўналишларида қулай сафар топишингиз мумкин.\n\n"
        "🚕 Йўловчилар буюртма қолдиради, 🚘 ҳайдовчилар эса ўз йўналишини жойлайди. "
        "Мос келган ҳайдовчи ва йўловчи бот орқали бир-бирини топади.\n\n"
        "🎁 Ҳайдовчилар учун йўналиш жойлаш ҳозирча бепул."
    )
    ru = (
        f"✨ Здравствуйте! Добро пожаловать в бот {config.bot_name}.\n\n"
        "🌍 Через этот бот можно найти удобную поездку по направлениям 🇺🇿 Узбекистан ↔ 🇷🇺 Россия.\n\n"
        "🚕 Пассажиры оставляют заказ, а 🚘 водители размещают свои маршруты. "
        "Подходящий водитель и пассажир находят друг друга через бот.\n\n"
        "🎁 Для водителей размещение маршрута пока бесплатно."
    )
    if lang == "uz":
        return uz
    if lang == "ru":
        return ru
    return f"{uz}\n\n---\n\n{ru}"


def time_match_condition(order_time: str):
    if order_time == NEGOTIABLE_TIME:
        return true()
    return or_(
        DriverTrip.time == order_time,
        DriverTrip.time == "🕐 Мижоз вақти",
        DriverTrip.time == "🕐 Время клиента",
        DriverTrip.time == "⚡ Шошилинч",
        DriverTrip.time == "⚡ Срочно",
        DriverTrip.time == "🕐 Klient vaqti",
        DriverTrip.time == "⚡ Srochniy",
        order_time in {"⚡ Шошилинч", "⚡ Срочно", "⚡ Srochniy"},
    )


def order_time_label(order_time: str, lang: str = "uz") -> str:
    if order_time == NEGOTIABLE_TIME:
        return "Ҳайдовчи билан келишилади" if lang == "uz" else "По договорённости с водителем"
    return order_time


def format_order_for_driver(order: Order, location: OrderLocation | None = None) -> str:
    location_text = ""
    if location:
        location_text = f"\n📍 Локация: {maps_link(location.latitude, location.longitude)}"
    is_parcel = getattr(order, "order_type", "passenger") == "parcel"
    type_line = "📦 <b>Почта/буюм юбориш</b>\n" if is_parcel else ""
    pax = f"👥 Йўловчи сони: <b>{order.passengers_count}</b>\n" if not is_parcel else ""
    price_line = (
        f"⚖️ Оғирлиги: <b>{format_weight(order.parcel_weight_kg)} кг</b>\n"
        f"💰 Почта нархи: <b>{order.parcel_price_rub} рубль</b> (1 кг = {PARCEL_PRICE_PER_KG_RUB} рубль)\n"
        if is_parcel
        else f"💰 Макс нарх: <b>{order.price_per_person or 'Фарқи ёқ'}</b>\n"
    )
    female_line = "👩 <b>Аёл йўловчи бор</b>\n" if getattr(order, "has_female_passenger", False) else ""
    return (
        f"🧾 <b>Буюртма #{order.id}</b>\n\n"
        f"{type_line}"
        f"{female_line}"
        f"🛣 Йўналиш: <b>{order.from_city} → {order.to_city}</b>\n"
        f"📅 Сана: <b>{order.date}</b>\n"
        f"🕘 Вақт: <b>{order_time_label(order.time)}</b>\n"
        f"{pax}"
        f"{price_line}"
        f"🧳 Том багаж керак: <b>{choice_label(order.roof_luggage)}</b>\n"
        f"💬 Изоҳ: <b>{order.comment or '-'}</b>"
        f"{location_text}"
    )


def format_order_for_channel(order: Order) -> str:
    is_parcel = getattr(order, "order_type", "passenger") == "parcel"
    type_line = "📦 <b>Почта/буюм юбориш</b>\n\n" if is_parcel else ""
    pax_line = f"👥 Йўловчи сони: <b>{order.passengers_count}</b>\n" if not is_parcel else ""
    price_line = (
        f"⚖️ Оғирлиги: <b>{format_weight(order.parcel_weight_kg)} кг</b>\n"
        f"💰 Почта нархи: <b>{order.parcel_price_rub} рубль</b> (1 кг = {PARCEL_PRICE_PER_KG_RUB} рубль)\n"
        if is_parcel
        else f"💰 Макс нарх: <b>{order.price_per_person or 'Фарқи ёқ'}</b>\n"
    )
    female_line = "👩 <b>Аёл йўловчи бор</b>\n" if getattr(order, "has_female_passenger", False) else ""
    order_title = "Почта буюртмаси" if is_parcel else "Йўловчи буюртмаси"
    return (
        f"🧾 <b>SafarX — {order_title}</b>\n\n"
        f"{type_line}"
        f"{female_line}"
        f"🛣 <b>{order.from_city}  →  {order.to_city}</b>\n\n"
        f"📅 Сана: <b>{order.date}</b>\n"
        f"🕘 Вақт: <b>{order_time_label(order.time)}</b>\n"
        f"{pax_line}"
        f"{price_line}"
        f"🧳 Том багаж керак: <b>{choice_label(order.roof_luggage)}</b>\n\n"
        f"👇 Қабул қилиш учун тугмани босинг"
    )


def format_trip_for_passenger(trip: DriverTrip, driver: Driver) -> str:
    badges = []
    if getattr(trip, "has_female_passenger", False):
        badges.append("👩 Аёл йўловчи бор")
    badge_line = "<b>" + "  •  ".join(badges) + "</b>\n" if badges else ""
    price = f"{trip.price_per_person:,}".replace(",", " ")
    return (
        f"🚕 <b>Ҳайдовчи йўналиши #{trip.id}</b>\n\n"
        f"{badge_line}"
        f"🛣 Йўналиш: <b>{trip.from_city} → {trip.to_city}</b>\n"
        f"📅 Сана: <b>{trip.date}</b>\n"
        f"🕘 Вақт: <b>{trip.time}</b>\n"
        f"👥 Бўш жой: <b>{trip.available_seats}</b>\n"
        f"💰 Нарх: <b>{price} сўм</b>\n"
        f"🧳 Том багаж: <b>{choice_label(trip.roof_luggage)}</b>\n"
        f"🚘 Машина: <b>{driver.car_model} {driver.car_color}</b>\n"
        f"💬 Изоҳ: <b>{trip.comment or '-'}</b>"
    )


def format_channel_trip(trip: DriverTrip, driver: Driver) -> str:
    status_line = "✅ <b>Жой мавжуд</b>" if trip.status == "active" and trip.available_seats > 0 else "⛔ <b>Жой қолмади</b>"
    price = f"{trip.price_per_person:,}".replace(",", " ")
    female_line = "👩 <b>Аёл йўловчилар бор</b>\n" if getattr(trip, "has_female_passenger", False) else ""
    return (
        f"🚖 <b>SafarX — Ҳайдовчи эълони</b>\n\n"
        f"{status_line}\n\n"
        f"{female_line}"
        f"🛣 <b>{trip.from_city}  →  {trip.to_city}</b>\n\n"
        f"📅 Сана: <b>{trip.date}</b>\n"
        f"🕘 Вақт: <b>{trip.time}</b>\n"
        f"💺 Бўш жой: <b>{trip.available_seats} та</b>\n"
        f"💰 Нарх: <b>{price} сўм</b>\n"
        f"🚘 Машина: <b>{driver.car_model} • {driver.car_color}</b>\n"
        f"🧳 Том багаж: <b>{choice_label(trip.roof_luggage)}</b>\n\n"
        f"👇 <b>Жой банд қилиш учун тугмани босинг</b>"
    )


async def refresh_channel_trip(bot: Bot, trip_id: int) -> None:
    if not config.channel_id:
        return
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(DriverTrip, Driver)
            .join(Driver, DriverTrip.driver_id == Driver.id)
            .where(DriverTrip.id == trip_id)
        )
        row = result.first()
        if not row:
            return
        trip, driver = row
        text = format_channel_trip(trip, driver)
        should_show = trip.status == "active" and trip.available_seats > 0
        try:
            if should_show and trip.channel_message_id:
                await bot.edit_message_text(
                    text,
                    chat_id=config.channel_id,
                    message_id=trip.channel_message_id,
                    reply_markup=channel_trip_keyboard(trip.id, config.bot_username),
                    parse_mode="HTML",
                )
            elif should_show:
                channel_message = await bot.send_message(
                    config.channel_id,
                    text,
                    reply_markup=channel_trip_keyboard(trip.id, config.bot_username),
                    parse_mode="HTML",
                )
                async with database.SessionLocal() as update_session:
                    db_trip = await update_session.get(DriverTrip, trip.id)
                    if db_trip:
                        db_trip.channel_message_id = channel_message.message_id
                        await update_session.commit()
            elif trip.channel_message_id:
                await bot.delete_message(config.channel_id, trip.channel_message_id)
                async with database.SessionLocal() as update_session:
                    db_trip = await update_session.get(DriverTrip, trip.id)
                    if db_trip:
                        db_trip.channel_message_id = None
                        await update_session.commit()
        except Exception as exc:
            logging.warning("Kanal e'loni yangilanmadi: %s", exc)


async def publish_order_to_channel(bot: Bot, order_id: int) -> int | None:
    if not config.channel_id:
        return None

    async with database.SessionLocal() as session:
        order = await session.get(Order, order_id)
        if not order or order.status != "searching_driver":
            return None
        old_channel_message_id = order.channel_message_id
        order_text = format_order_for_channel(order)

    if old_channel_message_id:
        try:
            await bot.delete_message(config.channel_id, old_channel_message_id)
        except Exception as exc:
            logging.warning("Эски канал буюртмаси ўчирилмади: %s", exc)

    try:
        channel_message = await bot.send_message(
            config.channel_id,
            order_text,
            reply_markup=channel_order_keyboard(order_id, config.bot_username),
            parse_mode="HTML",
        )
    except Exception as exc:
        logging.warning("Буюртма каналга юборилмади: %s", exc)
        return None

    async with database.SessionLocal() as session:
        db_order = await session.get(Order, order_id)
        if db_order and db_order.status == "searching_driver":
            db_order.channel_message_id = channel_message.message_id
            await session.commit()
    return channel_message.message_id


async def close_order_messages(bot: Bot, order_id: int, accepted_driver_user_id: int | None = None) -> None:
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(OrderMessage).where(OrderMessage.order_id == order_id).where(OrderMessage.status == "sent")
        )
        messages = result.scalars().all()
        for item in messages:
            item.status = "accepted" if item.driver_user_id == accepted_driver_user_id else "closed"
        await session.commit()

    for item in messages:
        try:
            if item.driver_user_id == accepted_driver_user_id:
                await bot.edit_message_text(
                    "✅ Буюртмани сиз қабул қилдингиз.",
                    chat_id=item.chat_id,
                    message_id=item.message_id,
                )
            else:
                await bot.edit_message_text(
                    "⛔ Бу буюртма бошқа ҳайдовчи томонидан қабул қилинди.",
                    chat_id=item.chat_id,
                    message_id=item.message_id,
                )
        except Exception as exc:
            logging.warning("Буюртма хабари янгиланмади: %s", exc)


async def remember_order_artifact(
    order_id: int,
    driver_user_id: int,
    field_name: str,
    message_id: int,
) -> None:
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(OrderMessage)
            .where(OrderMessage.order_id == order_id)
            .where(OrderMessage.driver_user_id == driver_user_id)
            .order_by(OrderMessage.id.desc())
            .limit(1)
        )
        item = result.scalar_one_or_none()
        if item:
            setattr(item, field_name, message_id)
            await session.commit()


async def cancel_order_by_passenger_or_admin(
    bot: Bot,
    order_id: int,
    requester_telegram_id: int,
    admin: bool = False,
) -> tuple[bool, str]:
    async with database.SessionLocal() as session:
        order = await session.get(Order, order_id)
        if not order:
            return False, "Буюртма топилмади."
        passenger = await session.get(User, order.passenger_id)
        if not admin and passenger.telegram_id != requester_telegram_id:
            return False, "Бу буюртма сизга тегишли эмас."
        if order.status not in {"searching_driver", "accepted"}:
            return False, "Бу буюртмани энди бекор қилиб бўлмайди."

        driver_user = None
        trip = None
        if order.status == "accepted" and order.driver_id:
            driver = await session.get(Driver, order.driver_id)
            if driver:
                driver_user = await session.get(User, driver.user_id)
                trip_result = await session.execute(
                    select(DriverTrip)
                    .where(DriverTrip.driver_id == driver.id)
                    .where(DriverTrip.from_city == order.from_city)
                    .where(DriverTrip.to_city == order.to_city)
                    .where(DriverTrip.date == order.date)
                    .where(time_match_condition(order.time))
                    .order_by(DriverTrip.id.desc())
                    .limit(1)
                )
                trip = trip_result.scalars().first()
                if trip:
                    trip.available_seats += order.passengers_count
                    if trip.status == "full":
                        trip.status = "active"

        messages_result = await session.execute(
            select(OrderMessage).where(OrderMessage.order_id == order.id)
        )
        artifacts: set[tuple[int, int]] = set()
        for item in messages_result.scalars().all():
            for message_id in (item.message_id, item.contact_message_id, item.location_message_id):
                if message_id:
                    artifacts.add((item.chat_id, message_id))
            item.status = "cancelled"

        channel_message_id = order.channel_message_id
        order.status = "cancelled"
        order.driver_id = None
        await session.commit()
        trip_id = trip.id if trip else None
        passenger_id = passenger.telegram_id
        passenger_lang = passenger.language or "uz"
        driver_id = driver_user.telegram_id if driver_user else None
        driver_lang = (driver_user.language or "uz") if driver_user else "uz"

    for chat_id, message_id in artifacts:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=message_id)
        except Exception as exc:
            logging.warning("Бекор қилинган буюртма хабари ўчирилмади: %s", exc)
    if channel_message_id and config.channel_id:
        try:
            await bot.delete_message(config.channel_id, channel_message_id)
        except Exception as exc:
            logging.warning("Бекор қилинган канал буюртмаси ўчирилмади: %s", exc)
    if trip_id:
        await refresh_channel_trip(bot, trip_id)
    if driver_id:
        await bot.send_message(
            driver_id,
            "❌ Йўловчи буюртмани бекор қилди." if driver_lang == "uz" else "❌ Пассажир отменил заказ.",
        )
    if admin and requester_telegram_id != passenger_id:
        await bot.send_message(
            passenger_id,
            "❌ Буюртмангиз админ томонидан ёпилди."
            if passenger_lang == "uz" else "❌ Ваш заказ закрыт администратором.",
        )
    return True, "Буюртма бекор қилинди."


async def broadcast_order_to_drivers(bot: Bot, order_id: int, exclude_driver_id: int | None = None) -> int:
    async with database.SessionLocal() as session:
        order = await session.get(Order, order_id)
        if not order or order.status != "searching_driver":
            return 0
        location_result = await session.execute(select(OrderLocation).where(OrderLocation.order_id == order.id))
        location = location_result.scalar_one_or_none()
        trips_query = (
            select(DriverTrip, Driver, User)
            .join(Driver, DriverTrip.driver_id == Driver.id)
            .join(User, Driver.user_id == User.id)
            .where(Driver.status == "active")
            .where(DriverTrip.status == "active")
            .where(DriverTrip.from_city == order.from_city)
            .where(DriverTrip.to_city == order.to_city)
            .where(DriverTrip.date == order.date)
            .where(time_match_condition(order.time))
            .where(DriverTrip.available_seats >= order.passengers_count)
        )
        if is_yes(order.roof_luggage):
            trips_query = trips_query.where(DriverTrip.roof_luggage.in_(["Ҳа", "Ha", "Да"]))
        if exclude_driver_id:
            trips_query = trips_query.where(Driver.id != exclude_driver_id)
        trips = await session.execute(trips_query)
        rows = trips.all()
        matched = []
        seen_driver_users = set()
        for row in rows:
            driver_user = row[2]
            if driver_user.id in seen_driver_users:
                continue
            seen_driver_users.add(driver_user.id)
            matched.append(row)

    text = format_order_for_driver(order, location)
    sent_count = 0
    for _trip, _driver, driver_user in matched:
        sent_message = await bot.send_message(
            driver_user.telegram_id,
            text,
            reply_markup=order_keyboard(order.id, driver_user.language or "uz"),
            parse_mode="HTML",
        )
        async with database.SessionLocal() as session:
            session.add(
                OrderMessage(
                    order_id=order.id,
                    driver_user_id=driver_user.id,
                    chat_id=driver_user.telegram_id,
                    message_id=sent_message.message_id,
                )
            )
            await session.commit()
        if location:
            location_message = await bot.send_location(
                driver_user.telegram_id, location.latitude, location.longitude
            )
            await remember_order_artifact(
                order.id, driver_user.id, "location_message_id", location_message.message_id
            )
        sent_count += 1
    return sent_count


@router.message(CommandStart())
async def start(message: Message, state: FSMContext, command: CommandObject | None = None) -> None:
    await state.clear()
    user = await get_or_create_user(message)
    if command and command.args and command.args.startswith("trip_"):
        trip_id = clean_int(command.args)
        if trip_id:
            await show_trip_to_passenger(message, trip_id)
            return
    if command and command.args and command.args.startswith("order_"):
        order_id = clean_int(command.args)
        if order_id:
            await show_channel_order_to_driver(message, order_id)
            return
    if not user.language:
        await message.answer(intro_text())
        await message.answer("Тилни танланг / Выберите язык:", reply_markup=language_keyboard())
        return
    lang = user.language if user.language in {"uz", "ru"} else "uz"
    if await answer_existing_driver_status(message, message.from_user.id, lang):
        return
    if lang == "ru":
        text = f"{intro_text(lang)}\n\nВыберите нужный раздел:"
    else:
        text = f"{intro_text(lang)}\n\nКеракли бўлимни танланг:"
    await message.answer(
        text,
        reply_markup=main_menu(is_admin(message.from_user.id), lang),
    )


async def show_trip_to_passenger(message: Message, trip_id: int, requester_id: int | None = None) -> None:
    telegram_id = requester_id or message.from_user.id
    lang = await get_user_language(telegram_id)
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(DriverTrip, Driver)
            .join(Driver, DriverTrip.driver_id == Driver.id)
            .where(DriverTrip.id == trip_id)
            .where(DriverTrip.status == "active")
        )
        row = result.first()
    if not row:
        await message.answer(
            "Бу йўналиш топилмади ёки жой қолмаган."
            if lang == "uz"
            else "Этот маршрут не найден или мест уже нет.",
            reply_markup=main_menu(is_admin(telegram_id), lang),
        )
        return
    trip, driver = row
    await message.answer(
        format_trip_for_passenger(trip, driver),
        reply_markup=trip_select_keyboard(trip.id, lang),
        parse_mode="HTML",
    )


async def show_channel_order_to_driver(message: Message, order_id: int, requester_id: int | None = None) -> None:
    telegram_id = requester_id or message.from_user.id
    async with database.SessionLocal() as session:
        driver_row = await session.execute(
            select(Driver, User)
            .join(User, Driver.user_id == User.id)
            .where(User.telegram_id == telegram_id)
            .where(Driver.status == "active")
        )
        driver_match = driver_row.first()
        if not driver_match:
            lang = await get_user_language(telegram_id)
            await message.answer(
                "Бу буюртмани қабул қилиш учун аввал ҳайдовчи сифатида рўйхатдан ўтинг ва тасдиқланинг."
                if lang == "uz"
                else "Чтобы принять заказ, сначала зарегистрируйтесь как водитель.",
                reply_markup=main_menu(is_admin(telegram_id), lang),
            )
            return
        driver, driver_user = driver_match
        lang = driver_user.language or await get_user_language(telegram_id)
        order = await session.get(Order, order_id)
        if not order or order.status != "searching_driver":
            await message.answer(
                "⛔ Бу буюртма аллақачон банд қилинган ёки бекор қилинган.",
                reply_markup=driver_menu(lang),
            )
            return
        location_result = await session.execute(select(OrderLocation).where(OrderLocation.order_id == order.id))
        location = location_result.scalar_one_or_none()
    sent_message = await message.answer(
        format_order_for_driver(order, location),
        reply_markup=order_keyboard(order.id, lang),
        parse_mode="HTML",
    )
    async with database.SessionLocal() as session:
        session.add(
            OrderMessage(
                order_id=order.id,
                driver_user_id=driver_user.id,
                chat_id=driver_user.telegram_id,
                message_id=sent_message.message_id,
            )
        )
        await session.commit()
    if location:
        location_message = await message.answer_location(location.latitude, location.longitude)
        await remember_order_artifact(
            order.id, driver_user.id, "location_message_id", location_message.message_id
        )


@router.message(F.text.in_({"Тил", "🌐 Тил", "Язык", "🌐 Язык"}))
@router.message(F.text.in_({"Til", "🌐 Til"}))
async def choose_language(message: Message) -> None:
    await get_or_create_user(message)
    await message.answer("Тилни танланг / Выберите язык:", reply_markup=language_keyboard())


@router.callback_query(F.data.startswith("lang:"))
async def set_language(callback: CallbackQuery) -> None:
    lang = callback.data.split(":", 1)[1]
    if lang not in {"uz", "ru"}:
        await callback.answer("Нотўғри тил.", show_alert=True)
        return
    async with database.SessionLocal() as session:
        result = await session.execute(select(User).where(User.telegram_id == callback.from_user.id))
        user = result.scalar_one_or_none()
        if not user:
            full_name = callback.from_user.full_name or callback.from_user.username or "Фойдаланувчи"
            user = User(telegram_id=callback.from_user.id, full_name=full_name)
            session.add(user)
        user.language = lang
        await session.commit()
    if await answer_existing_driver_status(callback.message, callback.from_user.id, lang):
        await callback.answer()
        return
    text = "Тил сақланди. Асосий меню:" if lang == "uz" else "Язык сохранен. Главное меню:"
    await callback.message.answer(text, reply_markup=main_menu(is_admin(callback.from_user.id), lang))
    await callback.answer()


@router.message(F.text == "Ёрдам")
@router.message(F.text == "☎️ Ёрдам")
@router.message(F.text == "Yordam")
@router.message(F.text == "☎️ Yordam")
@router.message(F.text == "Помощь")
@router.message(F.text == "☎️ Помощь")
async def help_message(message: Message) -> None:
    lang = await get_user_language(message.from_user.id)
    if lang == "ru":
        text = (
            f"{config.bot_name} работает в тестовом режиме.\n\n"
            "Водители бесплатно размещают маршруты.\n"
            "Пассажиры выбирают подходящего водителя через бот.\n\n"
            "Если возникнет проблема, напишите админу:"
        )
    else:
        text = (
            f"{config.bot_name} тест режимида.\n\n"
            "Ҳайдовчилар йўналишини бепул жойлайди.\n"
            "Йўловчилар нархи ва вақти маъқул ҳайдовчини бот орқали танлайди.\n\n"
            "Муаммо бўлса админ билан боғланинг:"
        )
    await message.answer(text, reply_markup=admin_contacts_keyboard(config.admin_ids, lang))


@router.callback_query(F.data.startswith("check_sub"))
async def check_subscription(callback: CallbackQuery, bot: Bot) -> None:
    if await is_channel_member(bot, callback.from_user.id):
        user = await get_or_create_telegram_user(callback.from_user)
        resume = callback.data.split(":", 1)[1] if ":" in callback.data else None
        lang = user.language if user.language in {"uz", "ru"} else "uz"
        await callback.answer("Аъзолик тасдиқланди." if lang == "uz" else "Подписка подтверждена.")
        if resume and resume.startswith("trip_"):
            await show_trip_to_passenger(
                callback.message,
                clean_int(resume) or 0,
                requester_id=callback.from_user.id,
            )
            return
        if resume and resume.startswith("order_"):
            await show_channel_order_to_driver(
                callback.message,
                clean_int(resume) or 0,
                requester_id=callback.from_user.id,
            )
            return
        if not user.language:
            await callback.message.answer(intro_text())
            await callback.message.answer(
                "Тилни танланг / Выберите язык:",
                reply_markup=language_keyboard(),
            )
            return
        await callback.message.answer(
            "Раҳмат! Энди ботдан фойдаланишингиз мумкин." if lang == "uz" else "Спасибо! Теперь можно пользоваться ботом.",
            reply_markup=main_menu(is_admin(callback.from_user.id), lang),
        )
    else:
        await callback.answer("Ҳали каналга аъзо эмассиз.", show_alert=True)


@router.message(F.text == BACK_BUTTON)
@router.message(F.text == "⬅️ Orqaga")
@router.message(F.text == "⬅️ Назад")
async def back_one_step(message: Message, state: FSMContext) -> None:
    current = await state.get_state()
    data = await state.get_data()
    lang = data.get("lang") or await get_user_language(message.from_user.id)

    if current == PassengerOrder.order_type.state:
        await state.set_state(PassengerOrder.phone)
        await message.answer("Телефон рақамингизни юборинг:" if lang == "uz" else "Отправьте номер телефона:", reply_markup=phone_keyboard(lang))
        return
    if current == PassengerOrder.from_country.state:
        await state.set_state(PassengerOrder.order_type)
        await message.answer("Қандай хизмат керак?" if lang == "uz" else "Какой тип заказа?", reply_markup=order_type_keyboard(lang))
        return
    if current == PassengerOrder.from_city.state:
        await state.set_state(PassengerOrder.from_country)
        await message.answer("<b>Қайси давлатдан йўлга чиқасиз?</b>" if lang == "uz" else "<b>Из какой страны выезжаете?</b>", reply_markup=country_keyboard(lang), parse_mode="HTML")
        return
    if current == PassengerOrder.to_city.state:
        await state.set_state(PassengerOrder.from_city)
        await message.answer("<b>Қайси вилоят ёки шаҳардан кетасиз?</b>" if lang == "uz" else "<b>Из какой области или города выезжаете?</b>", reply_markup=city_keyboard(lang, data.get("from_country")), parse_mode="HTML")
        return
    if current == PassengerOrder.location.state:
        await state.set_state(PassengerOrder.to_city)
        await message.answer("<b>Қайси вилоят ёки шаҳарга борасиз?</b>" if lang == "uz" else "<b>В какую область или город едете?</b>", reply_markup=city_keyboard(lang, opposite_country(data.get("from_city_base"))), parse_mode="HTML")
        return
    if current == PassengerOrder.date.state:
        await state.set_state(PassengerOrder.location)
        await message.answer("Аниқ олиб кетиш локациянгизни қайта юборинг:" if lang == "uz" else "Повторно отправьте точную локацию посадки:", reply_markup=location_keyboard(lang))
        return
    if current == PassengerOrder.passengers_count.state:
        if data.get("prefill_trip_id"):
            await state.set_state(PassengerOrder.location)
            await message.answer("Аниқ олиб кетиш локациянгизни қайта юборинг:" if lang == "uz" else "Повторно отправьте точную локацию посадки:", reply_markup=location_keyboard(lang))
        else:
            await state.set_state(PassengerOrder.date)
            await message.answer("Қайси сана кетасиз?" if lang == "uz" else "На какую дату поездка?", reply_markup=date_keyboard(lang))
        return
    if current == PassengerOrder.has_female_passenger.state:
        await state.set_state(PassengerOrder.passengers_count)
        await message.answer("Нечта йўловчи?" if lang == "uz" else "Сколько пассажиров?")
        return
    if current == PassengerOrder.parcel_weight.state:
        await state.set_state(PassengerOrder.date)
        await message.answer("Қайси сана жўнатилади?" if lang == "uz" else "На какую дату отправляется посылка?", reply_markup=date_keyboard(lang))
        return
    if current == PassengerOrder.roof_luggage.state:
        if data.get("order_type") == "parcel":
            await state.set_state(PassengerOrder.parcel_weight)
            await message.answer(
                f"Почта оғирлигини килограммда киритинг. 1 кг = {PARCEL_PRICE_PER_KG_RUB} рубль."
                if lang == "uz"
                else f"Введите вес посылки в килограммах. 1 кг = {PARCEL_PRICE_PER_KG_RUB} рублей."
            )
        else:
            await state.set_state(PassengerOrder.has_female_passenger)
            await message.answer("Йўловчилар орасида аёл киши борми?" if lang == "uz" else "Есть ли среди пассажиров женщина?", reply_markup=yes_no_keyboard(lang))
        return
    if current == PassengerOrder.max_price.state:
        await state.set_state(PassengerOrder.roof_luggage)
        await message.answer("Том багаж керакми?" if lang == "uz" else "Нужен багажник на крыше?", reply_markup=yes_no_keyboard(lang))
        return
    if current == PassengerOrder.comment.state:
        if data.get("prefill_trip_id"):
            await state.set_state(PassengerOrder.roof_luggage)
            await message.answer("Том багаж керакми?" if lang == "uz" else "Нужен багажник на крыше?", reply_markup=yes_no_keyboard(lang))
        elif data.get("order_type") == "parcel":
            await state.set_state(PassengerOrder.roof_luggage)
            await message.answer("Том багаж керакми?" if lang == "uz" else "Нужен багажник на крыше?", reply_markup=yes_no_keyboard(lang))
        else:
            await state.set_state(PassengerOrder.max_price)
            await message.answer("Сизга максимал қайси нарх маъқул?" if lang == "uz" else "Какая максимальная цена вам подходит?", reply_markup=max_price_keyboard(lang))
        return

    driver_register_steps = {
        DriverRegister.full_name.state: (DriverRegister.phone, "Телефон рақамингизни юборинг:" if lang == "uz" else "Отправьте номер телефона:", phone_keyboard(lang)),
        DriverRegister.car_model.state: (DriverRegister.full_name, "Исм ва фамилиянгизни киритинг:" if lang == "uz" else "Введите имя и фамилию:", None),
        DriverRegister.car_color.state: (DriverRegister.car_model, "Машина моделини киритинг:" if lang == "uz" else "Введите модель машины:", None),
        DriverRegister.car_number.state: (DriverRegister.car_color, "Машина рангини киритинг:" if lang == "uz" else "Введите цвет машины:", None),
        DriverRegister.seats_count.state: (DriverRegister.car_number, "Машина давлат рақамини киритинг:" if lang == "uz" else "Введите госномер машины:", None),
        DriverRegister.car_front_photo.state: (DriverRegister.seats_count, "Ўриндиқлар сонини киритинг:" if lang == "uz" else "Введите количество мест:", None),
        DriverRegister.tech_passport_photo.state: (DriverRegister.car_front_photo, "Машинанинг ОЛД томонидан расмини юборинг." if lang == "uz" else "Отправьте фото машины спереди.", None),
    }
    if current in driver_register_steps:
        previous_state, prompt, markup = driver_register_steps[current]
        await state.set_state(previous_state)
        await message.answer(prompt, reply_markup=markup)
        return

    if current == DriverRegister.phone.state:
        await state.clear()
        await message.answer("Асосий меню:" if lang == "uz" else "Главное меню:", reply_markup=main_menu(is_admin(message.from_user.id), lang))
        return

    if current == DriverTripCreate.from_country.state:
        await state.clear()
        await message.answer("Ҳайдовчи менюси:" if lang == "uz" else "Меню водителя:", reply_markup=driver_menu(lang))
        return
    if current == DriverTripCreate.from_city.state:
        await state.set_state(DriverTripCreate.from_country)
        await message.answer("<b>Қайси давлатдан йўлга чиқасиз?</b>" if lang == "uz" else "<b>Из какой страны выезжаете?</b>", reply_markup=country_keyboard(lang), parse_mode="HTML")
        return
    if current == DriverTripCreate.to_city.state:
        await state.set_state(DriverTripCreate.from_city)
        await message.answer("<b>Қайси вилоят ёки шаҳардан кетасиз?</b>" if lang == "uz" else "<b>Из какой области или города выезжаете?</b>", reply_markup=city_keyboard(lang, data.get("from_country")), parse_mode="HTML")
        return
    if current == DriverTripCreate.date.state:
        await state.set_state(DriverTripCreate.to_city)
        await message.answer("<b>Қайси вилоят ёки шаҳарга борасиз?</b>" if lang == "uz" else "<b>В какую область или город едете?</b>", reply_markup=city_keyboard(lang, opposite_country(data.get("from_city_base"))), parse_mode="HTML")
        return
    if current == DriverTripCreate.time.state:
        await state.set_state(DriverTripCreate.date)
        await message.answer("Қайси сана кетасиз?" if lang == "uz" else "На какую дату поездка?", reply_markup=date_keyboard(lang))
        return
    if current == DriverTripCreate.available_seats.state:
        await state.set_state(DriverTripCreate.time)
        await message.answer("Соат нечида кетасиз?" if lang == "uz" else "Во сколько выезжаете?", reply_markup=time_keyboard(lang))
        return
    if current == DriverTripCreate.price_per_person.state:
        await state.set_state(DriverTripCreate.available_seats)
        await message.answer("Бўш жой сони нечта?" if lang == "uz" else "Сколько свободных мест?")
        return
    if current == DriverTripCreate.roof_luggage.state:
        await state.set_state(DriverTripCreate.price_per_person)
        await message.answer("Бир киши учун нархни танланг ёки киритинг:" if lang == "uz" else "Выберите или введите цену:", reply_markup=price_keyboard(lang))
        return
    if current == DriverTripCreate.has_female_passenger.state:
        await state.set_state(DriverTripCreate.roof_luggage)
        await message.answer("Машинада том багаж борми?" if lang == "uz" else "Есть ли багажник на крыше?", reply_markup=yes_no_keyboard(lang))
        return
    if current == DriverTripCreate.comment.state:
        await state.set_state(DriverTripCreate.has_female_passenger)
        await message.answer("Йўловчилар орасида аёл киши борми?" if lang == "uz" else "Есть ли среди пассажиров женщина?", reply_markup=yes_no_keyboard(lang))
        return

    if current == AdminBroadcast.text.state:
        await state.set_state(AdminBroadcast.target)
        await message.answer("Кимга хабар юборилсин?" if lang == "uz" else "Кому отправить сообщение?", reply_markup=broadcast_target_keyboard(lang))
        return
    if current in {AdminBroadcast.target.state, AdminSearch.query.state, ComplaintFlow.comment.state}:
        await state.clear()
        await message.answer("Асосий меню:" if lang == "uz" else "Главное меню:", reply_markup=main_menu(is_admin(message.from_user.id), lang))
        return

    await state.clear()
    await message.answer("Асосий меню:" if lang == "uz" else "Главное меню:", reply_markup=main_menu(is_admin(message.from_user.id), lang))


@router.message(F.text == "Асосий меню")
@router.message(F.text == "Asosiy menyu")
@router.message(F.text == "Главное меню")
async def back_to_main_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    lang = await get_user_language(message.from_user.id)
    await message.answer(
        "Жараён бекор қилинди. Асосий меню:" if lang == "uz" else "Действие отменено. Главное меню:",
        reply_markup=main_menu(is_admin(message.from_user.id), lang),
    )


def assistant_answer(question: str | None, lang: str = "uz") -> tuple[str, bool]:
    text = (question or "").strip()
    lowered = text.casefold()

    if text == tr_button("assistant_cancel", lang) or any(word in lowered for word in ("бекор", "bekor", "отмен")):
        return (
            "❌ «Буюртмаларим» бўлимига киринг, керакли буюртмани очиб «Бекор қилиш» тугмасини босинг. Фақат очиқ ёки қабул қилинган буюртмани бекор қилиш мумкин."
            if lang == "uz"
            else "❌ Откройте раздел «Мои заказы», выберите нужный заказ и нажмите «Отменить». Отменить можно открытый или принятый заказ.",
            False,
        )
    if text == tr_button("assistant_admin", lang) or any(word in lowered for word in ("админ", "admin", "оператор", "шикоят", "жалоб")):
        return (
            "☎️ Қуйидаги тугма орқали админ билан боғланишингиз мумкин. Муаммони қисқа ва аниқ ёзинг."
            if lang == "uz"
            else "☎️ Свяжитесь с администратором по кнопке ниже. Кратко опишите проблему.",
            True,
        )
    if text == tr_button("assistant_location", lang) or any(word in lowered for word in ("локац", "lokats", "геолока", "местополож")):
        return (
            "📍 Буюртма пайтида «Локацияни юбориш» тугмасини босинг ва Telegram’га жойлашувни юборишга рухсат беринг. Оддий манзил матни ўрнига аниқ GPS нуқта керак."
            if lang == "uz"
            else "📍 Во время заказа нажмите «Отправить локацию» и разрешите Telegram доступ к геопозиции. Нужна точная GPS-точка, а не адрес текстом.",
            False,
        )
    if text == tr_button("assistant_channel", lang) or any(word in lowered for word in ("канал", "kanal", "обуна", "подпис")):
        return (
            f"📢 {config.channel_id or 'SafarX International канали'}да янги ҳайдовчи йўналишлари ва очиқ буюртмалар чиқади. Ботдан фойдаланиш учун каналга аъзо бўлиб, «Текшириш» тугмасини босинг."
            if lang == "uz"
            else f"📢 В канале {config.channel_id or 'SafarX International'} публикуются новые маршруты и открытые заказы. Подпишитесь и нажмите «Проверить» в боте.",
            False,
        )
    if any(word in lowered for word in ("профил", "profil", "ҳолат", "holat", "статус", "buyurtmam", "буюртмам", "заказ принят")):
        return (
            "👤 «Профил»да телефон ва ролингизни, «Буюртмаларим»да эса барча буюртмаларингиз ҳолатини кўрасиз. «Ҳайдовчи қидирилмоқда» — ҳали қабул қилинмаган, «Қабул қилинди» — ҳайдовчи топилган."
            if lang == "uz"
            else "👤 В «Профиле» видны телефон и роль, а в «Моих заказах» — статусы заказов. «Поиск водителя» означает, что заказ ещё не принят; «Принят» — водитель найден.",
            False,
        )
    if any(word in lowered for word in ("почта", "pochta", "посыл", "buyum", "буюм", "товар", "yuk", "юк")):
        return (
            "📦 Асосий менюдан «Почта/Буюм»ни танланг. Жўнатиш ва қабул қилиш шаҳри, сана, локация, том багаж талаби ва нархни киритинг. Мос ҳайдовчи буюртмани қабул қилади."
            if lang == "uz"
            else "📦 Выберите «Посылка/Товар», укажите города отправки и получения, дату, локацию, необходимость багажника и цену. Подходящий водитель примет заказ.",
            False,
        )
    if any(word in lowered for word in ("нарх", "narx", "пул", "pul", "тўлов", "to'lov", "tolov", "бепул", "bepul", "tekin", "цена", "оплат", "бесплат")):
        return (
            "💰 Сафар нархини ҳайдовчи белгилайди, йўловчи эса ўзига мос максимал нархни кўрсатиши мумкин. Ҳайдовчилар учун йўналиш жойлаш ҳозирча бепул. Тўловни ҳайдовчи билан келишиб амалга оширинг."
            if lang == "uz"
            else "💰 Цену поездки указывает водитель, а пассажир может задать подходящую максимальную цену. Размещение маршрута для водителей пока бесплатно. Оплату согласуйте с водителем.",
            False,
        )
    if any(word in lowered for word in ("тил", "til", "язык", "русча", "ruscha", "ўзбек", "uzbek", "o'zbek", "сменить язык")):
        return (
            "🌐 Асосий менюдаги «Тил» тугмасини босиб ўзбек ёки рус тилини танланг. Танлов кейинги хабарлар учун сақланади."
            if lang == "uz"
            else "🌐 Нажмите «Язык» в главном меню и выберите русский или узбекский. Выбор сохранится для следующих сообщений.",
            False,
        )
    if any(word in lowered for word in ("хавфсиз", "xavfsiz", "ишонч", "ishonch", "фириб", "firib", "безопас", "мошен", "довер")):
        return (
            "🛡 Ҳайдовчининг исми, телефони, машинаси ва давлат рақамини текширинг. Олдиндан шубҳали тўлов юборманг, махфий кодларни берманг. Муаммо бўлса буюртма рақами билан админга ёзинг."
            if lang == "uz"
            else "🛡 Проверьте имя, телефон, автомобиль и госномер водителя. Не отправляйте подозрительную предоплату и никому не сообщайте секретные коды. При проблеме напишите админу номер заказа.",
            False,
        )
    if text == tr_button("assistant_search", lang) or any(word in lowered for word in ("топиш", "topish", "қидир", "qidir", "найти", "поиск", "мос ҳайдовчи", "mos haydovchi")):
        return (
            "🔍 Аввал «Йўловчиман» орқали буюртма қолдиринг. Бот сана, йўналиш, жой ва талабларга мос ҳайдовчиларни кўрсатади. Каналдаги ҳайдовчи эълонидан ҳам тўғридан-тўғри танлаш мумкин."
            if lang == "uz"
            else "🔍 Сначала оставьте заказ через «Я пассажир». Бот покажет водителей по дате, маршруту, местам и условиям. Водителя также можно выбрать из объявления в канале.",
            False,
        )
    if text == tr_button("assistant_driver", lang) or any(word in lowered for word in ("ҳайдовчи бўл", "haydovchi bo", "стать водител", "регистрац", "рўйхат")):
        return (
            "🚘 Асосий менюдан «Ҳайдовчиман»ни босинг. Телефон, шахсий ва машина маълумотларини киритиб, сўралган расмларни юборинг. Админ тасдиқлагандан кейин йўналиш жойлай оласиз."
            if lang == "uz"
            else "🚘 Нажмите «Я водитель», укажите телефон и данные автомобиля, затем отправьте запрошенные фотографии. После подтверждения админом можно размещать маршруты.",
            False,
        )
    if text == tr_button("assistant_order", lang) or any(word in lowered for word in ("буюртма", "buyurtma", "заказ", "йўловчи", "yo'lovchi", "пассажир")):
        return (
            "🚕 Асосий менюдан «Йўловчиман»ни босинг. Қаердан ва қаерга кетишингиз, сана, йўловчилар сони, локация ва талабларни киритинг. Аниқ вақт ҳайдовчи билан келишилади."
            if lang == "uz"
            else "🚕 Нажмите «Я пассажир», укажите маршрут, дату, число пассажиров, локацию и условия. Точное время согласовывается с водителем.",
            False,
        )
    if any(word in lowered for word in ("бот", "bot", "ишлат", "ishlat", "фойдалан", "foydalan", "qande", "qanday", "қандай", "нима қила", "nima qil", "ёрдам", "yordam", "salom", "ассалом", "привет", "как пользоваться", "что умеет", "с чего начать")):
        return (
            "🤖 Ботдан фойдаланиш осон:\n\n1. Асосий менюдан йўловчи, почта ёки ҳайдовчи бўлимини танланг.\n2. Бот берган саволларга тугмалар орқали жавоб беринг.\n3. Йўловчи бўлсангиз буюртма қолдиринг ёки каналдаги ҳайдовчини танланг.\n4. «Буюртмаларим» орқали ҳолатни кузатинг.\n5. «⬅️ Орқага» бир босқич қайтаради, «Асосий меню» жараённи ёпади."
            if lang == "uz"
            else "🤖 Пользоваться ботом просто:\n\n1. Выберите в главном меню пассажира, посылку или водителя.\n2. Отвечайте на вопросы кнопками.\n3. Оставьте заказ или выберите водителя из канала.\n4. Следите за статусом в «Моих заказах».\n5. «⬅️ Назад» возвращает на один шаг, «Главное меню» завершает процесс.",
            False,
        )
    return (
        "🤖 Бу саволга аниқ жавоб топмадим. Қуйидаги мавзулардан бирини танланг. Агар муаммо ҳал бўлмаса, «Админ билан боғланиш»ни босинг."
        if lang == "uz"
        else "🤖 Я не нашёл точного ответа. Выберите одну из тем ниже. Если вопрос не решится, нажмите «Связаться с админом».",
        False,
    )


def assistant_actions_keyboard(action_keys: list[str], lang: str = "uz") -> ReplyKeyboardMarkup:
    buttons = [KeyboardButton(text=tr_button(key, lang)) for key in action_keys]
    rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
    rows.append([KeyboardButton(text=back_button(lang))])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def assistant_reply_markup(answer: str, lang: str = "uz"):
    if answer.startswith("☎️") or answer.startswith("🛡"):
        return admin_contacts_keyboard(config.admin_ids, lang)
    if answer.startswith("📢") and config.channel_id:
        return subscribe_keyboard(config.channel_id)
    if answer.startswith("🌐"):
        return language_keyboard()
    if answer.startswith("📦"):
        return assistant_actions_keyboard(["parcel"], lang)
    if answer.startswith(("❌", "👤")):
        return assistant_actions_keyboard(["my_orders"], lang)
    if answer.startswith(("🚕", "🔍", "📍")):
        return assistant_actions_keyboard(["passenger"], lang)
    if answer.startswith("🚘"):
        return assistant_actions_keyboard(["driver"], lang)
    if answer.startswith("💰"):
        return assistant_actions_keyboard(["passenger", "driver"], lang)
    if answer.startswith("🤖") and "1." in answer:
        return assistant_actions_keyboard(["passenger", "parcel", "driver"], lang)
    return assistant_keyboard(lang)


@router.message(F.text.in_({"🤖 Ёрдамчи", "🤖 Помощник"}))
async def assistant_start(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    await state.clear()
    await state.update_data(lang=lang)
    await state.set_state(HelpAssistant.question)
    await message.answer(
        "🤖 Мен SafarX ёрдамчисиман. Мавзуни танланг ёки саволингизни ёзинг:"
        if lang == "uz"
        else "🤖 Я помощник SafarX. Выберите тему или напишите вопрос:",
        reply_markup=assistant_keyboard(lang),
    )


@router.message(HelpAssistant.question)
async def assistant_question(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang") or await get_user_language(message.from_user.id)
    if message.text == back_button(lang):
        await state.clear()
        await message.answer(
            "Асосий меню:" if lang == "uz" else "Главное меню:",
            reply_markup=main_menu(is_admin(message.from_user.id), lang),
        )
        return
    if message.text == tr_button("passenger", lang):
        await passenger_start(message, state)
        return
    if message.text == tr_button("parcel", lang):
        await parcel_start(message, state)
        return
    if message.text == tr_button("driver", lang):
        await driver_start(message, state)
        return
    if message.text == tr_button("my_orders", lang):
        await state.clear()
        await my_orders(message)
        return
    answer, show_admin = assistant_answer(message.text, lang)
    reply_markup = admin_contacts_keyboard(config.admin_ids, lang) if show_admin else assistant_reply_markup(answer, lang)
    await message.answer(answer, reply_markup=reply_markup)


@router.message(F.text == "Йўловчиман")
@router.message(F.text == "🚕 Йўловчиман")
@router.message(F.text == "Yo'lovchiman")
@router.message(F.text == "🚕 Yo'lovchiman")
@router.message(F.text == "Я пассажир")
@router.message(F.text == "🚕 Я пассажир")
async def passenger_start(message: Message, state: FSMContext) -> None:
    user = await get_or_create_user(message)
    lang = await get_user_language(message.from_user.id)
    await state.clear()
    await state.update_data(lang=lang, order_type="passenger")
    async with database.SessionLocal() as session:
        db_user = await session.get(User, user.id)
        db_user.role = "passenger"
        await session.commit()

    if user.phone:
        await state.set_state(PassengerOrder.from_country)
        await message.answer(
            "<b>Қайси давлатдан йўлга чиқасиз?</b>" if lang == "uz" else "<b>Из какой страны выезжаете?</b>",
            reply_markup=country_keyboard(lang),
            parse_mode="HTML",
        )
    else:
        await state.set_state(PassengerOrder.phone)
        await message.answer("Телефон рақамингизни юборинг:" if lang == "uz" else "Отправьте номер телефона:", reply_markup=phone_keyboard(lang))


@router.message(F.text == "📦 Почта/Буюм")
@router.message(F.text == "📦 Pochta/Buyum")
@router.message(F.text == "📦 Посылка/Товар")
async def parcel_start(message: Message, state: FSMContext) -> None:
    user = await get_or_create_user(message)
    lang = await get_user_language(message.from_user.id)
    await state.clear()
    await state.update_data(lang=lang, order_type="parcel")
    async with database.SessionLocal() as session:
        db_user = await session.get(User, user.id)
        db_user.role = "passenger"
        await session.commit()
    if user.phone:
        await state.set_state(PassengerOrder.from_country)
        await message.answer(
            "<b>Почта қайси давлатдан кетади?</b>" if lang == "uz" else "<b>Из какой страны отправляете посылку?</b>",
            reply_markup=country_keyboard(lang),
            parse_mode="HTML",
        )
    else:
        await state.set_state(PassengerOrder.phone)
        await message.answer("Телефон рақамингизни юборинг:" if lang == "uz" else "Отправьте номер телефона:", reply_markup=phone_keyboard(lang))


@router.message(PassengerOrder.phone)
async def passenger_phone(message: Message, state: FSMContext) -> None:
    phone = normalize_phone(message.contact.phone_number if message.contact else message.text)
    data = await state.get_data()
    lang = data.get("lang") or await get_user_language(message.from_user.id)
    if not phone:
        await message.answer(
            "Телефон рақамини тўғри киритинг ёки тугма орқали юборинг."
            if lang == "uz"
            else "Введите корректный номер или отправьте его кнопкой.",
            reply_markup=phone_keyboard(lang),
        )
        return
    async with database.SessionLocal() as session:
        result = await session.execute(select(User).where(User.telegram_id == message.from_user.id))
        user = result.scalar_one()
        user.phone = phone
        user.role = "passenger"
        await session.commit()

    data = await state.get_data()
    if data.get("prefill_trip_id"):
        await state.set_state(PassengerOrder.location)
        await message.answer("Аниқ олиб кетиш локациянгизни юборинг:" if lang == "uz" else "Отправьте точную локацию посадки:", reply_markup=location_keyboard(lang))
        return
    await state.set_state(PassengerOrder.order_type)
    await message.answer(
        "Қандай хизмат керак?" if lang == "uz" else "Какой тип заказа?",
        reply_markup=order_type_keyboard(lang),
    )


@router.message(PassengerOrder.order_type)
async def passenger_order_type(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    valid_uz = ["🧍 Йўловчи", "📦 Почта/буюм юбориш", "🧍 Yo'lovchi", "📦 Pochta/buyum yuborish"]
    valid_ru = ["🧍 Пассажир", "📦 Отправить посылку"]
    if message.text not in valid_uz + valid_ru:
        await message.answer(
            "Илтимос, тугмалардан бирини танланг." if lang == "uz" else "Пожалуйста, выберите один из вариантов.",
            reply_markup=order_type_keyboard(lang),
        )
        return
    is_parcel = message.text in ["📦 Почта/буюм юбориш", "📦 Pochta/buyum yuborish", "📦 Отправить посылку"]
    await state.update_data(order_type="parcel" if is_parcel else "passenger")
    await state.set_state(PassengerOrder.from_country)
    await message.answer(
        "<b>Қайси давлатдан йўлга чиқасиз?</b>" if lang == "uz" else "<b>Из какой страны выезжаете?</b>",
        reply_markup=country_keyboard(lang),
        parse_mode="HTML",
    )


@router.message(PassengerOrder.from_country)
async def passenger_from_country(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    if message.text == back_button(lang):
        await state.clear()
        await message.answer("Бекор қилинди." if lang == "uz" else "Отменено.", reply_markup=main_menu(False, lang))
        return
    selected_country = country_code(message.text)
    if not selected_country:
        await message.answer(
            "<b>Давлатни тугмадан танланг:</b>" if lang == "uz" else "<b>Выберите страну кнопкой:</b>",
            reply_markup=country_keyboard(lang),
            parse_mode="HTML",
        )
        return
    await state.update_data(from_country=selected_country)
    await state.set_state(PassengerOrder.from_city)
    await message.answer(
        "<b>Қайси вилоят ёки шаҳардан кетасиз?</b>" if lang == "uz" else "<b>Из какой области или города выезжаете?</b>",
        reply_markup=city_keyboard(lang, selected_country),
        parse_mode="HTML",
    )


@router.message(PassengerOrder.from_city)
async def passenger_from_city(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    if message.text == back_button(lang):
        await state.set_state(PassengerOrder.from_country)
        await message.answer(
            "<b>Қайси давлатдан йўлга чиқасиз?</b>" if lang == "uz" else "<b>Из какой страны выезжаете?</b>",
            reply_markup=country_keyboard(lang),
            parse_mode="HTML",
        )
        return
    if message.text not in CITIES or city_country(message.text) != data.get("from_country"):
        await message.answer(
            "Вилоят ёки шаҳарни тугмалардан танланг." if lang == "uz" else "Выберите область или город кнопкой.",
            reply_markup=city_keyboard(lang, data.get("from_country")),
        )
        return
    await state.update_data(from_city=message.text, from_city_base=message.text)
    await state.set_state(PassengerOrder.to_city)
    await message.answer(
        "<b>Қайси вилоят ёки шаҳарга борасиз?</b>" if lang == "uz" else "<b>В какую область или город едете?</b>",
        reply_markup=city_keyboard(lang, opposite_country(message.text)),
        parse_mode="HTML",
    )


@router.message(PassengerOrder.to_city)
async def passenger_to_city(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    if message.text == back_button(lang):
        await state.set_state(PassengerOrder.from_city)
        await message.answer(
            "<b>Қайси вилоят ёки шаҳардан кетасиз?</b>" if lang == "uz" else "<b>Из какой области или города выезжаете?</b>",
            reply_markup=city_keyboard(lang, data.get("from_country")),
            parse_mode="HTML",
        )
        return
    expected_country = opposite_country(data.get("from_city_base"))
    if message.text not in CITIES or opposite_country(message.text) == expected_country:
        await message.answer(
            "Йўналиш 🇺🇿 Ўзбекистон ва 🇷🇺 Россия орасида бўлиши керак. Вилоят ёки шаҳарни тугмалардан танланг."
            if lang == "uz"
            else "Маршрут должен быть между 🇺🇿 Узбекистаном и 🇷🇺 Россией. Выберите область или город кнопкой.",
            reply_markup=city_keyboard(lang, expected_country),
        )
        return
    if message.text == data.get("from_city"):
        await message.answer("Борадиган шаҳар кетадиган шаҳар билан бир хил бўлмасин." if lang == "uz" else "Город назначения не должен совпадать с городом отправления.")
        return
    await state.update_data(to_city=message.text, to_city_base=message.text)
    await state.set_state(PassengerOrder.location)
    await message.answer("Энди аниқ олиб кетиш локациянгизни юборинг:" if lang == "uz" else "Теперь отправьте точную локацию посадки:", reply_markup=location_keyboard(lang))


@router.message(PassengerOrder.location)
async def passenger_location(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    if not message.location:
        await message.answer("Илтимос, тугма орқали локацияни юборинг." if lang == "uz" else "Пожалуйста, отправьте локацию через кнопку.", reply_markup=location_keyboard(lang))
        return
    await state.update_data(
        latitude=message.location.latitude,
        longitude=message.location.longitude,
    )
    if data.get("prefill_trip_id"):
        await state.set_state(PassengerOrder.passengers_count)
        await message.answer("Нечта йўловчи?" if lang == "uz" else "Сколько пассажиров?")
        return
    await state.set_state(PassengerOrder.date)
    await message.answer("Қайси сана кетасиз?" if lang == "uz" else "На какую дату поездка?", reply_markup=date_keyboard(lang))


@router.message(PassengerOrder.date)
async def passenger_date(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    date_value = parse_date_choice(message.text)
    today = datetime.now(timezone(timedelta(hours=5))).date().isoformat()
    if not date_value or date_value < today:
        await message.answer(
            "Илтимос, санани тугмадан танланг ёки YYYY-MM-DD форматида ёзинг."
            if lang == "uz"
            else "Выберите дату кнопкой или введите её в формате ГГГГ-ММ-ДД.",
            reply_markup=date_keyboard(lang),
        )
        return
    await state.update_data(date=date_value, time=NEGOTIABLE_TIME)
    order_type = data.get("order_type", "passenger")
    if order_type == "parcel":
        await state.update_data(passengers_count=0)
        await state.set_state(PassengerOrder.parcel_weight)
        await message.answer(
            f"Почта оғирлигини килограммда киритинг. 1 кг = {PARCEL_PRICE_PER_KG_RUB} рубль."
            if lang == "uz"
            else f"Введите вес посылки в килограммах. 1 кг = {PARCEL_PRICE_PER_KG_RUB} рублей.",
        )
        return
    await state.set_state(PassengerOrder.passengers_count)
    await message.answer("Нечта йўловчи?" if lang == "uz" else "Сколько пассажиров?")


@router.message(PassengerOrder.passengers_count)
async def passenger_count(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    count = clean_int(message.text)
    if not count or count < 1 or count > 8:
        await message.answer("Йўловчи сонини 1 дан 8 гача рақам билан киритинг." if lang == "uz" else "Введите количество пассажиров от 1 до 8.")
        return
    await state.update_data(passengers_count=count)
    await state.set_state(PassengerOrder.has_female_passenger)
    await message.answer(
        "Йўловчилар орасида аёл киши борми?" if lang == "uz" else "Есть ли среди пассажиров женщина?",
        reply_markup=yes_no_keyboard(lang),
    )


@router.message(PassengerOrder.has_female_passenger)
async def passenger_female_flag(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    if not is_yes(message.text) and not is_no(message.text):
        await message.answer(
            "Илтимос, Ҳа ёки Йўқ тугмасини танланг." if lang == "uz" else "Пожалуйста, выберите Да или Нет.",
            reply_markup=yes_no_keyboard(lang),
        )
        return
    await state.update_data(has_female_passenger=is_yes(message.text))
    await state.set_state(PassengerOrder.roof_luggage)
    await message.answer("Том багаж керакми?" if lang == "uz" else "Нужен багажник на крыше?", reply_markup=yes_no_keyboard(lang))


@router.message(PassengerOrder.parcel_weight)
async def passenger_parcel_weight(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    weight = clean_weight(message.text)
    if weight is None or weight < 0.1 or weight > 100:
        await message.answer(
            "Оғирликни 0,1 кг дан 100 кг гача рақам билан киритинг. Масалан: 2,5"
            if lang == "uz"
            else "Введите вес числом от 0,1 до 100 кг. Например: 2,5"
        )
        return
    parcel_price_rub = round(weight * PARCEL_PRICE_PER_KG_RUB)
    await state.update_data(parcel_weight_kg=weight, parcel_price_rub=parcel_price_rub)
    await state.set_state(PassengerOrder.roof_luggage)
    await message.answer(
        (
            f"Ҳисоб: <b>{format_weight(weight)} кг × {PARCEL_PRICE_PER_KG_RUB} рубль = {parcel_price_rub} рубль</b>\n\n"
            "Том багаж керакми? (Катта буюмлар учун)"
            if lang == "uz"
            else f"Расчёт: <b>{format_weight(weight)} кг × {PARCEL_PRICE_PER_KG_RUB} рублей = {parcel_price_rub} рублей</b>\n\nНужен багажник на крыше?"
        ),
        reply_markup=yes_no_keyboard(lang),
        parse_mode="HTML",
    )


@router.message(PassengerOrder.roof_luggage)
async def passenger_roof_luggage(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    if not is_yes(message.text) and not is_no(message.text):
        await message.answer("Илтимос, Ҳа ёки Йўқ тугмасини танланг." if lang == "uz" else "Пожалуйста, выберите Да или Нет.", reply_markup=yes_no_keyboard(lang))
        return
    await state.update_data(roof_luggage="Ҳа" if is_yes(message.text) else "Йўқ")
    if data.get("prefill_trip_id"):
        await state.update_data(max_price=None)
        await state.set_state(PassengerOrder.comment)
        await message.answer("Қўшимча изоҳ борми?" if lang == "uz" else "Есть дополнительный комментарий?", reply_markup=skip_keyboard(lang))
        return
    if data.get("order_type") == "parcel":
        await state.update_data(max_price=None)
        await state.set_state(PassengerOrder.comment)
        await message.answer("Қўшимча изоҳ борми?" if lang == "uz" else "Есть дополнительный комментарий?", reply_markup=skip_keyboard(lang))
        return
    await state.set_state(PassengerOrder.max_price)
    await message.answer("Сизга максимал қайси нарх маъқул?" if lang == "uz" else "Какая максимальная цена вам подходит?", reply_markup=max_price_keyboard(lang))


@router.message(PassengerOrder.max_price)
async def passenger_max_price(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    if is_any_price(message.text):
        await state.update_data(max_price=None)
    else:
        price = clean_int(message.text)
        if not price or price < 100000 or price > 10000000:
            await message.answer(
                "Нархни тугмалардан танланг ёки 100 000–10 000 000 сўм оралиғида киритинг."
                if lang == "uz"
                else "Выберите цену кнопкой или введите от 100 000 до 10 000 000 сум.",
                reply_markup=max_price_keyboard(lang),
            )
            return
        await state.update_data(max_price=price)
    await state.set_state(PassengerOrder.comment)
    await message.answer("Қўшимча изоҳ борми?" if lang == "uz" else "Есть дополнительный комментарий?", reply_markup=skip_keyboard(lang))


@router.message(PassengerOrder.comment)
async def passenger_comment(message: Message, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    comment = None if is_skip_comment(message.text) else valid_text(message.text, 1, 500)
    if not is_skip_comment(message.text) and not comment:
        await message.answer(
            "Изоҳ 500 белгидан ошмасин." if lang == "uz" else "Комментарий не должен превышать 500 символов.",
            reply_markup=skip_keyboard(lang),
        )
        return

    async with database.SessionLocal() as session:
        result = await session.execute(select(User).where(User.telegram_id == message.from_user.id))
        user = result.scalar_one()
        active_orders = await session.scalar(
            select(func.count(Order.id))
            .where(Order.passenger_id == user.id)
            .where(Order.status.in_(["searching_driver", "accepted"]))
        )
        if (active_orders or 0) >= 3:
            await state.clear()
            await message.answer(
                "Сизда 3 та фаол буюртма бор. Янгисини очишдан олдин биттасини якунланг ёки бекор қилинг."
                if lang == "uz"
                else "У вас уже 3 активных заказа. Завершите или отмените один из них.",
                reply_markup=main_menu(is_admin(message.from_user.id), lang),
            )
            return
        order = Order(
            passenger_id=user.id,
            from_city=data["from_city"],
            to_city=data["to_city"],
            date=data["date"],
            time=data["time"],
            passengers_count=data["passengers_count"],
            price_per_person=data["max_price"],
            roof_luggage=data["roof_luggage"],
            comment=comment,
            order_type=data.get("order_type", "passenger"),
            parcel_weight_kg=data.get("parcel_weight_kg"),
            parcel_price_rub=data.get("parcel_price_rub"),
            has_female_passenger=data.get("has_female_passenger", False),
        )
        session.add(order)
        await session.commit()
        await session.refresh(order)
        location = OrderLocation(
            order_id=order.id,
            latitude=data["latitude"],
            longitude=data["longitude"],
        )
        session.add(location)
        await session.commit()

        if data.get("prefill_trip_id"):
            trip_result = await session.execute(
                select(DriverTrip, Driver, User)
                .join(Driver, DriverTrip.driver_id == Driver.id)
                .join(User, Driver.user_id == User.id)
                .where(DriverTrip.id == data["prefill_trip_id"])
                .where(DriverTrip.status == "active")
                .where(Driver.status == "active")
            )
            selected = trip_result.first()
            if selected:
                selected_trip, selected_driver, selected_driver_user = selected
                if (
                    selected_trip.available_seats >= order.passengers_count
                    and (not is_yes(order.roof_luggage) or is_yes(selected_trip.roof_luggage))
                ):
                    order.driver_id = selected_driver.id
                    await session.commit()
                else:
                    selected = None

            await state.clear()
            if not selected:
                lang = data.get("lang", await get_user_language(message.from_user.id))
                await message.answer(
                    "Танланган ҳайдовчида жой қолмаган ёки шартлар мос келмади."
                    if lang == "uz"
                    else "У выбранного водителя не осталось мест или условия не совпали.",
                    reply_markup=main_menu(is_admin(message.from_user.id), lang),
                )
                return

            driver_text = "🚕 <b>Танланган йўналиш учун янги сўров</b>\n\n" + format_order_for_driver(order, location)
            sent_message = await bot.send_message(
                selected_driver_user.telegram_id,
                driver_text,
                reply_markup=order_keyboard(order.id, selected_driver_user.language or "uz"),
                parse_mode="HTML",
            )
            session.add(OrderMessage(
                order_id=order.id,
                driver_user_id=selected_driver_user.id,
                chat_id=selected_driver_user.telegram_id,
                message_id=sent_message.message_id,
            ))
            await session.commit()
            location_message = await bot.send_location(
                selected_driver_user.telegram_id, location.latitude, location.longitude
            )
            await remember_order_artifact(
                order.id, selected_driver_user.id, "location_message_id", location_message.message_id
            )
            await message.answer(
                (
                    "Сўровингиз ҳайдовчига юборилди. Жавобини кутинг."
                    if lang == "uz"
                    else "Ваш запрос отправлен водителю. Ожидайте ответа."
                ),
                reply_markup=main_menu(is_admin(message.from_user.id), lang),
            )
            return

        trips_query = (
            select(DriverTrip, Driver, User)
            .join(Driver, DriverTrip.driver_id == Driver.id)
            .join(User, Driver.user_id == User.id)
            .where(Driver.status == "active")
            .where(DriverTrip.status == "active")
            .where(DriverTrip.from_city == order.from_city)
            .where(DriverTrip.to_city == order.to_city)
            .where(DriverTrip.date == order.date)
            .where(time_match_condition(order.time))
            .where(DriverTrip.available_seats >= order.passengers_count)
        )
        if is_yes(order.roof_luggage):
            trips_query = trips_query.where(DriverTrip.roof_luggage.in_(["Ҳа", "Ha", "Да"]))
        trips = await session.execute(trips_query)
        rows = trips.all()
        matched = []
        seen_driver_users = set()
        for row in rows:
            driver_user = row[2]
            if driver_user.id in seen_driver_users:
                continue
            seen_driver_users.add(driver_user.id)
            matched.append(row)
        passenger_matched = [
            row
            for row in matched
            if not order.price_per_person or row[0].price_per_person <= order.price_per_person
        ]

    text = format_order_for_driver(order, location)
    for _trip, _driver, driver_user in matched:
        sent_message = await bot.send_message(
            driver_user.telegram_id,
            text,
            reply_markup=order_keyboard(order.id, driver_user.language or "uz"),
            parse_mode="HTML",
        )
        async with database.SessionLocal() as session:
            session.add(
                OrderMessage(
                    order_id=order.id,
                    driver_user_id=driver_user.id,
                    chat_id=driver_user.telegram_id,
                    message_id=sent_message.message_id,
                )
            )
            await session.commit()
        location_message = await bot.send_location(
            driver_user.telegram_id, location.latitude, location.longitude
        )
        await remember_order_artifact(
            order.id, driver_user.id, "location_message_id", location_message.message_id
        )

    await state.clear()
    if order.order_type == "parcel" and matched:
        await message.answer(
            (
                f"Почта буюртмангиз {len(matched)} та мос ҳайдовчига юборилди.\n"
                f"Ҳисобланган нарх: {format_weight(order.parcel_weight_kg)} кг × {PARCEL_PRICE_PER_KG_RUB} рубль = {order.parcel_price_rub} рубль."
                if lang == "uz"
                else f"Заказ на посылку отправлен подходящим водителям: {len(matched)}.\n"
                     f"Расчётная цена: {format_weight(order.parcel_weight_kg)} кг × {PARCEL_PRICE_PER_KG_RUB} рублей = {order.parcel_price_rub} рублей."
            )
        )
    elif passenger_matched:
        await message.answer(
            f"{len(passenger_matched)} та нархингизга мос ҳайдовчи топилди. Ўзингизга маъқулини танланг:"
            if lang == "uz"
            else f"Найдено водителей по вашей цене: {len(passenger_matched)}. Выберите подходящего:"
        )
        for trip, driver, _driver_user in passenger_matched:
            await message.answer(format_trip_for_passenger(trip, driver), reply_markup=trip_select_keyboard(trip.id, lang), parse_mode="HTML")
    else:
        await publish_order_to_channel(bot, order.id)
        await message.answer(
            (
                (
                    "Ҳозирча почтангизга мос ҳайдовчи топилмади. Эълон каналга жойлаштирилди."
                    if order.order_type == "parcel"
                    else "Буюртмангиз ҳайдовчиларга юборилди.\n"
                         "Ҳозирча сиз танлаган максимал нархга мос ҳайдовчи топилмади. "
                         "Эълонингиз тезроқ ҳайдовчига етиши учун каналга ҳам жойлаштирилди."
                )
                if lang == "uz"
                else (
                    "Пока не найден подходящий водитель для посылки. Объявление размещено в канале."
                    if order.order_type == "parcel"
                    else "Ваш заказ отправлен водителям.\n"
                         "Пока не найден водитель по указанной максимальной цене. "
                         "Для ускорения поиска объявление также размещено в канале."
                )
            )
        )
    await message.answer(
        "Асосий меню" if lang == "uz" else "Главное меню",
        reply_markup=main_menu(is_admin(message.from_user.id), lang),
    )


@router.message(F.text == "Ҳайдовчиман")
@router.message(F.text == "🚘 Ҳайдовчиман")
@router.message(F.text == "Haydovchiman")
@router.message(F.text == "🚘 Haydovchiman")
@router.message(F.text == "Я водитель")
@router.message(F.text == "🚘 Я водитель")
async def driver_start(message: Message, state: FSMContext) -> None:
    await get_or_create_user(message)
    lang = await get_user_language(message.from_user.id)
    await state.clear()
    await state.update_data(lang=lang)

    async with database.SessionLocal() as session:
        result = await session.execute(select(User).where(User.telegram_id == message.from_user.id))
        user = result.scalar_one()
        user.role = "driver"
        driver_result = await session.execute(select(Driver).where(Driver.user_id == user.id))
        driver = driver_result.scalar_one_or_none()
        await session.commit()

    if driver and driver.status == "active":
        if lang == "ru":
            text = (
                "Вы подтверждены как водитель.\n"
                "Добавление маршрута пока бесплатно.\n"
                "Ваше объявление выйдет в канал, пассажиры выберут вас через бот."
            )
        else:
            text = (
                "Сиз ҳайдовчи сифатида тасдиқлангансиз.\n"
                "Йўналиш қўшиш ҳозирча бепул.\n"
                "Эълонингиз каналга чиқади ва йўловчилар бот орқали сизни танлайди."
            )
        await message.answer(text, reply_markup=driver_menu(lang))
        return
    if driver and driver.status == "pending":
        await message.answer("Аризангиз админга юборилган. Тасдиқланишини кутинг." if lang == "uz" else "Ваша заявка отправлена админу. Ожидайте подтверждения.")
        return

    await state.set_state(DriverRegister.phone)
    text = (
        "Ҳайдовчилар учун тест даврида эълон жойлаш бепул.\n\n"
        "Телефон рақамингизни юборинг:"
        if lang == "uz"
        else "Для водителей размещение объявлений в тестовый период бесплатно.\n\nОтправьте номер телефона:"
    )
    await message.answer(text, reply_markup=phone_keyboard(lang))


def driver_menu(lang: str = "uz") -> ReplyKeyboardMarkup:
    from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

    if lang == "ru":
        keyboard = [
            [KeyboardButton(text="Добавить маршрут")],
            [KeyboardButton(text="Подходящие заказы"), KeyboardButton(text="Мои маршруты")],
            [KeyboardButton(text="Мои заказы")],
            [KeyboardButton(text="Главное меню")],
        ]
    else:
        keyboard = [
            [KeyboardButton(text="Йўналиш қўшиш")],
            [KeyboardButton(text="Мос буюртмалар"), KeyboardButton(text="Менинг йўналишларим")],
            [KeyboardButton(text="Буюртмаларим")],
            [KeyboardButton(text="Асосий меню")],
        ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
    )


@router.message(DriverRegister.phone)
async def driver_phone(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", "uz")
    phone = normalize_phone(message.contact.phone_number if message.contact else message.text)
    if not phone:
        await message.answer(
            "Телефон рақамини тўғри киритинг ёки тугма орқали юборинг."
            if lang == "uz"
            else "Введите корректный номер или отправьте его кнопкой.",
            reply_markup=phone_keyboard(lang),
        )
        return
    await state.update_data(phone=phone)
    await state.set_state(DriverRegister.full_name)
    await message.answer("Исм-фамилиянгизни киритинг:" if lang == "uz" else "Введите имя и фамилию:")


@router.message(DriverRegister.full_name)
async def driver_full_name(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", "uz")
    value = valid_text(message.text, 2, 100)
    if not value:
        await message.answer("Исм 2–100 белги бўлиши керак." if lang == "uz" else "Имя должно содержать 2–100 символов.")
        return
    await state.update_data(full_name=value)
    await state.set_state(DriverRegister.car_model)
    await message.answer("Машина модели? Масалан: Собалт" if lang == "uz" else "Модель машины? Например: Cobalt")


@router.message(DriverRegister.car_model)
async def driver_car_model(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", "uz")
    value = valid_text(message.text, 2, 50)
    if not value:
        await message.answer("Машина модели 2–50 белги бўлиши керак." if lang == "uz" else "Модель должна содержать 2–50 символов.")
        return
    await state.update_data(car_model=value)
    await state.set_state(DriverRegister.car_color)
    await message.answer("Машина ранги? Масалан: оқ" if lang == "uz" else "Цвет машины? Например: белый")


@router.message(DriverRegister.car_color)
async def driver_car_color(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", "uz")
    value = valid_text(message.text, 2, 30)
    if not value:
        await message.answer("Машина ранги 2–30 белги бўлиши керак." if lang == "uz" else "Цвет должен содержать 2–30 символов.")
        return
    await state.update_data(car_color=value)
    await state.set_state(DriverRegister.car_number)
    await message.answer("Давлат рақами? Масалан: 01 А 123 БС" if lang == "uz" else "Госномер? Например: 01 A 123 BC")


@router.message(DriverRegister.car_number)
async def driver_car_number(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", "uz")
    value = valid_text(message.text, 3, 20)
    if not value or not any(character.isdigit() for character in value):
        await message.answer("Давлат рақамини тўғри киритинг." if lang == "uz" else "Введите корректный госномер.")
        return
    await state.update_data(car_number=value.upper())
    await state.set_state(DriverRegister.seats_count)
    await message.answer(
        "Нечта бўш жой билан ишлайсиз? Масалан: 4"
        if lang == "uz"
        else "Сколько свободных мест у вас есть? Например: 4"
    )


@router.message(DriverRegister.seats_count)
async def driver_seats(message: Message, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    lang = data.get("lang", "uz")
    seats = clean_int(message.text)
    if not seats or seats < 1 or seats > 8:
        await message.answer(
            "Ўриндиқлар сонини 1 дан 8 гача киритинг."
            if lang == "uz"
            else "Введите количество мест от 1 до 8."
        )
        return

    await state.update_data(seats_count=seats)
    await state.set_state(DriverRegister.car_front_photo)
    await message.answer(
        "Машинанинг ОЛД томонидан расмини юборинг."
        if lang == "uz"
        else "Отправьте фото машины спереди."
    )


@router.message(DriverRegister.car_front_photo)
async def driver_front_photo(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", "uz")
    if not message.photo:
        await message.answer(
            "Илтимос, машинанинг ОЛД расмини фото қилиб юборинг."
            if lang == "uz"
            else "Пожалуйста, отправьте фото машины спереди."
        )
        return
    await state.update_data(car_front_photo=message.photo[-1].file_id)
    await state.set_state(DriverRegister.tech_passport_photo)
    await message.answer(
        "Энди автомобил тех пасспорти расмини юборинг."
        if lang == "uz"
        else "Теперь отправьте фото техпаспорта автомобиля."
    )


@router.message(DriverRegister.car_back_photo)
async def driver_back_photo(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", "uz")
    if not message.photo:
        await message.answer(
            "Илтимос, машинанинг ОРҚА расмини фото қилиб юборинг."
            if lang == "uz"
            else "Пожалуйста, отправьте фото машины сзади."
        )
        return
    await state.update_data(car_back_photo=message.photo[-1].file_id)
    await state.set_state(DriverRegister.car_side_photo)
    await message.answer(
        "Энди машинанинг ЁН томонидан расмини юборинг."
        if lang == "uz"
        else "Теперь отправьте фото машины сбоку."
    )


@router.message(DriverRegister.car_side_photo)
async def driver_side_photo(message: Message, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    lang = data.get("lang", "uz")
    if not message.photo:
        await message.answer(
            "Илтимос, машинанинг ЁН расмини фото қилиб юборинг."
            if lang == "uz"
            else "Пожалуйста, отправьте фото машины сбоку."
        )
        return
    await state.update_data(car_side_photo=message.photo[-1].file_id)
    await state.set_state(DriverRegister.driver_license_photo)
    await message.answer(
        "Энди ҳайдовчилик гувоҳномангиз (права) расмини юборинг."
        if lang == "uz"
        else "Теперь отправьте фото водительского удостоверения."
    )


@router.message(DriverRegister.driver_license_photo)
async def driver_license_photo(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    lang = data.get("lang", "uz")
    if not message.photo:
        await message.answer(
            "Илтимос, ҳайдовчилик гувоҳномангиз (права) расмини юборинг."
            if lang == "uz"
            else "Пожалуйста, отправьте фото водительского удостоверения."
        )
        return
    await state.update_data(driver_license_photo=message.photo[-1].file_id)
    await state.set_state(DriverRegister.tech_passport_photo)
    await message.answer(
        "Энди автомобил тех пасспорти расмини юборинг."
        if lang == "uz"
        else "Теперь отправьте фото техпаспорта автомобиля."
    )


@router.message(DriverRegister.tech_passport_photo)
async def driver_tech_passport_photo(message: Message, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    lang = data.get("lang", "uz")
    if not message.photo:
        await message.answer(
            "Илтимос, автомобил тех пасспорти расмини юборинг."
            if lang == "uz"
            else "Пожалуйста, отправьте фото техпаспорта автомобиля."
        )
        return
    await state.update_data(tech_passport_photo=message.photo[-1].file_id)
    data = await state.get_data()
    async with database.SessionLocal() as session:
        result = await session.execute(select(User).where(User.telegram_id == message.from_user.id))
        user = result.scalar_one()
        user.phone = data["phone"]
        user.full_name = data["full_name"]
        user.role = "driver"
        driver_result = await session.execute(select(Driver).where(Driver.user_id == user.id))
        driver = driver_result.scalar_one_or_none()
        if driver:
            driver.car_model = data["car_model"]
            driver.car_color = data["car_color"]
            driver.car_number = data["car_number"]
            driver.seats_count = data["seats_count"]
            driver.status = "pending"
            await session.execute(delete(DriverPhoto).where(DriverPhoto.driver_id == driver.id))
        else:
            driver = Driver(
                user_id=user.id,
                car_model=data["car_model"],
                car_color=data["car_color"],
                car_number=data["car_number"],
                seats_count=data["seats_count"],
                status="pending",
            )
            session.add(driver)
        await session.commit()
        await session.refresh(driver)
        session.add_all(
            [
                DriverPhoto(driver_id=driver.id, photo_type="front", file_id=data["car_front_photo"]),
                DriverPhoto(driver_id=driver.id, photo_type="tech_passport", file_id=data["tech_passport_photo"]),
            ]
        )
        await session.commit()

    admin_text = (
        f"✅ Янги ҳайдовчи #{driver.id}\n\n"
        f"👤 Исм: {data['full_name']}\n"
        f"📞 Телефон: {data['phone']}\n"
        f"🚗 Машина: {data['car_model']} {data['car_color']}\n"
        f"🔢 Рақам: {data['car_number']}\n"
        f"💺 Ўриндиқ: {data['seats_count']}\n\n"
        f"Қуйида фотолар келади. Тасдиқлаш ёки рад этиш учун тугмалардан фойдаланинг."
    )
    notified_admins = 0
    for admin_id in config.admin_ids:
        logging.info("Админга юборилмоқда: admin_id=%s", admin_id)
        try:
            await bot.send_message(admin_id, admin_text, reply_markup=admin_driver_keyboard(driver.id))
            notified_admins += 1
            logging.info("Админ хабари юборилди: admin_id=%s driver_id=%s", admin_id, driver.id)
        except Exception as exc:
            logging.error("Админ хабари юборилмади: admin_id=%s error=%s", admin_id, exc)
            continue

        for file_id, caption in (
            (data["car_front_photo"], "🚗 Машинанинг олд кўриниши"),
            (data["tech_passport_photo"], "📄 Автомобиль техпаспорти"),
        ):
            try:
                await bot.send_photo(admin_id, photo=file_id, caption=caption)
            except Exception as exc:
                logging.error(
                    "Ҳайдовчи расми юборилмади admin_id=%s driver_id=%s error=%s",
                    admin_id,
                    driver.id,
                    exc,
                )

    await state.clear()
    if notified_admins:
        await message.answer(
            "Аризангиз админга юборилди. Тасдиқланишини кутинг."
            if data.get("lang", "uz") == "uz"
            else "Ваша заявка отправлена администратору. Ожидайте подтверждения."
        )
    else:
        await message.answer(
            "Аризангиз сақланди, лекин админга хабар юборишда хато чиқди. Админ билан боғланинг."
            if data.get("lang", "uz") == "uz"
            else "Заявка сохранена, но уведомление администратору не отправилось. Свяжитесь с администратором."
        )


@router.message(F.text == "Йўналиш қўшиш")
@router.message(F.text == "Yo'nalish qo'shish")
@router.message(F.text == "Добавить маршрут")
async def trip_start(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(Driver, User)
            .join(User, Driver.user_id == User.id)
            .where(User.telegram_id == message.from_user.id)
        )
        row = result.first()
    if not row or row[0].status != "active":
        await message.answer(
            "Аввал админ сизни ҳайдовчи сифатида тасдиқлаши керак."
            if lang == "uz" else "Сначала администратор должен подтвердить вас как водителя."
        )
        return

    await state.update_data(lang=lang)
    await state.set_state(DriverTripCreate.from_country)
    await message.answer(
        "<b>Қайси давлатдан йўлга чиқасиз?</b>" if lang == "uz" else "<b>Из какой страны выезжаете?</b>",
        reply_markup=country_keyboard(lang),
        parse_mode="HTML",
    )


@router.message(DriverTripCreate.from_country)
async def trip_from_country(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    if message.text == back_button(lang):
        await state.clear()
        await message.answer("Бекор қилинди." if lang == "uz" else "Отменено.", reply_markup=driver_menu(lang))
        return
    selected_country = country_code(message.text)
    if not selected_country:
        await message.answer(
            "<b>Давлатни тугмадан танланг:</b>" if lang == "uz" else "<b>Выберите страну кнопкой:</b>",
            reply_markup=country_keyboard(lang),
            parse_mode="HTML",
        )
        return
    await state.update_data(from_country=selected_country)
    await state.set_state(DriverTripCreate.from_city)
    await message.answer(
        "<b>Қайси вилоят ёки шаҳардан кетасиз?</b>" if lang == "uz" else "<b>Из какой области или города выезжаете?</b>",
        reply_markup=city_keyboard(lang, selected_country),
        parse_mode="HTML",
    )


@router.message(DriverTripCreate.from_city)
async def trip_from_city(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    data = await state.get_data()
    if message.text == back_button(lang):
        await state.set_state(DriverTripCreate.from_country)
        await message.answer(
            "<b>Қайси давлатдан йўлга чиқасиз?</b>" if lang == "uz" else "<b>Из какой страны выезжаете?</b>",
            reply_markup=country_keyboard(lang),
            parse_mode="HTML",
        )
        return
    if message.text not in CITIES or city_country(message.text) != data.get("from_country"):
        await message.answer(
            "Вилоят ёки шаҳарни тугмалардан танланг." if lang == "uz" else "Выберите область или город кнопкой.",
            reply_markup=city_keyboard(lang, data.get("from_country")),
        )
        return
    await state.update_data(from_city=message.text, from_city_base=message.text)
    await state.set_state(DriverTripCreate.to_city)
    await message.answer(
        "<b>Қайси вилоят ёки шаҳарга борасиз?</b>" if lang == "uz" else "<b>В какую область или город едете?</b>",
        reply_markup=city_keyboard(lang, opposite_country(message.text)),
        parse_mode="HTML",
    )


@router.message(DriverTripCreate.to_city)
async def trip_to_city(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    if message.text == back_button(lang):
        await state.set_state(DriverTripCreate.from_city)
        data = await state.get_data()
        await message.answer(
            "<b>Қайси вилоят ёки шаҳардан кетасиз?</b>" if lang == "uz" else "<b>Из какой области или города выезжаете?</b>",
            reply_markup=city_keyboard(lang, data.get("from_country")),
            parse_mode="HTML",
        )
        return
    data = await state.get_data()
    expected_country = opposite_country(data.get("from_city_base"))
    if message.text not in CITIES or opposite_country(message.text) == expected_country:
        await message.answer(
            "Йўналиш 🇺🇿 Ўзбекистон ва 🇷🇺 Россия орасида бўлиши керак. Вилоят ёки шаҳарни тугмалардан танланг."
            if lang == "uz"
            else "Маршрут должен быть между 🇺🇿 Узбекистаном и 🇷🇺 Россией. Выберите область или город кнопкой.",
            reply_markup=city_keyboard(lang, expected_country),
        )
        return
    if message.text == data.get("from_city"):
        await message.answer("Борадиган шаҳар кетадиган шаҳар билан бир хил бўлмасин." if lang == "uz" else "Город назначения не должен совпадать с городом отправления.")
        return
    await state.update_data(to_city=message.text, to_city_base=message.text)
    await state.set_state(DriverTripCreate.date)
    await message.answer("Қайси сана кетасиз?" if lang == "uz" else "На какую дату поездка?", reply_markup=date_keyboard(lang))


@router.message(DriverTripCreate.date)
async def trip_date(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    if message.text == back_button(lang):
        data = await state.get_data()
        await state.set_state(DriverTripCreate.to_city)
        await message.answer(
            "<b>Қайси вилоят ёки шаҳарга борасиз?</b>"
            if lang == "uz"
            else "<b>В какую область или город едете?</b>",
            reply_markup=city_keyboard(lang, opposite_country(data.get("from_city_base"))),
            parse_mode="HTML",
        )
        return
    date_part = parse_date_choice(message.text)
    today = datetime.now(timezone(timedelta(hours=5))).date().isoformat()
    if not date_part or date_part < today:
        await message.answer("Илтимос, тугмалардан бирини танланг ёки санани YYYY-MM-DD форматида ёзинг." if lang == "uz" else "Выберите одну из кнопок или введите дату в формате ГГГГ-ММ-ДД.")
        return
    await state.update_data(date=date_part)
    await state.set_state(DriverTripCreate.time)
    await message.answer("Соат нечида кетасиз?" if lang == "uz" else "Во сколько выезжаете?", reply_markup=time_keyboard(lang))


@router.message(DriverTripCreate.time)
async def trip_time(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    if message.text == back_button(lang):
        await state.set_state(DriverTripCreate.date)
        await message.answer("Қайси сана кетасиз?", reply_markup=date_keyboard(lang))
        return
    time_value = normalize_time_choice(message.text)
    if not time_value:
        await message.answer(
            "Вақтни тугмадан танланг ёки HH:MM форматида киритинг."
            if lang == "uz"
            else "Выберите время кнопкой или введите в формате ЧЧ:ММ.",
            reply_markup=time_keyboard(lang),
        )
        return
    await state.update_data(time=time_value)
    await state.set_state(DriverTripCreate.available_seats)
    await message.answer("Бўш жой сони нечта?" if lang == "uz" else "Сколько свободных мест?")


@router.message(DriverTripCreate.client_time)
async def trip_client_time(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    if message.text == back_button(lang):
        await state.set_state(DriverTripCreate.time)
        await message.answer("Соат нечида кетасиз?" if lang == "uz" else "Во сколько выезжаете?", reply_markup=time_keyboard(lang))
        return
    time_value = normalize_time_choice(message.text)
    if not time_value or time_value.startswith(("⚡", "🕐")):
        await message.answer("Вақтни HH:MM форматида киритинг." if lang == "uz" else "Введите время в формате ЧЧ:ММ.")
        return
    await state.update_data(time=time_value)
    await state.set_state(DriverTripCreate.available_seats)
    await message.answer("Бўш жой сони нечта?" if lang == "uz" else "Сколько свободных мест?")


@router.message(DriverTripCreate.available_seats)
async def trip_seats(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    seats = clean_int(message.text)
    if not seats or seats < 1 or seats > 8:
        await message.answer("Бўш жой сонини 1 дан 8 гача киритинг." if lang == "uz" else "Введите количество мест от 1 до 8.")
        return
    await state.update_data(available_seats=seats)
    await state.set_state(DriverTripCreate.price_per_person)
    await message.answer(
        "Бир киши учун нархни танланг ёки сўмда киритинг:"
        if lang == "uz"
        else "Выберите или введите цену за одного человека в сумах:",
        reply_markup=price_keyboard(lang),
    )


@router.message(DriverTripCreate.price_per_person)
async def trip_price(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    price = clean_int(message.text)
    if not price or price < 100000 or price > 10000000:
        await message.answer(
            "Нархни тугмалардан танланг ёки 100 000–10 000 000 сўм оралиғида киритинг."
            if lang == "uz"
            else "Выберите цену кнопкой или введите от 100 000 до 10 000 000 сум.",
            reply_markup=price_keyboard(lang),
        )
        return
    await state.update_data(price_per_person=price)
    await state.set_state(DriverTripCreate.roof_luggage)
    await message.answer("Машинада том багаж борми?" if lang == "uz" else "Есть ли у машины багажник на крыше?", reply_markup=yes_no_keyboard(lang))


@router.message(DriverTripCreate.roof_luggage)
async def trip_roof_luggage(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    if not is_yes(message.text) and not is_no(message.text):
        await message.answer("Илтимос, Ҳа ёки Йўқ тугмасини танланг." if lang == "uz" else "Выберите Да или Нет.", reply_markup=yes_no_keyboard(lang))
        return
    await state.update_data(roof_luggage="Ҳа" if is_yes(message.text) else "Йўқ", is_pickup_service=False)
    await state.set_state(DriverTripCreate.has_female_passenger)
    await message.answer("Йўловчилар орасида аёл киши борми?" if lang == "uz" else "Есть ли среди пассажиров женщина?", reply_markup=yes_no_keyboard(lang))


@router.message(DriverTripCreate.has_female_passenger)
async def trip_female_passenger(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    if not is_yes(message.text) and not is_no(message.text):
        await message.answer("Илтимос, Ҳа ёки Йўқ тугмасини танланг." if lang == "uz" else "Выберите Да или Нет.", reply_markup=yes_no_keyboard(lang))
        return
    await state.update_data(has_female_passenger=is_yes(message.text))
    await state.set_state(DriverTripCreate.comment)
    await message.answer("Қўшимча изоҳ борми?" if lang == "uz" else "Есть дополнительный комментарий?", reply_markup=skip_keyboard(lang))


@router.message(DriverTripCreate.comment)
async def trip_comment(message: Message, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    lang = data.get("lang", await get_user_language(message.from_user.id))
    comment = None if is_skip_comment(message.text) else valid_text(message.text, 1, 500)
    if not is_skip_comment(message.text) and not comment:
        await message.answer("Изоҳ 500 белгидан ошмасин." if lang == "uz" else "Комментарий не должен превышать 500 символов.", reply_markup=skip_keyboard(lang))
        return
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(Driver, User)
            .join(User, Driver.user_id == User.id)
            .where(User.telegram_id == message.from_user.id)
        )
        driver, _user = result.one()
        active_trips = await session.scalar(
            select(func.count(DriverTrip.id))
            .where(DriverTrip.driver_id == driver.id)
            .where(DriverTrip.status == "active")
        )
        if (active_trips or 0) >= 5:
            await state.clear()
            await message.answer(
                "Сизда 5 та фаол йўналиш бор. Янгисини очишдан олдин эскисини якунланг."
                if lang == "uz"
                else "У вас уже 5 активных маршрутов. Сначала завершите старый маршрут.",
                reply_markup=driver_menu(lang),
            )
            return
        trip = DriverTrip(
            driver_id=driver.id,
            from_city=data["from_city"],
            to_city=data["to_city"],
            date=data["date"],
            time=data["time"],
            available_seats=data["available_seats"],
            price_per_person=data["price_per_person"],
            roof_luggage=data["roof_luggage"],
            comment=comment,
            is_pickup_service=data.get("is_pickup_service", False),
            has_female_passenger=data.get("has_female_passenger", False),
        )
        session.add(trip)
        await session.commit()
        await session.refresh(trip)

        compatible_luggage = ["Йўқ", "Yo'q", "Нет"]
        if is_yes(trip.roof_luggage):
            compatible_luggage.extend(["Ҳа", "Ha", "Да"])
        orders_result = await session.execute(
            select(Order)
            .where(Order.status == "searching_driver")
            .where(Order.from_city == trip.from_city)
            .where(Order.to_city == trip.to_city)
            .where(Order.date == trip.date)
            .where(or_(
                Order.time == trip.time,
                Order.time == NEGOTIABLE_TIME,
                Order.time.in_(["⚡ Шошилинч", "⚡ Срочно", "⚡ Srochniy"]),
                trip.time in ["⚡ Шошилинч", "⚡ Срочно", "🕐 Мижоз вақти", "🕐 Время клиента", "⚡ Srochniy", "🕐 Klient vaqti"],
            ))
            .where(Order.passengers_count <= trip.available_seats)
            .where(or_(Order.roof_luggage.in_(compatible_luggage), Order.roof_luggage.is_(None)))
            .order_by(Order.id.desc())
            .limit(10)
        )
        matching_orders = orders_result.scalars().all()
        order_ids = [order.id for order in matching_orders]
        if order_ids:
            locations_result = await session.execute(select(OrderLocation).where(OrderLocation.order_id.in_(order_ids)))
            locations = {location.order_id: location for location in locations_result.scalars().all()}
        else:
            locations = {}

    await state.clear()
    await message.answer(
        (
            f"Йўналиш қўшилди ва каналга юборишга тайёрланди.\nБу хизмат тест даврида бепул.\n\nШу йўналиш бўйича {len(matching_orders)} та очиқ буюртма топилди."
            if lang == "uz"
            else f"Маршрут добавлен и подготовлен к публикации в канале.\nВ тестовый период услуга бесплатна.\n\nНайдено открытых заказов по маршруту: {len(matching_orders)}."
        ),
        reply_markup=driver_menu(lang),
    )
    for order in matching_orders:
        await message.answer(format_order_for_driver(order, locations.get(order.id)), reply_markup=order_keyboard(order.id, lang), parse_mode="HTML")

    if config.channel_id:
        try:
            channel_message = await bot.send_message(
                config.channel_id,
                format_channel_trip(trip, driver),
                reply_markup=channel_trip_keyboard(trip.id, config.bot_username),
                parse_mode="HTML",
            )
            async with database.SessionLocal() as session:
                db_trip = await session.get(DriverTrip, trip.id)
                if db_trip:
                    db_trip.channel_message_id = channel_message.message_id
                    await session.commit()
            await message.answer(f"Эълон каналга юборилди: {config.channel_id}" if lang == "uz" else f"Объявление отправлено в канал: {config.channel_id}")
        except Exception as exc:
            logging.warning("Каналга эълон юборилмади: %s", exc)
            await message.answer(
                "Эълон каналга юборилмади.\nБот каналга админ қилинганини ва Пост Мессагес рухсати борлигини текширинг."
                if lang == "uz" else
                "Объявление не отправлено в канал.\nПроверьте, что бот назначен администратором и имеет право публикации сообщений."
            )
    else:
        await message.answer("Канал созланмаган. Канал маълумотини Railway созламаларида кўрсатинг." if lang == "uz" else "Канал не настроен: CHANNEL_ID не указан в .env.")


@router.callback_query(F.data.startswith("driver:"))
async def admin_driver_action(callback: CallbackQuery, bot: Bot) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Сиз админ эмассиз.", show_alert=True)
        return

    _prefix, action, raw_driver_id = callback.data.split(":")
    driver_id = int(raw_driver_id)

    if action in ("block", "unblock"):
        async with database.SessionLocal() as session:
            driver = await session.get(Driver, driver_id)
            if not driver:
                await callback.answer("Ҳайдовчи топилмади.", show_alert=True)
                return
            user = await session.get(User, driver.user_id)
            driver.status = "blocked" if action == "block" else "active"
            if action == "block":
                trips_result = await session.execute(
                    select(DriverTrip).where(DriverTrip.driver_id == driver.id).where(DriverTrip.status == "active")
                )
                for trip in trips_result.scalars().all():
                    trip.status = "blocked"
            await session.commit()
            new_status = driver.status

        status_text = "🚫 Блокланди" if action == "block" else "✅ Блокдан чиқарилди"
        try:
            await callback.message.edit_text(callback.message.text + f"\n\nҲолат: {status_text}")
            await callback.message.edit_reply_markup(reply_markup=admin_driver_manage_keyboard(driver_id, new_status))
        except Exception:
            pass
        try:
            if action == "block":
                await bot.send_message(user.telegram_id, "Сизнинг ҳайдовчи профилингиз вақтинча блокланди. Саволлар учун админ билан боғланинг.")
            else:
                await bot.send_message(user.telegram_id, "Сизнинг ҳайдовчи профилингиз қайта фаоллаштирилди.")
        except Exception as exc:
            logging.warning("Ҳайдовчига хабар юборилмади: %s", exc)
        await callback.answer(status_text)
        return

    driver_id = int(raw_driver_id)
    async with database.SessionLocal() as session:
        driver = await session.get(Driver, driver_id)
        if not driver:
            await callback.answer("Ҳайдовчи топилмади.", show_alert=True)
            return
        # Agar allaqachon qaror qilingan bo'lsa — ikkinchi admin bosa olmaydi
        if driver.status in ("active", "blocked"):
            action_text = "✅ тасдиқланди" if driver.status == "active" else "❌ рад этилди"
            await callback.answer(f"Бу ҳайдовчи аллақачон {action_text}!", show_alert=True)
            return
        user = await session.get(User, driver.user_id)
        driver.status = "active" if action == "approve" else "blocked"
        await session.commit()

    action_text = "✅ тасдиқланди" if action == "approve" else "❌ рад этилди"
    new_text = callback.message.text + f"\n\nҲолат: {action_text} (админ: {callback.from_user.id})"

    if action == "approve":
        await bot.send_message(user.telegram_id, "Табриклаймиз! Сиз ҳайдовчи сифатида тасдиқландингиз.", reply_markup=driver_menu())
    else:
        await bot.send_message(user.telegram_id, "Ҳайдовчилик аризангиз рад этилди.")

    for admin_id in config.admin_ids:
        if admin_id == callback.from_user.id:
            try:
                await callback.message.edit_text(new_text)
            except Exception:
                pass
        else:
            try:
                await bot.send_message(admin_id, f"ℹ️ Ҳайдовчи #{driver_id} — {action_text} (бошқа админ томонидан)")
            except Exception as exc:
                logging.warning("Админ %s га хабар юборилмади: %s", admin_id, exc)

    await callback.answer("Бажарилди")


@router.callback_query(F.data.startswith("trip:select:"))
async def passenger_select_trip(callback: CallbackQuery, bot: Bot, state: FSMContext) -> None:
    trip_id = int(callback.data.split(":")[-1])
    lang = await get_user_language(callback.from_user.id)
    async with database.SessionLocal() as session:
        user_result = await session.execute(select(User).where(User.telegram_id == callback.from_user.id))
        passenger = user_result.scalar_one_or_none()
        if not passenger or not passenger.phone:
            await callback.answer("Аввал Йўловчиман бўлимида телефон ва буюртма киритинг.", show_alert=True)
            return

        trip_result = await session.execute(
            select(DriverTrip, Driver, User)
            .join(Driver, DriverTrip.driver_id == Driver.id)
            .join(User, Driver.user_id == User.id)
            .where(DriverTrip.id == trip_id)
            .where(DriverTrip.status == "active")
            .where(Driver.status == "active")
        )
        row = trip_result.first()
        if not row:
            await callback.answer("Бу йўналиш топилмади ёки жой қолмаган.", show_alert=True)
            return
        trip, driver, driver_user = row

        order_query = (
            select(Order)
            .where(Order.passenger_id == passenger.id)
            .where(Order.status == "searching_driver")
            .where(Order.from_city == trip.from_city)
            .where(Order.to_city == trip.to_city)
            .where(Order.date == trip.date)
            .where(Order.passengers_count <= trip.available_seats)
            .order_by(Order.id.desc())
            .limit(1)
        )
        if not is_yes(trip.roof_luggage):
            order_query = order_query.where(or_(Order.roof_luggage.in_(["Йўқ", "Yo'q", "Нет"]), Order.roof_luggage.is_(None)))
        order_result = await session.execute(order_query)
        order = order_result.scalar_one_or_none()
        if not order:
            await state.update_data(
                prefill_trip_id=trip.id,
                from_city=trip.from_city,
                to_city=trip.to_city,
                date=trip.date,
                time=trip.time,
                lang=lang,
            )
            await callback.answer()
            if not passenger.phone:
                await state.set_state(PassengerOrder.phone)
                await callback.message.answer(
                    (
                        "Бу ҳайдовчини танлаш учун қисқа буюртма яратамиз.\nТелефон рақамингизни юборинг:"
                        if lang == "uz"
                        else "Для выбора этого водителя создадим короткий заказ.\nОтправьте номер телефона:"
                    ),
                    reply_markup=phone_keyboard(lang),
                )
            else:
                await state.set_state(PassengerOrder.location)
                await callback.message.answer(
                    (
                        "Бу ҳайдовчини танлаш учун қисқа буюртма яратамиз.\nАниқ олиб кетиш локациянгизни юборинг:"
                        if lang == "uz"
                        else "Для выбора этого водителя создадим короткий заказ.\nОтправьте точную точку посадки:"
                    ),
                    reply_markup=location_keyboard(lang),
                )
            return
        if order.price_per_person and trip.price_per_person > order.price_per_person:
            await callback.answer("Бу ҳайдовчи нархи сиз танлаган максимал нархдан юқори.", show_alert=True)
            return

        location_result = await session.execute(select(OrderLocation).where(OrderLocation.order_id == order.id))
        location = location_result.scalar_one_or_none()
        order.date = trip.date
        order.time = trip.time
        if trip.time in {"🕐 Мижоз вақти", "🕐 Время клиента", "🕐 Klient vaqti"}:
            order.driver_id = driver.id
            await session.commit()
            request_text = "🚕 <b>Танланган йўналиш учун янги сўров</b>\n\n" + format_order_for_driver(order, location)
            sent_message = await bot.send_message(
                driver_user.telegram_id,
                request_text,
                reply_markup=order_keyboard(order.id, driver_user.language or "uz"),
                parse_mode="HTML",
            )
            session.add(OrderMessage(
                order_id=order.id,
                driver_user_id=driver_user.id,
                chat_id=driver_user.telegram_id,
                message_id=sent_message.message_id,
            ))
            await session.commit()
            if location:
                location_message = await bot.send_location(
                    driver_user.telegram_id, location.latitude, location.longitude
                )
                await remember_order_artifact(
                    order.id, driver_user.id, "location_message_id", location_message.message_id
                )
            await callback.message.answer(
                (
                    "Сўровингиз ҳайдовчига юборилди. Аниқ вақтни ҳайдовчи билан келишиб олинг."
                    if lang == "uz"
                    else "Ваш запрос отправлен водителю. Согласуйте точное время с водителем."
                )
            )
            await callback.answer("Сўров ҳайдовчига юборилди" if lang == "uz" else "Запрос отправлен водителю")
            return
        order.driver_id = driver.id
        order.status = "accepted"
        trip.available_seats -= order.passengers_count
        if trip.available_seats <= 0:
            trip.status = "full"
        await session.commit()
        selected_trip_id = trip.id

    driver_phone = driver_user.phone or ""
    if driver_phone and not driver_phone.startswith("+"):
        driver_phone = "+" + driver_phone
    passenger_phone = passenger.phone or ""
    if passenger_phone and not passenger_phone.startswith("+"):
        passenger_phone = "+" + passenger_phone
    price_str = f"{trip.price_per_person:,}".replace(",", " ")
    passenger_text = (
        "✅ <b>Ҳайдовчи танланди!</b>\n\n"
        f"👤 Исм: <b>{driver_user.full_name}</b>\n"
        f"📞 Телефон: <b>{driver_phone}</b>\n"
        f"🚘 Машина: <b>{driver.car_model} {driver.car_color}</b>\n"
        f"🔢 Рақам: <b>{driver.car_number}</b>\n"
        f"💰 Нарх: <b>{price_str} сўм</b>\n"
        f"🧳 Том багаж: <b>{choice_label(trip.roof_luggage)}</b>"
    )
    driver_text = (
        "✅ <b>Йўловчи сизни танлади!</b>\n\n"
        f"👤 Йўловчи: <b>{passenger.full_name}</b>\n"
        f"🛣 Йўналиш: <b>{order.from_city} → {order.to_city}</b>\n"
        f"📅 Сана/вақт: <b>{order.date} {order_time_label(order.time)}</b>\n"
        f"👥 Йўловчи сони: <b>{order.passengers_count}</b>\n"
        f"🧳 Том багаж керак: <b>{choice_label(order.roof_luggage)}</b>"
    )
    if (passenger.language or "uz") == "ru":
        passenger_text = (
            "✅ <b>Водитель выбран!</b>\n\n"
            f"👤 Имя: <b>{driver_user.full_name}</b>\n"
            f"📞 Телефон: <b>{driver_phone}</b>\n"
            f"🚘 Машина: <b>{driver.car_model} {driver.car_color}</b>\n"
            f"🔢 Номер: <b>{driver.car_number}</b>\n"
            f"💰 Цена: <b>{price_str} сум</b>\n"
            f"🧳 Багажник на крыше: <b>{choice_label(trip.roof_luggage, 'ru')}</b>"
        )
    if (driver_user.language or "uz") == "ru":
        driver_text = (
            "✅ <b>Пассажир выбрал вас!</b>\n\n"
            f"👤 Пассажир: <b>{passenger.full_name}</b>\n"
            f"🛣 Маршрут: <b>{order.from_city} → {order.to_city}</b>\n"
            f"📅 Дата/время: <b>{order.date} {order_time_label(order.time, 'ru')}</b>\n"
            f"👥 Пассажиров: <b>{order.passengers_count}</b>\n"
            f"🧳 Нужен багажник: <b>{choice_label(order.roof_luggage, 'ru')}</b>"
        )
    passenger_accepted_message = await bot.send_message(passenger.telegram_id, passenger_text, parse_mode="HTML")
    passenger_contact_message_id = None
    try:
        passenger_contact_message = await bot.send_contact(
            passenger.telegram_id,
            phone_number=driver_phone,
            first_name=driver_user.full_name or "Ҳайдовчи",
        )
        passenger_contact_message_id = passenger_contact_message.message_id
    except Exception:
        pass
    await bot.send_message(
        driver_user.telegram_id,
        driver_text,
        reply_markup=accepted_order_keyboard(order.id, passenger.telegram_id, driver_user.language or "uz"),
        parse_mode="HTML",
    )
    try:
        contact_message = await bot.send_contact(
            driver_user.telegram_id,
            phone_number=passenger_phone,
            first_name=passenger.full_name or "Йўловчи",
        )
        await remember_order_artifact(
            order.id, driver_user.id, "contact_message_id", contact_message.message_id
        )
    except Exception:
        pass
    async with database.SessionLocal() as session:
        session.add(
            OrderMessage(
                order_id=order.id,
                driver_user_id=driver_user.id,
                chat_id=passenger.telegram_id,
                message_id=passenger_accepted_message.message_id,
                contact_message_id=passenger_contact_message_id,
                status="accepted_passenger",
            )
        )
        await session.commit()
    await refresh_channel_trip(bot, selected_trip_id)
    await callback.message.edit_text(callback.message.text + ("\n\nСтатус: танланди" if lang == "uz" else "\n\nСтатус: выбран"))
    await callback.answer("Ҳайдовчи танланди" if lang == "uz" else "Водитель выбран")


@router.callback_query(F.data.startswith("order:"))
async def order_action(callback: CallbackQuery, bot: Bot) -> None:
    _prefix, action, raw_order_id = callback.data.split(":")
    if action == "skip":
        order_id = int(raw_order_id)
        async with database.SessionLocal() as session:
            driver_row = await session.execute(
                select(Driver, User).join(User, Driver.user_id == User.id).where(User.telegram_id == callback.from_user.id)
            )
            row = driver_row.first()
            driver = row[0] if row else None
            driver_user = row[1] if row else None
            order = await session.get(Order, order_id)
            if driver and driver_user and order:
                order_messages_result = await session.execute(
                    select(OrderMessage)
                    .where(OrderMessage.order_id == order.id)
                    .where(OrderMessage.driver_user_id == driver_user.id)
                    .where(OrderMessage.status == "sent")
                )
                for item in order_messages_result.scalars().all():
                    item.status = "rejected"
                await session.commit()
                if order.driver_id != driver.id:
                    try:
                        await callback.message.edit_reply_markup(reply_markup=None)
                    except Exception:
                        pass
            if driver and order and order.status == "searching_driver" and order.driver_id == driver.id:
                passenger = await session.get(User, order.passenger_id)
                order.status = "rejected"
                await session.commit()
                await callback.message.edit_text("❌ Мижоз вақти бўйича сўров рад этилди.")
                await bot.send_message(
                    passenger.telegram_id,
                    "Ҳайдовчи танлаган вақтингизни тасдиқламади. Бошқа ҳайдовчини танлашингиз мумкин.",
                )
        await callback.answer("Ўтказиб юборилди")
        return

    order_id = int(raw_order_id)
    if action == "finish":
        async with database.SessionLocal() as session:
            driver_result = await session.execute(
                select(Driver)
                .join(User, Driver.user_id == User.id)
                .where(User.telegram_id == callback.from_user.id)
            )
            driver = driver_result.scalar_one_or_none()
            order = await session.get(Order, order_id)
            if not driver or not order or order.driver_id != driver.id or order.status != "accepted":
                await callback.answer("Бу сафарни якунлай олмайсиз.", show_alert=True)
                return
            passenger = await session.get(User, order.passenger_id)
            if order.completion_requested_at:
                await callback.answer("Тасдиқлаш сўрови аллақачон юборилган.", show_alert=True)
                return
            order.completion_requested_at = datetime.utcnow()
            await session.commit()
            passenger_lang = passenger.language or "uz"

        await bot.send_message(
            passenger.telegram_id,
            (
                "🏁 Ҳайдовчи сафар якунланганини билдирди.\n\nСафар ҳақиқатан якунландими? "
                "1 соат ичида жавоб бермасангиз, сафар автоматик якунланади."
                if passenger_lang == "uz" else
                "🏁 Водитель сообщил о завершении поездки.\n\nПоездка действительно завершена? "
                "Если вы не ответите в течение часа, поездка завершится автоматически."
            ),
            reply_markup=completion_confirmation_keyboard(order_id, passenger_lang),
        )
        await callback.message.edit_reply_markup(reply_markup=None)
        await callback.message.answer(
            "Йўловчига тасдиқлаш юборилди."
            if (await get_user_language(callback.from_user.id)) == "uz"
            else "Пассажиру отправлен запрос на подтверждение."
        )
        await callback.answer("Юборилди")
        return

    if action == "cancel":
        async with database.SessionLocal() as session:
            driver_row = await session.execute(
                select(Driver, User)
                .join(User, Driver.user_id == User.id)
                .where(User.telegram_id == callback.from_user.id)
            )
            row = driver_row.first()
            if not row:
                await callback.answer("Сиз ҳайдовчи эмассиз.", show_alert=True)
                return
            driver, driver_user = row
            order = await session.get(Order, order_id)
            if not order or order.status != "accepted" or order.driver_id != driver.id:
                await callback.answer("Бу буюртмани бекор қила олмайсиз.", show_alert=True)
                return

            trip_result = await session.execute(
                select(DriverTrip)
                .where(DriverTrip.driver_id == driver.id)
                .where(DriverTrip.from_city == order.from_city)
                .where(DriverTrip.to_city == order.to_city)
                .where(DriverTrip.date == order.date)
                .where(time_match_condition(order.time))
                .order_by(DriverTrip.id.desc())
                .limit(1)
            )
            trip = trip_result.scalars().first()
            if trip:
                trip.available_seats += order.passengers_count
                if trip.status == "full":
                    trip.status = "active"

            passenger = await session.get(User, order.passenger_id)
            old_messages_result = await session.execute(
                select(OrderMessage)
                .where(OrderMessage.order_id == order.id)
                .where(OrderMessage.driver_user_id == driver_user.id)
            )
            old_messages = old_messages_result.scalars().all()
            messages_to_delete = []
            for item in old_messages:
                for message_id in (
                    item.message_id,
                    item.contact_message_id,
                    item.location_message_id,
                ):
                    if message_id:
                        messages_to_delete.append((item.chat_id, message_id))
            for item in old_messages:
                item.status = "cancelled"
            order.driver_id = None
            order.status = "searching_driver"
            await session.commit()
            cancelled_trip_id = trip.id if trip else None
            excluded_driver_id = driver.id

        for chat_id, message_id in set(messages_to_delete):
            try:
                await bot.delete_message(chat_id=chat_id, message_id=message_id)
            except Exception as exc:
                logging.warning("Бекор қилинган буюртма хабари ўчирилмади: %s", exc)
        await callback.message.edit_text(
            "❌ <b>Буюртма бекор бўлди</b>\n\n"
            "Буюртма бошқа ҳайдовчиларга қайта юборилди.",
            parse_mode="HTML",
        )
        await bot.send_message(
            passenger.telegram_id,
            "Ҳайдовчи буюртмани бекор қилди. Буюртмангиз яна бошқа ҳайдовчиларга юборилмоқда.",
        )
        if cancelled_trip_id:
            await refresh_channel_trip(bot, cancelled_trip_id)
        await publish_order_to_channel(bot, order_id)
        await broadcast_order_to_drivers(bot, order_id, exclude_driver_id=excluded_driver_id)
        await callback.answer("Буюртма бекор қилинди")
        return

    async with database.SessionLocal() as session:
        driver_row = await session.execute(
            select(Driver, User)
            .join(User, Driver.user_id == User.id)
            .where(User.telegram_id == callback.from_user.id)
        )
        row = driver_row.first()
        if not row or row[0].status != "active":
            await callback.answer("Сиз тасдиқланган ҳайдовчи эмассиз.", show_alert=True)
            return

        driver, driver_user = row
        order = await session.get(Order, order_id)
        if not order or order.status != "searching_driver":
            await callback.answer("Бу буюртма аллақачон олинган ёки бекор қилинган.", show_alert=True)
            return
        if order.driver_id is not None and order.driver_id != driver.id:
            await callback.answer("Бу сўров бошқа ҳайдовчига юборилган.", show_alert=True)
            return

        trip_query = (
            select(DriverTrip)
            .where(DriverTrip.driver_id == driver.id)
            .where(DriverTrip.status == "active")
            .where(DriverTrip.from_city == order.from_city)
            .where(DriverTrip.to_city == order.to_city)
            .where(DriverTrip.date == order.date)
            .where(time_match_condition(order.time))
            .where(DriverTrip.available_seats >= order.passengers_count)
            .order_by(DriverTrip.id.desc())
            .limit(1)
        )
        if is_yes(order.roof_luggage):
            trip_query = trip_query.where(DriverTrip.roof_luggage.in_(["Ҳа", "Ha", "Да"]))
        trip_result = await session.execute(trip_query)
        trip = trip_result.scalars().first()

        passenger = await session.get(User, order.passenger_id)
        location_result = await session.execute(select(OrderLocation).where(OrderLocation.order_id == order.id))
        location = location_result.scalar_one_or_none()
        claim_result = await session.execute(
            update(Order)
            .where(Order.id == order.id)
            .where(Order.status == "searching_driver")
            .where(or_(Order.driver_id.is_(None), Order.driver_id == driver.id))
            .values(driver_id=driver.id, status="accepted")
            .execution_options(synchronize_session=False)
        )
        if claim_result.rowcount != 1:
            await session.rollback()
            await callback.answer(
                "Бу буюртмани бошқа ҳайдовчи олиб бўлди."
                if (driver_user.language or "uz") == "uz"
                else "Этот заказ уже принял другой водитель.",
                show_alert=True,
            )
            return
        if trip:
            if trip.time in {"🕐 Мижоз вақти", "🕐 Время клиента", "🕐 Klient vaqti"} and order.time != NEGOTIABLE_TIME:
                trip.time = order.time
            elif order.time == NEGOTIABLE_TIME and trip.time not in {"🕐 Мижоз вақти", "🕐 Время клиента", "🕐 Klient vaqti"}:
                order.time = trip.time
            trip.available_seats -= order.passengers_count
            if trip.available_seats == 0:
                trip.status = "full"
        await session.commit()
        selected_trip_id = trip.id if trip else None
        order_channel_message_id = order.channel_message_id

    is_parcel = order.order_type == "parcel"
    price_text = (
        f"{order.parcel_price_rub} рубль ({format_weight(order.parcel_weight_kg)} кг)"
        if is_parcel
        else (f"{trip.price_per_person:,}".replace(",", " ") + " сўм" if trip else "Келишилган ҳолда")
    )
    car_color_text = choice_label(trip.roof_luggage) if trip else "-"
    d_phone = driver_user.phone or ""
    if d_phone and not d_phone.startswith("+"): d_phone = "+" + d_phone
    p_phone = passenger.phone or ""
    if p_phone and not p_phone.startswith("+"): p_phone = "+" + p_phone
    passenger_text = (
        "✅ <b>Ҳайдовчи топилди!</b>\n\n"
        f"👤 Исм: <b>{driver_user.full_name}</b>\n"
        f"📞 Телефон: <b>{d_phone}</b>\n"
        f"🚘 Машина: <b>{driver.car_model} {driver.car_color}</b>\n"
        f"🔢 Рақам: <b>{driver.car_number}</b>\n"
        f"💰 Нарх: <b>{price_text}</b>\n"
        f"🧳 Том багаж: <b>{car_color_text}</b>"
    )
    driver_order_details = (
        f"📦 Почта оғирлиги: <b>{format_weight(order.parcel_weight_kg)} кг</b>\n"
        f"💰 Почта нархи: <b>{order.parcel_price_rub} рубль</b>"
        if is_parcel
        else f"👥 Йўловчи сони: <b>{order.passengers_count}</b>"
    )
    driver_text = (
        "✅ <b>Буюртмани қабул қилдингиз!</b>\n\n"
        f"👤 Мижоз: <b>{passenger.full_name}</b>\n"
        f"🛣 Йўналиш: <b>{order.from_city} → {order.to_city}</b>\n"
        f"📅 Сана/вақт: <b>{order.date} {order_time_label(order.time)}</b>\n"
        f"{driver_order_details}\n"
        f"🧳 Том багаж керак: <b>{choice_label(order.roof_luggage)}</b>"
    )
    if (passenger.language or "uz") == "ru":
        passenger_text = (
            "✅ <b>Водитель найден!</b>\n\n"
            f"👤 Имя: <b>{driver_user.full_name}</b>\n"
            f"📞 Телефон: <b>{d_phone}</b>\n"
            f"🚘 Машина: <b>{driver.car_model} {driver.car_color}</b>\n"
            f"🔢 Номер: <b>{driver.car_number}</b>\n"
            f"💰 Цена: <b>{price_text}</b>\n"
            f"🧳 Багажник на крыше: <b>{choice_label(trip.roof_luggage, 'ru') if trip else '-'}</b>"
        )
    if (driver_user.language or "uz") == "ru":
        driver_order_details_ru = (
            f"📦 Вес посылки: <b>{format_weight(order.parcel_weight_kg)} кг</b>\n"
            f"💰 Цена посылки: <b>{order.parcel_price_rub} рублей</b>"
            if is_parcel
            else f"👥 Пассажиров: <b>{order.passengers_count}</b>"
        )
        driver_text = (
            "✅ <b>Вы приняли заказ!</b>\n\n"
            f"👤 Клиент: <b>{passenger.full_name}</b>\n"
            f"🛣 Маршрут: <b>{order.from_city} → {order.to_city}</b>\n"
            f"📅 Дата/время: <b>{order.date} {order_time_label(order.time, 'ru')}</b>\n"
            f"{driver_order_details_ru}\n"
            f"🧳 Нужен багажник: <b>{choice_label(order.roof_luggage, 'ru')}</b>"
        )
    passenger_accepted_message = await bot.send_message(passenger.telegram_id, passenger_text, parse_mode="HTML")
    passenger_contact_message_id = None
    try:
        passenger_contact_message = await bot.send_contact(
            passenger.telegram_id,
            phone_number=d_phone,
            first_name=driver_user.full_name or "Ҳайдовчи",
        )
        passenger_contact_message_id = passenger_contact_message.message_id
    except Exception:
        pass
    await bot.send_message(
        driver_user.telegram_id,
        driver_text,
        reply_markup=accepted_order_keyboard(order.id, passenger.telegram_id, driver_user.language or "uz"),
        parse_mode="HTML",
    )
    try:
        contact_message = await bot.send_contact(
            driver_user.telegram_id,
            phone_number=p_phone,
            first_name=passenger.full_name or "Йўловчи",
        )
        await remember_order_artifact(
            order.id, driver_user.id, "contact_message_id", contact_message.message_id
        )
    except Exception:
        pass
    async with database.SessionLocal() as session:
        session.add(
            OrderMessage(
                order_id=order.id,
                driver_user_id=driver_user.id,
                chat_id=passenger.telegram_id,
                message_id=passenger_accepted_message.message_id,
                contact_message_id=passenger_contact_message_id,
                status="accepted_passenger",
            )
        )
        await session.commit()
    if selected_trip_id:
        await refresh_channel_trip(bot, selected_trip_id)
    await close_order_messages(bot, order.id, driver_user.id)
    if order_channel_message_id and config.channel_id:
        try:
            await bot.edit_message_text(
                "✅ Бу буюртма аллақачон қабул қилинди.",
                chat_id=config.channel_id,
                message_id=order_channel_message_id,
            )
        except Exception as exc:
            logging.warning("Канал буюртма хабари янгиланмади: %s", exc)
    await callback.answer("Буюртма қабул қилинди")


@router.callback_query(F.data.startswith("complete:confirm:"))
async def passenger_confirm_completion(callback: CallbackQuery, bot: Bot) -> None:
    order_id = int(callback.data.split(":")[-1])
    lang = await get_user_language(callback.from_user.id)
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(Order, User)
            .join(User, Order.passenger_id == User.id)
            .where(Order.id == order_id)
            .where(User.telegram_id == callback.from_user.id)
        )
        row = result.first()
        if not row or row[0].status != "accepted":
            await callback.answer("Бу сафар аллақачон ёпилган." if lang == "uz" else "Поездка уже закрыта.", show_alert=True)
            return
        order, _passenger = row
        order.status = "completed"
        order.completed_at = datetime.utcnow()
        await session.commit()
    await callback.message.edit_text(
        "✅ Сафар якунланди. Ҳайдовчини баҳоланг:"
        if lang == "uz" else "✅ Поездка завершена. Оцените водителя:",
        reply_markup=rating_keyboard(order_id),
    )
    await callback.answer("Раҳмат" if lang == "uz" else "Спасибо")


@router.callback_query(F.data.startswith("rating:"))
async def rate_driver(callback: CallbackQuery) -> None:
    _prefix, raw_stars, raw_order_id = callback.data.split(":")
    stars = int(raw_stars)
    order_id = int(raw_order_id)
    lang = await get_user_language(callback.from_user.id)
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(Order, User)
            .join(User, Order.passenger_id == User.id)
            .where(Order.id == order_id)
            .where(User.telegram_id == callback.from_user.id)
        )
        row = result.first()
        if not row or row[0].status != "completed" or not row[0].driver_id:
            await callback.answer("Баҳолаб бўлмайди." if lang == "uz" else "Оценка недоступна.", show_alert=True)
            return
        order, passenger = row
        existing = await session.scalar(select(Rating).where(Rating.order_id == order.id))
        if existing:
            await callback.answer("Сиз аллақачон баҳолагансиз." if lang == "uz" else "Вы уже поставили оценку.", show_alert=True)
            return
        session.add(Rating(order_id=order.id, passenger_id=passenger.id, driver_id=order.driver_id, stars=stars))
        await session.commit()
    await callback.message.edit_text(
        f"✅ Баҳо қабул қилинди: {stars} ⭐" if lang == "uz" else f"✅ Оценка принята: {stars} ⭐"
    )
    await callback.answer("Раҳмат" if lang == "uz" else "Спасибо")


@router.callback_query(F.data.startswith("complete:complaint:"))
async def start_complaint(callback: CallbackQuery) -> None:
    order_id = int(callback.data.split(":")[-1])
    lang = await get_user_language(callback.from_user.id)
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(Order)
            .join(User, Order.passenger_id == User.id)
            .where(Order.id == order_id)
            .where(User.telegram_id == callback.from_user.id)
        )
        if not result.scalar_one_or_none():
            await callback.answer("Рухсат йўқ." if lang == "uz" else "Нет доступа.", show_alert=True)
            return
    await callback.message.answer(
        "Шикоят сабабини танланг:" if lang == "uz" else "Выберите причину жалобы:",
        reply_markup=complaint_reason_keyboard(order_id, lang),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("complaint_reason:"))
async def choose_complaint_reason(callback: CallbackQuery, state: FSMContext) -> None:
    _prefix, reason, raw_order_id = callback.data.split(":")
    lang = await get_user_language(callback.from_user.id)
    await state.update_data(complaint_order_id=int(raw_order_id), complaint_reason=reason, lang=lang)
    await state.set_state(ComplaintFlow.comment)
    await callback.message.edit_text(
        "Шикоят тафсилотларини ёзинг:" if lang == "uz" else "Опишите подробности жалобы:"
    )
    await callback.answer()


@router.message(ComplaintFlow.comment)
async def submit_complaint(message: Message, state: FSMContext, bot: Bot) -> None:
    data = await state.get_data()
    order_id = data["complaint_order_id"]
    reason = data["complaint_reason"]
    lang = data.get("lang", "uz")
    comment = message.text or "-"
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(Order, User, Driver)
            .join(User, Order.passenger_id == User.id)
            .join(Driver, Order.driver_id == Driver.id)
            .where(Order.id == order_id)
            .where(User.telegram_id == message.from_user.id)
        )
        row = result.first()
        if not row:
            await state.clear()
            await message.answer("Буюртма топилмади." if lang == "uz" else "Заказ не найден.")
            return
        order, passenger, driver = row
        driver_user = await session.get(User, driver.user_id)
        complaint = Complaint(
            order_id=order.id,
            passenger_id=passenger.id,
            driver_id=driver.id,
            reason=reason,
            comment=comment,
        )
        order.status = "disputed"
        session.add(complaint)
        await session.commit()
        await session.refresh(complaint)

    admin_text = (
        f"⚠️ <b>Янги шикоят #{complaint.id}</b>\n\n"
        f"🧾 Буюртма: #{order.id}\n"
        f"🛣 Йўналиш: {order.from_city} → {order.to_city}\n"
        f"📅 Сана/вақт: {order.date} {order_time_label(order.time)}\n\n"
        f"👤 Йўловчи: {passenger.full_name or '-'}\n"
        f"📞 Йўловчи телефони: {passenger.phone or '-'}\n\n"
        f"🚘 Ҳайдовчи: {driver_user.full_name or '-'}\n"
        f"📞 Ҳайдовчи телефони: {driver_user.phone or '-'}\n"
        f"🚗 Машина: {driver.car_model} {driver.car_color}\n"
        f"🔢 Давлат рақами: {driver.car_number}\n\n"
        f"⚠️ Сабаб: {reason}\n"
        f"💬 Изоҳ: {comment}"
    )
    for admin_id in config.admin_ids:
        try:
            await bot.send_message(
                admin_id,
                admin_text,
                reply_markup=admin_driver_manage_keyboard(driver.id, driver.status),
                parse_mode="HTML",
            )
        except Exception as exc:
            logging.error("Шикоят админга юборилмади: %s", exc)
    await state.clear()
    await message.answer(
        "✅ Шикоятингиз админга юборилди." if lang == "uz" else "✅ Жалоба отправлена администратору."
    )


@router.message(F.text == "Менинг йўналишларим")
@router.message(F.text == "Mening yo'nalishlarim")
@router.message(F.text == "Мои маршруты")
async def my_trips(message: Message) -> None:
    lang = await get_user_language(message.from_user.id)
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(DriverTrip, Driver, User)
            .join(Driver, DriverTrip.driver_id == Driver.id)
            .join(User, Driver.user_id == User.id)
            .where(User.telegram_id == message.from_user.id)
            .order_by(DriverTrip.id.desc())
            .limit(10)
        )
        trips = result.all()
    if not trips:
        await message.answer("Ҳали йўналиш қўшмагансиз." if lang == "uz" else "Вы ещё не добавили ни одного маршрута.")
        return
    text = "Охирги йўналишларингиз:\n\n" if lang == "uz" else "Ваши последние маршруты:\n\n"
    for trip, _driver, _user in trips:
        text += (
            f"#{trip.id}: {trip.from_city} → {trip.to_city}, {trip.date} {trip.time}, "
            + (f"жой: {trip.available_seats}, нарх: {trip.price_per_person} сўм, том багаж: {choice_label(trip.roof_luggage)}, ҳолат: {status_label(trip.status)}\n"
               if lang == "uz" else
               f"мест: {trip.available_seats}, цена: {trip.price_per_person} сум, багажник: {choice_label(trip.roof_luggage, 'ru')}, статус: {status_label(trip.status, 'ru')}\n")
        )
    await message.answer(text)


@router.message(F.text == "Мос буюртмалар")
@router.message(F.text == "Mos buyurtmalar")
@router.message(F.text == "Подходящие заказы")
async def matching_orders_for_driver(message: Message) -> None:
    lang = await get_user_language(message.from_user.id)
    tz = timezone(timedelta(hours=5))
    now = datetime.now(tz)
    now_date = now.date().isoformat()
    now_time = now.strftime("%H:%M")
    flexible_times = ["⚡ Шошилинч", "⚡ Срочно", "🕐 Мижоз вақти", "🕐 Время клиента", "⚡ Srochniy", "🕐 Klient vaqti", NEGOTIABLE_TIME]
    async with database.SessionLocal() as session:
        driver_result = await session.execute(
            select(Driver, User)
            .join(User, Driver.user_id == User.id)
            .where(User.telegram_id == message.from_user.id)
        )
        row = driver_result.first()
        if not row:
            await message.answer("Сиз ҳайдовчи сифатида рўйхатдан ўтмагансиз." if lang == "uz" else "Вы не зарегистрированы как водитель.")
            return
        driver, _user = row
        if driver.status != "active":
            await message.answer("Аввал админ сизни ҳайдовчи сифатида тасдиқлаши керак." if lang == "uz" else "Сначала администратор должен подтвердить вас как водителя.")
            return

        trips_result = await session.execute(
            select(DriverTrip)
            .where(DriverTrip.driver_id == driver.id)
            .where(DriverTrip.status == "active")
            .where(
                (DriverTrip.date > now_date)
                | (
                    (DriverTrip.date == now_date)
                    & ((DriverTrip.time > now_time) | DriverTrip.time.in_(flexible_times))
                )
            )
        )
        trips = trips_result.scalars().all()
        if not trips:
            await message.answer("Аввал йўналиш қўшинг." if lang == "uz" else "Сначала добавьте маршрут.")
            return

        conditions = []
        for trip in trips:
            conditions.append(
                (Order.from_city == trip.from_city)
                & (Order.to_city == trip.to_city)
                & (Order.passengers_count <= trip.available_seats)
            )

        from sqlalchemy import or_

        expired_orders_result = await session.execute(
            select(Order)
            .where(Order.status == "searching_driver")
            .where(
                (Order.date < now_date)
                | (
                    (Order.date == now_date)
                    & (Order.time <= now_time)
                    & Order.time.not_in(flexible_times)
                )
            )
        )
        for expired_order in expired_orders_result.scalars().all():
            expired_order.status = "expired"
        await session.commit()

        orders_result = await session.execute(
            select(Order)
            .where(Order.status == "searching_driver")
            .where(
                (Order.date > now_date)
                | (
                    (Order.date == now_date)
                    & ((Order.time > now_time) | Order.time.in_(flexible_times))
                )
            )
            .where(or_(*conditions))
            .order_by(Order.id.desc())
            .limit(20)
        )
        orders = orders_result.scalars().all()
        order_ids = [order.id for order in orders]
        if order_ids:
            locations_result = await session.execute(select(OrderLocation).where(OrderLocation.order_id.in_(order_ids)))
            locations = {location.order_id: location for location in locations_result.scalars().all()}
        else:
            locations = {}

    if not orders:
        await message.answer("Ҳозирча йўналишларингизга мос очиқ буюртма йўқ." if lang == "uz" else "Пока нет открытых заказов, подходящих вашим маршрутам.")
        return

    await message.answer(f"{len(orders)} та мос буюртма топилди:" if lang == "uz" else f"Найдено подходящих заказов: {len(orders)}")
    for order in orders:
        await message.answer(format_order_for_driver(order, locations.get(order.id)), reply_markup=order_keyboard(order.id, lang), parse_mode="HTML")


@router.message(F.text == "Буюртмаларим")
@router.message(F.text == "📦 Буюртмаларим")
@router.message(F.text == "Buyurtmalarim")
@router.message(F.text == "📦 Buyurtmalarim")
@router.message(F.text == "Мои заказы")
@router.message(F.text == "📦 Мои заказы")
async def my_orders(message: Message) -> None:
    lang = await get_user_language(message.from_user.id)
    async with database.SessionLocal() as session:
        user_result = await session.execute(select(User).where(User.telegram_id == message.from_user.id))
        user = user_result.scalar_one_or_none()
        if not user:
            await message.answer("Сиз ҳали рўйхатдан ўтмагансиз." if lang == "uz" else "Вы ещё не зарегистрированы.")
            return

        result = await session.execute(
            select(Order)
            .where(Order.passenger_id == user.id)
            .order_by(Order.id.desc())
            .limit(10)
        )
        orders = result.scalars().all()

    if not orders:
        await message.answer("Ҳали буюртмангиз йўқ." if lang == "uz" else "У вас пока нет заказов.")
        return
    await message.answer("Охирги буюртмаларингиз:" if lang == "uz" else "Ваши последние заказы:")
    for order in orders:
        text = (
            f"#{order.id}: {order.from_city} -> {order.to_city}, "
            f"{order.date} {order_time_label(order.time, lang)}, {'ҳолат' if lang == 'uz' else 'статус'}: {status_label(order.status, lang)}\n"
        )
        keyboard = (
            passenger_order_keyboard(order.id, lang)
            if order.status in {"searching_driver", "accepted"}
            else None
        )
        await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data.startswith("passenger_order:cancel:"))
async def passenger_cancel_order(callback: CallbackQuery, bot: Bot) -> None:
    order_id = int(callback.data.split(":")[-1])
    lang = await get_user_language(callback.from_user.id)
    success, reason = await cancel_order_by_passenger_or_admin(
        bot, order_id, callback.from_user.id
    )
    if not success:
        await callback.answer(
            reason if lang == "uz" else "Этот заказ нельзя отменить.",
            show_alert=True,
        )
        return
    await callback.message.edit_text(
        "❌ Буюртма бекор қилинди." if lang == "uz" else "❌ Заказ отменён."
    )
    await callback.answer("Бекор қилинди" if lang == "uz" else "Отменено")


@router.message(F.text.in_({"🌤 Об-ҳаво", "🌤 Погода"}))
async def weather_start(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    await state.set_state(WeatherSetup.location)
    await message.answer(
        "🌤 Локациянгизни юборинг. Бот ҳозирги об-ҳавони кўрсатади ва кейин ҳар 8 соатда янгилаб туради."
        if lang == "uz" else
        "🌤 Отправьте локацию. Бот покажет погоду сейчас и будет обновлять её каждые 8 часов.",
        reply_markup=weather_keyboard(lang),
    )


@router.message(WeatherSetup.location)
async def weather_location(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    if message.text == back_button(lang):
        await state.clear()
        await message.answer(
            "Асосий меню:" if lang == "uz" else "Главное меню:",
            reply_markup=main_menu(is_admin(message.from_user.id), lang),
        )
        return
    if message.text == tr_button("weather_disable", lang):
        async with database.SessionLocal() as session:
            result = await session.execute(
                select(WeatherSubscription).where(WeatherSubscription.telegram_id == message.from_user.id)
            )
            subscription = result.scalar_one_or_none()
            if subscription:
                subscription.enabled = False
                await session.commit()
        await state.clear()
        await message.answer(
            "🔕 Об-ҳаво хабарлари ўчирилди." if lang == "uz" else "🔕 Уведомления о погоде отключены.",
            reply_markup=main_menu(is_admin(message.from_user.id), lang),
        )
        return
    if not message.location:
        await message.answer(
            "Илтимос, пастдаги 📍 тугма орқали локацияни юборинг."
            if lang == "uz" else "Отправьте локацию кнопкой 📍 ниже.",
            reply_markup=weather_keyboard(lang),
        )
        return

    latitude = message.location.latitude
    longitude = message.location.longitude
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(WeatherSubscription).where(WeatherSubscription.telegram_id == message.from_user.id)
        )
        subscription = result.scalar_one_or_none()
        if subscription:
            subscription.latitude = latitude
            subscription.longitude = longitude
            subscription.enabled = True
            subscription.last_sent_at = None
        else:
            subscription = WeatherSubscription(
                telegram_id=message.from_user.id,
                latitude=latitude,
                longitude=longitude,
                enabled=True,
            )
            session.add(subscription)
        await session.commit()

    try:
        weather = await fetch_weather(latitude, longitude)
        await message.answer(format_weather(weather, lang), parse_mode="HTML")
        async with database.SessionLocal() as session:
            result = await session.execute(
                select(WeatherSubscription).where(WeatherSubscription.telegram_id == message.from_user.id)
            )
            saved = result.scalar_one_or_none()
            if saved:
                saved.last_sent_at = datetime.utcnow()
                await session.commit()
    except Exception as exc:
        logging.warning("Об-ҳаво олинмади: %s", exc)
        await message.answer(
            "Об-ҳаво хизмати ҳозир жавоб бермади. Бот бироздан кейин яна уринади."
            if lang == "uz" else "Сервис погоды временно не ответил. Бот попробует ещё раз позже."
        )
    await state.clear()
    await message.answer(
        "✅ Об-ҳаво хабарлари ёқилди. Ҳар 8 соатда юбораман."
        if lang == "uz" else "✅ Погода включена. Буду отправлять каждые 8 часов.",
        reply_markup=main_menu(is_admin(message.from_user.id), lang),
    )


@router.message(F.text.in_({"➕ Админ қўшиш", "➕ Добавить админа"}))
async def admin_add_start(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    if message.from_user.id != PRIMARY_ADMIN_ID:
        await message.answer(
            "Бу амал фақат бош админ учун." if lang == "uz" else "Это действие доступно только главному админу."
        )
        return
    await state.set_state(AdminAdd.telegram_id)
    await message.answer(
        "Янги админнинг Telegram ID рақамини юборинг. У аввал ботга /start босган бўлиши керак."
        if lang == "uz" else
        "Отправьте Telegram ID нового админа. Сначала он должен нажать /start в боте.",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text=back_button(lang))]], resize_keyboard=True
        ),
    )


@router.message(AdminAdd.telegram_id)
async def admin_add_finish(message: Message, state: FSMContext, bot: Bot) -> None:
    lang = await get_user_language(message.from_user.id)
    if message.from_user.id != PRIMARY_ADMIN_ID:
        await state.clear()
        await message.answer("Бу амал фақат бош админ учун." if lang == "uz" else "Это действие доступно только главному админу.")
        return
    if message.text == back_button(lang):
        await state.clear()
        await message.answer("Асосий меню:", reply_markup=main_menu(True, lang))
        return
    raw_id = (message.text or "").strip()
    if not raw_id.isdigit():
        await message.answer("Фақат Telegram ID рақамини юборинг." if lang == "uz" else "Отправьте только Telegram ID.")
        return
    telegram_id = int(raw_id)
    async with database.SessionLocal() as session:
        known_user = await session.scalar(select(User).where(User.telegram_id == telegram_id))
        if not known_user:
            await message.answer(
                "Бу фойдаланувчи топилмади. Аввал у ботга /start боссин, кейин ID ни қайта юборинг."
                if lang == "uz" else
                "Пользователь не найден. Пусть сначала нажмёт /start в боте, затем отправьте ID снова."
            )
            return
        if telegram_id in config.admin_ids:
            await message.answer("Бу фойдаланувчи аллақачон админ." if lang == "uz" else "Этот пользователь уже админ.")
            return
        session.add(AppAdmin(telegram_id=telegram_id, added_by=message.from_user.id))
        await session.commit()
    config.admin_ids.append(telegram_id)
    await state.clear()
    await message.answer(
        f"✅ {telegram_id} админ қилиб қўшилди." if lang == "uz" else f"✅ {telegram_id} добавлен как админ.",
        reply_markup=main_menu(True, lang),
    )
    try:
        new_lang = await get_user_language(telegram_id)
        await bot.send_message(
            telegram_id,
            "✅ Сиз SafarX админи қилиб қўшилдингиз." if new_lang == "uz" else "✅ Вы добавлены как администратор SafarX.",
            reply_markup=main_menu(True, new_lang),
        )
    except Exception as exc:
        logging.warning("Янги админга хабар юборилмади: %s", exc)


@router.message(F.text == "Профил")
@router.message(F.text == "👤 Профил")
@router.message(F.text == "Profil")
@router.message(F.text == "👤 Profil")
@router.message(F.text == "Профиль")
@router.message(F.text == "👤 Профиль")
async def profile(message: Message) -> None:
    lang = await get_user_language(message.from_user.id)
    async with database.SessionLocal() as session:
        result = await session.execute(select(User).where(User.telegram_id == message.from_user.id))
        user = result.scalar_one_or_none()
    if not user:
        await message.answer("Профил топилмади. /start босинг." if lang == "uz" else "Профиль не найден. Нажмите /start.")
        return
    await message.answer(
        (f"Профил\n\nИсм: {user.full_name or '-'}\nТелефон: {user.phone or '-'}\nРоль: {role_label(user.role)}")
        if lang == "uz" else
        (f"Профиль\n\nИмя: {user.full_name or '-'}\nТелефон: {user.phone or '-'}\nРоль: {role_label(user.role, 'ru')}")
    )


@router.message(F.text == "Админ панели")
@router.message(F.text == "🛠 Админ панели")
@router.message(F.text == "Анализ")
@router.message(F.text == "📊 Анализ")
@router.message(F.text == "Admin panel")
@router.message(F.text == "🛠 Admin panel")
@router.message(F.text == "Analiz")
@router.message(F.text == "📊 Analiz")
@router.message(F.text == "Аналитика")
@router.message(F.text == "📊 Аналитика")
async def admin_panel(message: Message) -> None:
    if not is_admin(message.from_user.id):
        await message.answer("Сиз админ эмассиз.")
        return
    lang = await get_user_language(message.from_user.id)
    await message.answer(
        "📊 Қайси анализни кўрамиз?" if lang == "uz" else "📊 Какую аналитику открыть?",
        reply_markup=admin_analysis_keyboard(lang),
    )
    return
    tz = timezone(timedelta(hours=5))
    today_str = datetime.now(tz).date().isoformat()
    week_since = datetime.utcnow() - timedelta(days=7)
    async with database.SessionLocal() as session:
        users_count = await session.scalar(select(func.count(User.id)))
        passengers_count = await session.scalar(select(func.count(User.id)).where(User.role == "passenger"))
        drivers_count = await session.scalar(select(func.count(Driver.id)))
        active_drivers_count = await session.scalar(select(func.count(Driver.id)).where(Driver.status == "active"))
        pending_drivers_count = await session.scalar(select(func.count(Driver.id)).where(Driver.status == "pending"))
        orders_count = await session.scalar(select(func.count(Order.id)))
        searching_orders_count = await session.scalar(
            select(func.count(Order.id)).where(Order.status == "searching_driver")
        )
        accepted_orders_count = await session.scalar(select(func.count(Order.id)).where(Order.status == "accepted"))
        active_trips_count = await session.scalar(select(func.count(DriverTrip.id)).where(DriverTrip.status == "active"))
        today_orders_count = await session.scalar(select(func.count(Order.id)).where(Order.date == today_str))
        week_orders_count = await session.scalar(select(func.count(Order.id)).where(Order.created_at >= week_since))
        week_orders_result = await session.execute(select(Order).where(Order.created_at >= week_since))
        week_orders = week_orders_result.scalars().all()
        week_order_ids = [order.id for order in week_orders]
        week_orders_by_id = {order.id: order for order in week_orders}

        order_messages = []
        if week_order_ids:
            order_messages_result = await session.execute(
                select(OrderMessage).where(OrderMessage.order_id.in_(week_order_ids))
            )
            order_messages = order_messages_result.scalars().all()

        users_result = await session.execute(select(User))
        users_by_id = {user.id: user for user in users_result.scalars().all()}
        drivers_result = await session.execute(select(Driver))
        drivers = drivers_result.scalars().all()
        drivers_by_id = {driver.id: driver for driver in drivers}
        driver_by_user_id = {driver.user_id: driver for driver in drivers}
        ratings_result = await session.execute(select(Rating))
        ratings = ratings_result.scalars().all()

    driver_stats: dict[int, dict[str, Any]] = {}
    passenger_stats: dict[int, dict[str, Any]] = {}
    driver_ratings: dict[int, list[int]] = {}
    passenger_given_ratings: dict[int, list[int]] = {}

    for rating in ratings:
        driver_ratings.setdefault(rating.driver_id, []).append(rating.stars)
        passenger_given_ratings.setdefault(rating.passenger_id, []).append(rating.stars)

    for order in week_orders:
        passenger_stat = passenger_stats.setdefault(
            order.passenger_id,
            {"orders": 0, "accepted": 0, "completed": 0, "cancelled": 0},
        )
        passenger_stat["orders"] += 1
        if order.status in {"accepted", "completed", "disputed"}:
            passenger_stat["accepted"] += 1
        if order.status == "completed":
            passenger_stat["completed"] += 1
        if order.status in {"cancelled", "expired", "rejected"}:
            passenger_stat["cancelled"] += 1

        if order.driver_id:
            driver_stat = driver_stats.setdefault(
                order.driver_id,
                {"accepted": 0, "completed": 0, "rejected": 0},
            )
            if order.status in {"accepted", "completed", "disputed"}:
                driver_stat["accepted"] += 1
            if order.status == "completed":
                driver_stat["completed"] += 1
            if order.status == "rejected":
                driver_stat["rejected"] += 1

    for order_message in order_messages:
        driver = driver_by_user_id.get(order_message.driver_user_id)
        if not driver:
            continue
        driver_stat = driver_stats.setdefault(
            driver.id,
            {"accepted": 0, "completed": 0, "rejected": 0},
        )
        order = week_orders_by_id.get(order_message.order_id)
        if order and order.driver_id == driver.id and order.status == "rejected":
            continue
        if order_message.status in {"rejected", "cancelled"}:
            driver_stat["rejected"] += 1

    def _short_name(user: User | None) -> str:
        return html.escape((user.full_name or user.phone or "-")[:32]) if user else "-"

    def _avg(values: list[int]) -> str:
        return f"{(sum(values) / len(values)):.1f}" if values else "-"

    top_drivers = sorted(
        driver_stats.items(),
        key=lambda item: (item[1]["accepted"], item[1]["completed"], -item[1]["rejected"]),
        reverse=True,
    )[:8]
    top_passengers = sorted(
        passenger_stats.items(),
        key=lambda item: (item[1]["completed"], item[1]["accepted"], item[1]["orders"]),
        reverse=True,
    )[:8]

    if lang == "ru":
        driver_lines = [
            (
                f"{index}. {_short_name(users_by_id.get(drivers_by_id[driver_id].user_id))} — "
                f"принял: {stats['accepted']}, завершил: {stats['completed']}, отказ: {stats['rejected']}, "
                f"⭐ {_avg(driver_ratings.get(driver_id, []))}"
            )
            for index, (driver_id, stats) in enumerate(top_drivers, start=1)
            if driver_id in drivers_by_id
        ]
        passenger_lines = [
            (
                f"{index}. {_short_name(users_by_id.get(passenger_id))} — "
                f"заказов: {stats['orders']}, поездок: {stats['completed']}, активно/принято: {stats['accepted']}, "
                f"отменено: {stats['cancelled']}, оценок дал: {len(passenger_given_ratings.get(passenger_id, []))}"
            )
            for index, (passenger_id, stats) in enumerate(top_passengers, start=1)
        ]
    else:
        driver_lines = [
            (
                f"{index}. {_short_name(users_by_id.get(drivers_by_id[driver_id].user_id))} — "
                f"олди: {stats['accepted']}, якунлади: {stats['completed']}, рад: {stats['rejected']}, "
                f"⭐ {_avg(driver_ratings.get(driver_id, []))}"
            )
            for index, (driver_id, stats) in enumerate(top_drivers, start=1)
            if driver_id in drivers_by_id
        ]
        passenger_lines = [
            (
                f"{index}. {_short_name(users_by_id.get(passenger_id))} — "
                f"буюртма: {stats['orders']}, сафар: {stats['completed']}, қабул қилинган: {stats['accepted']}, "
                f"бекор/рад: {stats['cancelled']}, баҳо берди: {len(passenger_given_ratings.get(passenger_id, []))}"
            )
            for index, (passenger_id, stats) in enumerate(top_passengers, start=1)
        ]
    if lang == "ru":
        text = (
            "📊 Админ аналитика\n\n"
            f"Пользователи: {users_count or 0}\n"
            f"Пассажиры: {passengers_count or 0}\n"
            f"Водители всего: {drivers_count or 0}\n"
            f"Подтвержденные водители: {active_drivers_count or 0}\n"
            f"Водители на проверке: {pending_drivers_count or 0}\n"
            f"Активные маршруты водителей: {active_trips_count or 0}\n"
            f"Заказы всего: {orders_count or 0}\n"
            f"Заказы сегодня: {today_orders_count or 0}\n"
            f"Заказы за 7 дней: {week_orders_count or 0}\n"
            f"Открытые заказы: {searching_orders_count or 0}\n"
            f"Принятые заказы: {accepted_orders_count or 0}"
        )
    else:
        text = (
            "📊 Админ анализ\n\n"
            f"Фойдаланувчилар: {users_count or 0}\n"
            f"Йўловчилар: {passengers_count or 0}\n"
            f"Ҳайдовчилар жами: {drivers_count or 0}\n"
            f"Тасдиқланган ҳайдовчилар: {active_drivers_count or 0}\n"
            f"Тасдиқ кутаётган ҳайдовчилар: {pending_drivers_count or 0}\n"
            f"Ҳайдовчи эълонлари актив: {active_trips_count or 0}\n"
            f"Буюртмалар жами: {orders_count or 0}\n"
            f"Бугунги буюртмалар: {today_orders_count or 0}\n"
            f"7 кунлик буюртмалар: {week_orders_count or 0}\n"
            f"Очиқ буюртмалар: {searching_orders_count or 0}\n"
            f"Қабул қилинган буюртмалар: {accepted_orders_count or 0}\n\n"
            "Топ ҳайдовчилар (7 кун):\n"
            + ("\n".join(driver_lines) if driver_lines else "Ҳали маълумот йўқ.")
            + "\n\nТоп йўловчилар (7 кун):\n"
            + ("\n".join(passenger_lines) if passenger_lines else "Ҳали маълумот йўқ.")
        )
    if lang == "ru":
        text += (
            "\n\nТоп водителей за 7 дней:\n"
            + ("\n".join(driver_lines) if driver_lines else "Пока нет данных.")
            + "\n\nТоп пассажиров за 7 дней:\n"
            + ("\n".join(passenger_lines) if passenger_lines else "Пока нет данных.")
        )
    await message.answer(
        text,
        reply_markup=main_menu(True, lang),
    )


async def build_admin_analysis_text(section: str, lang: str = "uz") -> str:
    week_since = datetime.utcnow() - timedelta(days=7)
    today_str = datetime.now(timezone(timedelta(hours=5))).date().isoformat()

    async with database.SessionLocal() as session:
        users_count = await session.scalar(select(func.count(User.id)))
        passengers_count = await session.scalar(select(func.count(User.id)).where(User.role == "passenger"))
        drivers_count = await session.scalar(select(func.count(Driver.id)))
        active_drivers_count = await session.scalar(select(func.count(Driver.id)).where(Driver.status == "active"))
        pending_drivers_count = await session.scalar(select(func.count(Driver.id)).where(Driver.status == "pending"))
        active_trips_count = await session.scalar(select(func.count(DriverTrip.id)).where(DriverTrip.status == "active"))
        orders_count = await session.scalar(select(func.count(Order.id)))
        today_orders_count = await session.scalar(select(func.count(Order.id)).where(Order.date == today_str))
        week_orders_result = await session.execute(select(Order).where(Order.created_at >= week_since))
        week_orders = week_orders_result.scalars().all()
        week_order_ids = [order.id for order in week_orders]
        week_orders_by_id = {order.id: order for order in week_orders}

        order_messages = []
        if week_order_ids:
            order_messages_result = await session.execute(
                select(OrderMessage).where(OrderMessage.order_id.in_(week_order_ids))
            )
            order_messages = order_messages_result.scalars().all()

        users_result = await session.execute(select(User))
        users_by_id = {user.id: user for user in users_result.scalars().all()}
        drivers_result = await session.execute(select(Driver))
        drivers = drivers_result.scalars().all()
        drivers_by_id = {driver.id: driver for driver in drivers}
        driver_by_user_id = {driver.user_id: driver for driver in drivers}
        ratings_result = await session.execute(select(Rating))
        ratings = ratings_result.scalars().all()
        complaints_result = await session.execute(select(Complaint))
        complaints = complaints_result.scalars().all()

    def short_user(user: User | None) -> str:
        return html.escape((user.full_name or user.phone or "-")[:32]) if user else "-"

    def avg(values: list[int]) -> str:
        return f"{sum(values) / len(values):.1f}" if values else "-"

    def percent(part: int, total: int) -> str:
        return f"{(part * 100 / total):.0f}%" if total else "0%"

    driver_stats: dict[int, dict[str, int]] = {}
    passenger_stats: dict[int, dict[str, int]] = {}
    driver_ratings: dict[int, list[int]] = {}
    passenger_ratings: dict[int, list[int]] = {}
    driver_complaints: dict[int, int] = {}

    for rating in ratings:
        driver_ratings.setdefault(rating.driver_id, []).append(rating.stars)
        passenger_ratings.setdefault(rating.passenger_id, []).append(rating.stars)

    for complaint in complaints:
        driver_complaints[complaint.driver_id] = driver_complaints.get(complaint.driver_id, 0) + 1

    for order in week_orders:
        passenger_stat = passenger_stats.setdefault(
            order.passenger_id,
            {"orders": 0, "accepted": 0, "completed": 0, "cancelled": 0, "open": 0},
        )
        passenger_stat["orders"] += 1
        if order.status == "searching_driver":
            passenger_stat["open"] += 1
        if order.status in {"accepted", "completed", "disputed"}:
            passenger_stat["accepted"] += 1
        if order.status == "completed":
            passenger_stat["completed"] += 1
        if order.status in {"cancelled", "expired", "rejected"}:
            passenger_stat["cancelled"] += 1

        if order.driver_id:
            driver_stat = driver_stats.setdefault(
                order.driver_id,
                {"accepted": 0, "completed": 0, "rejected": 0, "active": 0},
            )
            if order.status == "accepted":
                driver_stat["active"] += 1
            if order.status in {"accepted", "completed", "disputed"}:
                driver_stat["accepted"] += 1
            if order.status == "completed":
                driver_stat["completed"] += 1
            if order.status == "rejected":
                driver_stat["rejected"] += 1

    for order_message in order_messages:
        driver = driver_by_user_id.get(order_message.driver_user_id)
        if not driver:
            continue
        driver_stat = driver_stats.setdefault(
            driver.id,
            {"accepted": 0, "completed": 0, "rejected": 0, "active": 0},
        )
        order = week_orders_by_id.get(order_message.order_id)
        if order and order.driver_id == driver.id and order.status == "rejected":
            continue
        if order_message.status in {"rejected", "cancelled"}:
            driver_stat["rejected"] += 1

    week_total = len(week_orders)
    week_open = sum(1 for order in week_orders if order.status == "searching_driver")
    week_accepted = sum(1 for order in week_orders if order.status in {"accepted", "completed", "disputed"})
    week_completed = sum(1 for order in week_orders if order.status == "completed")
    week_cancelled = sum(1 for order in week_orders if order.status in {"cancelled", "expired", "rejected"})
    week_disputed = sum(1 for order in week_orders if order.status == "disputed")

    if section == "summary":
        if lang == "ru":
            return (
                "📈 <b>Общая аналитика</b>\n\n"
                f"Пользователи: <b>{users_count or 0}</b>\n"
                f"Пассажиры: <b>{passengers_count or 0}</b>\n"
                f"Водители всего: <b>{drivers_count or 0}</b>\n"
                f"Активные водители: <b>{active_drivers_count or 0}</b>\n"
                f"На проверке: <b>{pending_drivers_count or 0}</b>\n"
                f"Активные маршруты: <b>{active_trips_count or 0}</b>\n\n"
                f"Заказы всего: <b>{orders_count or 0}</b>\n"
                f"Сегодня: <b>{today_orders_count or 0}</b>\n"
                f"За 7 дней: <b>{week_total}</b>\n"
                f"Открытые: <b>{week_open}</b>\n"
                f"Принятые: <b>{week_accepted}</b> ({percent(week_accepted, week_total)})\n"
                f"Завершённые: <b>{week_completed}</b> ({percent(week_completed, week_total)})\n"
                f"Отменённые/истёкшие: <b>{week_cancelled}</b>\n"
                f"Спорные: <b>{week_disputed}</b>"
            )
        return (
            "📈 <b>Умумий анализ</b>\n\n"
            f"Фойдаланувчилар: <b>{users_count or 0}</b>\n"
            f"Йўловчилар: <b>{passengers_count or 0}</b>\n"
            f"Ҳайдовчилар жами: <b>{drivers_count or 0}</b>\n"
            f"Тасдиқланган ҳайдовчилар: <b>{active_drivers_count or 0}</b>\n"
            f"Тасдиқ кутаётганлар: <b>{pending_drivers_count or 0}</b>\n"
            f"Актив йўналишлар: <b>{active_trips_count or 0}</b>\n\n"
            f"Буюртмалар жами: <b>{orders_count or 0}</b>\n"
            f"Бугун: <b>{today_orders_count or 0}</b>\n"
            f"7 кунда: <b>{week_total}</b>\n"
            f"Очиқ: <b>{week_open}</b>\n"
            f"Қабул қилинган: <b>{week_accepted}</b> ({percent(week_accepted, week_total)})\n"
            f"Якунланган: <b>{week_completed}</b> ({percent(week_completed, week_total)})\n"
            f"Бекор/рад/вақти ўтган: <b>{week_cancelled}</b>\n"
            f"Шикоятли: <b>{week_disputed}</b>"
        )

    if section == "drivers":
        top_drivers = sorted(
            driver_stats.items(),
            key=lambda item: (item[1]["accepted"], item[1]["completed"], -item[1]["rejected"]),
            reverse=True,
        )[:15]
        lines = []
        accepted_label = "Олди" if lang == "uz" else "Принял"
        completed_label = "Якунлади" if lang == "uz" else "Завершил"
        active_label = "Актив" if lang == "uz" else "Активно"
        rejected_label = "Рад" if lang == "uz" else "Отказ"
        for index, (driver_id, stats) in enumerate(top_drivers, start=1):
            driver = drivers_by_id.get(driver_id)
            if not driver:
                continue
            name = short_user(users_by_id.get(driver.user_id))
            lines.append(
                f"{index}. <b>{name}</b>\n"
                f"   {accepted_label}: {stats['accepted']} | {completed_label}: {stats['completed']} | {active_label}: {stats['active']} | {rejected_label}: {stats['rejected']} | ⭐ {avg(driver_ratings.get(driver_id, []))}"
            )
        title = "🚕 <b>Ҳайдовчилар анализи — 7 кун</b>" if lang == "uz" else "🚕 <b>Аналитика водителей — 7 дней</b>"
        empty = "Ҳали маълумот йўқ." if lang == "uz" else "Пока нет данных."
        return title + "\n\n" + ("\n".join(lines) if lines else empty)

    if section == "passengers":
        top_passengers = sorted(
            passenger_stats.items(),
            key=lambda item: (item[1]["completed"], item[1]["accepted"], item[1]["orders"]),
            reverse=True,
        )[:15]
        lines = []
        orders_label = "Буюртма" if lang == "uz" else "Заказы"
        trips_label = "Сафар" if lang == "uz" else "Поездки"
        accepted_label = "Қабул" if lang == "uz" else "Принято"
        open_label = "Очиқ" if lang == "uz" else "Открыто"
        cancelled_label = "Бекор/рад" if lang == "uz" else "Отмена/отказ"
        for index, (passenger_id, stats) in enumerate(top_passengers, start=1):
            name = short_user(users_by_id.get(passenger_id))
            lines.append(
                f"{index}. <b>{name}</b>\n"
                f"   {orders_label}: {stats['orders']} | {trips_label}: {stats['completed']} | {accepted_label}: {stats['accepted']} | {open_label}: {stats['open']} | {cancelled_label}: {stats['cancelled']}"
            )
        title = "🧍 <b>Йўловчилар анализи — 7 кун</b>" if lang == "uz" else "🧍 <b>Аналитика пассажиров — 7 дней</b>"
        empty = "Ҳали маълумот йўқ." if lang == "uz" else "Пока нет данных."
        return title + "\n\n" + ("\n".join(lines) if lines else empty)

    top_rated = sorted(
        drivers_by_id.keys(),
        key=lambda driver_id: (
            len(driver_ratings.get(driver_id, [])),
            sum(driver_ratings.get(driver_id, [])) / len(driver_ratings.get(driver_id, [])) if driver_ratings.get(driver_id) else 0,
        ),
        reverse=True,
    )[:10]
    lines = []
    for index, driver_id in enumerate(top_rated, start=1):
        driver = drivers_by_id.get(driver_id)
        if not driver:
            continue
        stars = driver_ratings.get(driver_id, [])
        name = short_user(users_by_id.get(driver.user_id))
        rating_label = "та баҳо" if lang == "uz" else "оценок"
        complaint_label = "шикоят" if lang == "uz" else "жалоб"
        lines.append(
            f"{index}. <b>{name}</b> — ⭐ {avg(stars)} ({len(stars)} {rating_label}), {complaint_label}: {driver_complaints.get(driver_id, 0)}"
        )
    complaints_total = len(complaints)
    title = "⭐ <b>Рейтинг ва шикоятлар</b>" if lang == "uz" else "⭐ <b>Рейтинг и жалобы</b>"
    empty = "Ҳали рейтинг йўқ." if lang == "uz" else "Пока нет рейтингов."
    total_complaints_label = "Жами шикоят" if lang == "uz" else "Всего жалоб"
    return title + f"\n\n{total_complaints_label}: <b>{complaints_total}</b>\n\n" + ("\n".join(lines) if lines else empty)


@router.callback_query(F.data.startswith("admin_analysis:"))
async def admin_analysis_callback(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Сиз админ эмассиз.", show_alert=True)
        return
    section = callback.data.split(":")[-1]
    lang = await get_user_language(callback.from_user.id)
    if section == "close":
        await callback.message.delete()
        await callback.answer()
        return
    text = await build_admin_analysis_text(section, lang)
    await callback.message.edit_text(
        text,
        reply_markup=admin_analysis_keyboard(lang),
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(F.text == "Йўловчилар")
@router.message(F.text == "👥 Йўловчилар")
@router.message(F.text == "Yo'lovchilar")
@router.message(F.text == "👥 Yo'lovchilar")
@router.message(F.text == "Пассажиры")
@router.message(F.text == "👥 Пассажиры")
async def admin_passengers(message: Message) -> None:
    if not is_admin(message.from_user.id):
        await message.answer("Сиз админ эмассиз.")
        return
    lang = await get_user_language(message.from_user.id)
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(User)
            .where(User.phone.is_not(None))
            .order_by(User.id.desc())
            .limit(20)
        )
        users = result.scalars().all()
    if not users:
        await message.answer("Ҳозирча телефон рақамли фойдаланувчи йўқ.", reply_markup=main_menu(True, lang))
        return
    text = "👥 Охирги 20 та фойдаланувчи рақами:\n\n"
    for user in users:
        role = role_label(user.role, lang)
        text += f"#{user.id} | {user.full_name or '-'} | {user.phone or '-'} | {role}\n"
    await message.answer(text, reply_markup=main_menu(True, lang))


@router.message(F.text == "Ҳайдовчилар")
@router.message(F.text == "🚘 Ҳайдовчилар")
@router.message(F.text == "Haydovchilar")
@router.message(F.text == "🚘 Haydovchilar")
@router.message(F.text == "Водители")
@router.message(F.text == "🚘 Водители")
async def admin_drivers(message: Message) -> None:
    if not is_admin(message.from_user.id):
        await message.answer("Сиз админ эмассиз.")
        return
    lang = await get_user_language(message.from_user.id)
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(Driver, User)
            .join(User, Driver.user_id == User.id)
            .order_by(Driver.id.desc())
            .limit(20)
        )
        rows = result.all()
    if not rows:
        await message.answer("Ҳозирча ҳайдовчи йўқ.", reply_markup=main_menu(True, lang))
        return
    await message.answer("🚘 Охирги 20 та ҳайдовчи:", reply_markup=main_menu(True, lang))
    for driver, user in rows:
        text = (
            f"#{driver.id} | {user.full_name or '-'} | {user.phone or '-'}\n"
            f"Машина: {driver.car_model} {driver.car_color}, {driver.car_number}\n"
            f"Ҳолат: {status_label(driver.status)}"
        )
        await message.answer(text, reply_markup=admin_driver_manage_keyboard(driver.id, driver.status))


@router.message(F.text == "📢 Хабар юбориш")
@router.message(F.text == "📢 Xabar yuborish")
@router.message(F.text == "📢 Рассылка")
async def admin_broadcast_start(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        await message.answer("Сиз админ эмассиз.")
        return
    lang = await get_user_language(message.from_user.id)
    await state.set_state(AdminBroadcast.target)
    await message.answer(
        "Кимга хабар юборилсин?" if lang == "uz" else "Кому отправить сообщение?",
        reply_markup=broadcast_target_keyboard(lang),
    )


@router.message(AdminBroadcast.target)
async def admin_broadcast_target(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    if message.text == back_button(lang):
        await state.clear()
        await message.answer("Бекор қилинди.", reply_markup=main_menu(True, lang))
        return
    target_map = {
        "Ҳаммага": "all", "Hammaga": "all", "Всем": "all",
        "Йўловчиларга": "passenger", "Yo'lovchilarga": "passenger", "Пассажирам": "passenger",
        "Ҳайдовчиларга": "driver", "Haydovchilarga": "driver", "Водителям": "driver",
    }
    target = target_map.get(message.text)
    if not target:
        await message.answer("Илтимос, тугмалардан бирини танланг.")
        return
    await state.update_data(target=target)
    await state.set_state(AdminBroadcast.text)
    await message.answer(
        "Юбормоқчи бўлган хабар матнини ёзинг:" if lang == "uz" else "Напишите текст сообщения:",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=back_button(lang))]], resize_keyboard=True),
    )


@router.message(AdminBroadcast.text)
async def admin_broadcast_send(message: Message, state: FSMContext, bot: Bot) -> None:
    lang = await get_user_language(message.from_user.id)
    if message.text == back_button(lang):
        await state.clear()
        await message.answer("Бекор қилинди.", reply_markup=main_menu(True, lang))
        return
    data = await state.get_data()
    target = data.get("target", "all")
    broadcast_text = message.text
    await state.clear()

    async with database.SessionLocal() as session:
        if target == "all":
            result = await session.execute(select(User.telegram_id))
        elif target == "passenger":
            result = await session.execute(select(User.telegram_id).where(User.role == "passenger"))
        else:
            result = await session.execute(
                select(User.telegram_id).join(Driver, Driver.user_id == User.id)
            )
        telegram_ids = [row[0] for row in result.all()]

    await message.answer(f"Юборилмоқда... ({len(telegram_ids)} та фойдаланувчига)", reply_markup=main_menu(True, lang))
    sent = 0
    failed = 0
    for telegram_id in telegram_ids:
        try:
            await bot.send_message(telegram_id, broadcast_text)
            sent += 1
        except Exception:
            failed += 1
    await message.answer(f"✅ Юборилди: {sent} та\n❌ Юборилмади: {failed} та")


@router.message(F.text == "🔍 Қидириш")
@router.message(F.text == "🔍 Qidirish")
@router.message(F.text == "🔍 Поиск")
async def admin_search_start(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        await message.answer("Сиз админ эмассиз.")
        return
    lang = await get_user_language(message.from_user.id)
    await state.set_state(AdminSearch.query)
    await message.answer(
        "Қидириш учун ИД, телефон рақами ёки исмни ёзинг:"
        if lang == "uz"
        else "Введите ID, номер телефона или имя для поиска:",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=back_button(lang))]], resize_keyboard=True),
    )


@router.message(AdminSearch.query)
async def admin_search_run(message: Message, state: FSMContext) -> None:
    lang = await get_user_language(message.from_user.id)
    if message.text == back_button(lang):
        await state.clear()
        await message.answer("Бекор қилинди.", reply_markup=main_menu(True, lang))
        return
    query = message.text.strip()
    await state.clear()

    async with database.SessionLocal() as session:
        filters = []
        clean_id = clean_int(query)
        if clean_id:
            filters.append(User.id == clean_id)
        filters.append(User.phone.ilike(f"%{query}%"))
        filters.append(User.full_name.ilike(f"%{query}%"))
        result = await session.execute(
            select(User).where(or_(*filters)).limit(10)
        )
        users = result.scalars().all()

    if not users:
        await message.answer("Ҳеч нарса топилмади.", reply_markup=main_menu(True, lang))
        return

    for user in users:
        async with database.SessionLocal() as session2:
            driver_row = await session2.execute(select(Driver).where(Driver.user_id == user.id))
            driver = driver_row.scalars().first()
        text = (
            f"#{user.id} | {user.full_name or '-'} | {user.phone or '-'}\n"
            f"Тил: {user.language or '-'} | Роль: {role_label(user.role)}"
        )
        if driver:
            text += f"\n🚘 Ҳайдовчи: {driver.car_model} {driver.car_color}, ҳолат: {status_label(driver.status)}"
            await message.answer(text, reply_markup=admin_driver_manage_keyboard(driver.id, driver.status))
        else:
            await message.answer(text, reply_markup=main_menu(True, lang))


@router.message(F.text == "Очиқ буюртмалар")
@router.message(F.text == "📦 Очиқ буюртмалар")
@router.message(F.text == "Ochiq buyurtmalar")
@router.message(F.text == "📦 Ochiq buyurtmalar")
@router.message(F.text == "Открытые заказы")
@router.message(F.text == "📦 Открытые заказы")
async def admin_open_orders(message: Message) -> None:
    if not is_admin(message.from_user.id):
        await message.answer("Сиз админ эмассиз.")
        return
    lang = await get_user_language(message.from_user.id)
    async with database.SessionLocal() as session:
        result = await session.execute(
            select(Order, User)
            .join(User, Order.passenger_id == User.id)
            .where(Order.status == "searching_driver")
            .order_by(Order.id.desc())
            .limit(20)
        )
        rows = result.all()
    if not rows:
        await message.answer(
            "Ҳозирча очиқ буюртма йўқ." if lang == "uz" else "Пока нет открытых заказов.",
            reply_markup=main_menu(True, lang),
        )
        return
    await message.answer(
        f"📦 Очиқ буюртмалар: {len(rows)} та" if lang == "uz"
        else f"📦 Открытых заказов: {len(rows)}",
        reply_markup=main_menu(True, lang),
    )
    for order, passenger in rows:
        text = (
            f"#{order.id} | {order.from_city} → {order.to_city}\n"
            f"{order.date} {order_time_label(order.time, lang)}, {order.passengers_count} "
            f"{'киши' if lang == 'uz' else 'пасс.'}\n"
            f"{'Йўловчи' if lang == 'uz' else 'Пассажир'}: "
            f"{passenger.full_name or '-'} | {passenger.phone or '-'}"
        )
        await message.answer(
            text,
            reply_markup=admin_order_keyboard(order.id, passenger.telegram_id, lang),
        )


@router.callback_query(F.data.startswith("admin_order:cancel:"))
async def admin_cancel_order(callback: CallbackQuery, bot: Bot) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Сиз админ эмассиз.", show_alert=True)
        return
    order_id = int(callback.data.split(":")[-1])
    lang = await get_user_language(callback.from_user.id)
    success, reason = await cancel_order_by_passenger_or_admin(
        bot, order_id, callback.from_user.id, admin=True
    )
    if not success:
        await callback.answer(
            reason if lang == "uz" else "Заказ уже закрыт.", show_alert=True
        )
        return
    await callback.message.edit_text(
        "❌ Буюртма админ томонидан ёпилди."
        if lang == "uz" else "❌ Заказ закрыт администратором."
    )
    await callback.answer("Буюртма ёпилди" if lang == "uz" else "Заказ закрыт")


@router.message(F.text == "Асосий меню")
async def back_to_main(message: Message, state: FSMContext) -> None:
    await state.clear()
    lang = await get_user_language(message.from_user.id)
    await message.answer(
        "Асосий меню" if lang == "uz" else "Главное меню",
        reply_markup=main_menu(is_admin(message.from_user.id), lang),
    )


async def auto_expire_trips(bot: Bot) -> None:
    """Ҳар 30 дақиқада эскирган йўналиш ва буюртмаларни ўчиради."""
    while True:
        try:
            tz = timezone(timedelta(hours=5))
            now = datetime.now(tz)
            now_date = now.date().isoformat()
            now_time = now.strftime("%H:%M")

            async with database.SessionLocal() as session:
                # Eskirgan yo'nalishlar
                result = await session.execute(
                    select(DriverTrip)
                    .where(DriverTrip.status == "active")
                    .where(
                        (DriverTrip.date < now_date) |
                        ((DriverTrip.date == now_date) & (DriverTrip.time <= now_time))
                    )
                )
                expired_trips = result.scalars().all()
                for trip in expired_trips:
                    trip.status = "expired"
                    logging.info("Йўналиш муддати ўтди: trip_id=%s", trip.id)
                    if trip.channel_message_id and config.channel_id:
                        try:
                            await bot.edit_message_text(
                                "⛔ Бу йўналиш муддати ўтди.",
                                chat_id=config.channel_id,
                                message_id=trip.channel_message_id,
                            )
                        except Exception:
                            pass

                # Eskirgan buyurtmalar
                order_result = await session.execute(
                    select(Order)
                    .where(Order.status == "searching_driver")
                    .where(
                        (Order.date < now_date) |
                        ((Order.date == now_date) & (Order.time <= now_time))
                    )
                )
                expired_orders = order_result.scalars().all()
                for order in expired_orders:
                    order.status = "expired"
                    logging.info("Буюртма муддати ўтди: order_id=%s", order.id)
                    if order.channel_message_id and config.channel_id:
                        try:
                            await bot.delete_message(
                                chat_id=config.channel_id,
                                message_id=order.channel_message_id,
                            )
                        except Exception:
                            try:
                                await bot.edit_message_text(
                                    "⛔ Бу буюртма муддати ўтди.",
                                    chat_id=config.channel_id,
                                    message_id=order.channel_message_id,
                                )
                            except Exception:
                                pass
                    try:
                        await close_order_messages(bot, order.id, None)
                    except Exception:
                        pass

                completion_deadline = datetime.utcnow() - timedelta(hours=1)
                completion_result = await session.execute(
                    select(Order, User)
                    .join(User, Order.passenger_id == User.id)
                    .where(Order.status == "accepted")
                    .where(Order.completion_requested_at.is_not(None))
                    .where(Order.completion_requested_at <= completion_deadline)
                )
                auto_completed = completion_result.all()
                for completed_order, _passenger in auto_completed:
                    completed_order.status = "completed"
                    completed_order.completed_at = datetime.utcnow()

                await session.commit()
                if expired_trips:
                    logging.info("%d та йўналиш ўчирилди.", len(expired_trips))
                if expired_orders:
                    logging.info("%d та буюртма ўчирилди.", len(expired_orders))
                for completed_order, passenger in auto_completed:
                    passenger_lang = passenger.language or "uz"
                    try:
                        await bot.send_message(
                            passenger.telegram_id,
                            "✅ Сафар автоматик якунланди. Ҳайдовчини баҳоланг:"
                            if passenger_lang == "uz" else
                            "✅ Поездка завершена автоматически. Оцените водителя:",
                            reply_markup=rating_keyboard(completed_order.id),
                        )
                    except Exception as exc:
                        logging.warning("Автоматик якунлаш хабари юборилмади: %s", exc)

        except Exception as exc:
            logging.error("auto_expire_trips xatosi: %s", exc)

        await asyncio.sleep(5 * 60)  # har 5 daqiqada tekshiradi


async def warn_if_channel_unprotected(bot: Bot) -> None:
    """Notify admins when Telegram's channel content protection is disabled."""
    if not config.channel_id:
        return
    try:
        channel = await bot.get_chat(config.channel_id)
    except Exception as exc:
        logging.warning("Kanal himoyasi tekshirilmadi: %s", exc)
        return
    if getattr(channel, "has_protected_content", False):
        return

    warning = (
        "⚠️ <b>Канал ҳимояси ўчиқ</b>\n\n"
        "Канал постларини переслать қилиш ва сақлашни чеклаш учун:\n"
        "Канал → Управление каналом → Тип канала → "
        "<b>Запретить копирование</b> созламасини ёқинг."
    )
    for admin_id in config.admin_ids:
        try:
            await bot.send_message(admin_id, warning, parse_mode="HTML")
        except Exception as exc:
            logging.warning("Kanal himoyasi haqida adminga xabar yuborilmadi: %s", exc)


async def send_scheduled_weather(bot: Bot) -> None:
    """Send opted-in users a fresh local forecast every eight hours."""
    while True:
        try:
            cutoff = datetime.utcnow() - timedelta(hours=8)
            async with database.SessionLocal() as session:
                result = await session.execute(
                    select(WeatherSubscription)
                    .where(WeatherSubscription.enabled.is_(True))
                    .where(
                        or_(
                            WeatherSubscription.last_sent_at.is_(None),
                            WeatherSubscription.last_sent_at <= cutoff,
                        )
                    )
                )
                subscriptions = result.scalars().all()
                for subscription in subscriptions:
                    try:
                        lang = await get_user_language(subscription.telegram_id)
                        weather = await fetch_weather(subscription.latitude, subscription.longitude)
                        await bot.send_message(
                            subscription.telegram_id,
                            format_weather(weather, lang),
                            parse_mode="HTML",
                        )
                        subscription.last_sent_at = datetime.utcnow()
                    except Exception as exc:
                        logging.warning("Об-ҳаво хабари юборилмади user=%s: %s", subscription.telegram_id, exc)
                await session.commit()
        except Exception as exc:
            logging.error("Об-ҳаво тарқатувчиси хатоси: %s", exc)
        await asyncio.sleep(5 * 60)


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    database.setup_database(config.database_url)
    await database.init_db()
    await load_persisted_admins()

    bot = Bot(
        token=config.bot_token,
        default=DefaultBotProperties(protect_content=True),
    )
    dp = Dispatcher()
    dp.message.middleware(RateLimitMiddleware())
    dp.callback_query.middleware(RateLimitMiddleware())
    dp.message.middleware(SubscriptionMiddleware())
    dp.callback_query.middleware(SubscriptionMiddleware())
    dp.include_router(router)

    async def on_startup(bot: Bot) -> None:
        asyncio.create_task(auto_expire_trips(bot))
        asyncio.create_task(send_scheduled_weather(bot))
        await warn_if_channel_unprotected(bot)

    dp.startup.register(on_startup)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
