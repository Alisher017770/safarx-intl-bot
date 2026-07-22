from datetime import datetime, timedelta, timezone

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder


UZBEKISTAN_CITIES = [
    "Тошкент",
    "Андижон",
    "Фарғона",
    "Наманган",
    "Самарқанд",
    "Бухоро",
    "Хоразм",
    "Қашқадарё",
    "Сурхондарё",
    "Сирдарё",
    "Жиззах",
    "Навоий",
    "Қорақалпоғистон",
]
RUSSIA_CITIES = [
    "Москва",
    "Санкт-Петербург",
    "Казань",
    "Самара",
    "Уфа",
    "Екатеринбург",
    "Тюмень",
    "Челябинск",
    "Омск",
    "Новосибирск",
    "Волгоград",
    "Краснодар",
]
CITIES = UZBEKISTAN_CITIES + RUSSIA_CITIES
COUNTRY_BUTTONS = {
    "uz": "🇺🇿 ЎЗБЕКИСТОН",
    "ru": "🇷🇺 РОССИЯ",
}
PRICE_OPTIONS = [500000, 750000, 1000000, 1500000, 2000000]
TIME_OPTIONS = [
    "⚡ Шошилинч",
    "🕐 Мижоз вақти",
    "06:00",
    "07:00",
    "08:00",
    "09:00",
    "10:00",
    "11:00",
    "12:00",
    "13:00",
    "14:00",
    "15:00",
    "16:00",
    "17:00",
    "18:00",
    "19:00",
    "20:00",
    "21:00",
    "22:00",
    "23:00",
]
BACK_BUTTON = "⬅️ Орқага"
BACK_BUTTON_RU = "⬅️ Назад"
LANGUAGE_BUTTONS = {"uz": "🌐 Тил", "ru": "🌐 Язык"}
BUTTONS = {
    "uz": {
        "passenger": "🚕 Йўловчиман",
        "parcel": "📦 Почта/Буюм",
        "driver": "🚘 Ҳайдовчиман",
        "my_orders": "📦 Буюртмаларим",
        "profile": "👤 Профил",
        "help": "☎️ Ёрдам",
        "assistant": "🤖 Ёрдамчи",
        "assistant_order": "🚕 Буюртма бериш",
        "assistant_driver": "🚘 Ҳайдовчи бўлиш",
        "assistant_search": "🔍 Ҳайдовчи топиш",
        "assistant_cancel": "❌ Буюртмани бекор қилиш",
        "assistant_location": "📍 Локация юбориш",
        "assistant_channel": "📢 Канал ҳақида",
        "assistant_admin": "☎️ Админ билан боғланиш",
        "weather": "🌤 Об-ҳаво",
        "weather_enable": "📍 Об-ҳавони ёқиш",
        "weather_disable": "🔕 Об-ҳавони ўчириш",
        "add_admin": "➕ Админ қўшиш",
        "analysis": "📊 Анализ",
        "passengers": "👥 Йўловчилар",
        "drivers": "🚘 Ҳайдовчилар",
        "open_orders": "📦 Очиқ буюртмалар",
        "broadcast": "📢 Хабар юбориш",
        "search": "🔍 Қидириш",
        "send_phone": "📞 Телефон рақамни юбориш",
        "send_location": "📍 Локацияни юбориш",
        "today": "Бугун",
        "tomorrow": "Эртага",
        "after_tomorrow": "Индинга",
        "up_to": "сўмгача",
        "any_price": "Фарқи йўқ",
        "yes": "Ҳа",
        "no": "Йўқ",
        "skip_comment": "Изоҳ йўқ",
        "join_channel": "📢 Каналга аъзо бўлиш",
        "check": "✅ Текшириш",
    },
    "ru": {
        "passenger": "🚕 Я пассажир",
        "parcel": "📦 Посылка/Товар",
        "driver": "🚘 Я водитель",
        "my_orders": "📦 Мои заказы",
        "profile": "👤 Профиль",
        "help": "☎️ Помощь",
        "assistant": "🤖 Помощник",
        "assistant_order": "🚕 Оформить заказ",
        "assistant_driver": "🚘 Стать водителем",
        "assistant_search": "🔍 Найти водителя",
        "assistant_cancel": "❌ Отменить заказ",
        "assistant_location": "📍 Отправить локацию",
        "assistant_channel": "📢 О канале",
        "assistant_admin": "☎️ Связаться с админом",
        "weather": "🌤 Погода",
        "weather_enable": "📍 Включить погоду",
        "weather_disable": "🔕 Отключить погоду",
        "add_admin": "➕ Добавить админа",
        "analysis": "📊 Аналитика",
        "passengers": "👥 Пассажиры",
        "drivers": "🚘 Водители",
        "open_orders": "📦 Открытые заказы",
        "broadcast": "📢 Рассылка",
        "search": "🔍 Поиск",
        "send_phone": "📞 Отправить номер",
        "send_location": "📍 Отправить локацию",
        "today": "Сегодня",
        "tomorrow": "Завтра",
        "after_tomorrow": "Послезавтра",
        "up_to": "сум",
        "any_price": "Не важно",
        "yes": "Да",
        "no": "Нет",
        "skip_comment": "Без комментария",
        "join_channel": "📢 Подписаться на канал",
        "check": "✅ Проверить",
    },
}


def tr_button(key: str, lang: str = "uz") -> str:
    return BUTTONS.get(lang, BUTTONS["uz"]).get(key, BUTTONS["uz"][key])


def back_button(lang: str = "uz") -> str:
    return BACK_BUTTON_RU if lang == "ru" else BACK_BUTTON


def with_back(rows: list[list[KeyboardButton]], lang: str = "uz") -> list[list[KeyboardButton]]:
    return rows + [[KeyboardButton(text=back_button(lang))]]


def main_menu(is_admin: bool = False, lang: str = "uz") -> ReplyKeyboardMarkup:
    if is_admin:
        return ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text=tr_button("analysis", lang)), KeyboardButton(text=tr_button("open_orders", lang))],
                [KeyboardButton(text=tr_button("passengers", lang)), KeyboardButton(text=tr_button("drivers", lang))],
                [KeyboardButton(text=tr_button("broadcast", lang)), KeyboardButton(text=tr_button("search", lang))],
                [KeyboardButton(text=tr_button("add_admin", lang))],
                [KeyboardButton(text=LANGUAGE_BUTTONS.get(lang, LANGUAGE_BUTTONS["uz"])), KeyboardButton(text=tr_button("help", lang))],
            ],
            resize_keyboard=True,
        )

    rows = [
        [KeyboardButton(text=tr_button("passenger", lang)), KeyboardButton(text=tr_button("driver", lang))],
        [KeyboardButton(text=tr_button("parcel", lang))],
        [KeyboardButton(text=tr_button("my_orders", lang)), KeyboardButton(text=tr_button("profile", lang))],
        [KeyboardButton(text=tr_button("assistant", lang)), KeyboardButton(text=tr_button("weather", lang))],
        [KeyboardButton(text=LANGUAGE_BUTTONS.get(lang, LANGUAGE_BUTTONS["uz"])), KeyboardButton(text=tr_button("help", lang))],
    ]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def weather_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=with_back(
            [
                [KeyboardButton(text=tr_button("weather_enable", lang), request_location=True)],
                [KeyboardButton(text=tr_button("weather_disable", lang))],
            ],
            lang,
        ),
        resize_keyboard=True,
    )


def assistant_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=with_back(
            [
                [KeyboardButton(text=tr_button("assistant_order", lang)), KeyboardButton(text=tr_button("assistant_driver", lang))],
                [KeyboardButton(text=tr_button("assistant_search", lang)), KeyboardButton(text=tr_button("assistant_cancel", lang))],
                [KeyboardButton(text=tr_button("assistant_location", lang)), KeyboardButton(text=tr_button("assistant_channel", lang))],
                [KeyboardButton(text=tr_button("assistant_admin", lang))],
            ],
            lang,
        ),
        resize_keyboard=True,
    )


def phone_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=with_back([[KeyboardButton(text=tr_button("send_phone", lang), request_contact=True)]], lang),
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def location_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=with_back([[KeyboardButton(text=tr_button("send_location", lang), request_location=True)]], lang),
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def city_country(city: str | None) -> str | None:
    if city in UZBEKISTAN_CITIES:
        return "uz"
    if city in RUSSIA_CITIES:
        return "ru"
    return None


def opposite_country(city: str | None) -> str | None:
    country = city_country(city)
    if country == "uz":
        return "ru"
    if country == "ru":
        return "uz"
    return None


def country_code(text: str | None) -> str | None:
    for code, label in COUNTRY_BUTTONS.items():
        if text == label:
            return code
    return None


def country_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    rows = [[KeyboardButton(text=COUNTRY_BUTTONS["uz"])], [KeyboardButton(text=COUNTRY_BUTTONS["ru"])]]
    return ReplyKeyboardMarkup(keyboard=with_back(rows, lang), resize_keyboard=True, one_time_keyboard=True)


def city_keyboard(lang: str = "uz", country: str | None = None) -> ReplyKeyboardMarkup:
    if country == "uz":
        cities = UZBEKISTAN_CITIES
    elif country == "ru":
        cities = RUSSIA_CITIES
    else:
        cities = CITIES
    rows = [
        [KeyboardButton(text=city) for city in cities[index : index + 2]]
        for index in range(0, len(cities), 2)
    ]
    return ReplyKeyboardMarkup(keyboard=with_back(rows, lang), resize_keyboard=True, one_time_keyboard=True)


def date_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    today = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=5))).date()
    labels = [tr_button("today", lang), tr_button("tomorrow", lang), tr_button("after_tomorrow", lang)]
    rows = []
    for day_index, label in enumerate(labels):
        date_value = today + timedelta(days=day_index)
        rows.append([KeyboardButton(text=f"{label} - {date_value.isoformat()}")])
    rows.append([KeyboardButton(text=(today + timedelta(days=3)).isoformat())])
    return ReplyKeyboardMarkup(keyboard=with_back(rows, lang), resize_keyboard=True, one_time_keyboard=True)


def price_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    rows = []
    for index in range(0, len(PRICE_OPTIONS), 2):
        row = [
            KeyboardButton(text=f"{price:,} сўм".replace(",", " "))
            for price in PRICE_OPTIONS[index : index + 2]
        ]
        rows.append(row)
    return ReplyKeyboardMarkup(keyboard=with_back(rows, lang), resize_keyboard=True, one_time_keyboard=True)


def max_price_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    rows = []
    for index in range(0, len(PRICE_OPTIONS), 2):
        row = [
            KeyboardButton(text=f"{price:,} {tr_button('up_to', lang)}".replace(",", " "))
            for price in PRICE_OPTIONS[index : index + 2]
        ]
        rows.append(row)
    rows.append([KeyboardButton(text=tr_button("any_price", lang))])
    return ReplyKeyboardMarkup(keyboard=with_back(rows, lang), resize_keyboard=True, one_time_keyboard=True)


def passenger_time_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    """Йўловчи учун вақт танлаш — Мижоз вақти йўқ."""
    urgent = "⚡ Срочно" if lang == "ru" else "⚡ Шошилинч"
    times = [urgent, "06:00", "07:00", "08:00", "09:00", "10:00",
             "11:00", "12:00", "13:00", "14:00", "15:00", "16:00",
             "17:00", "18:00", "19:00", "20:00", "21:00", "22:00", "23:00"]
    rows = []
    for i in range(0, len(times), 3):
        rows.append([KeyboardButton(text=t) for t in times[i:i+3]])
    return ReplyKeyboardMarkup(keyboard=with_back(rows, lang), resize_keyboard=True, one_time_keyboard=True)


def time_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    times = TIME_OPTIONS.copy()
    if lang == "ru":
        times[0] = "⚡ Срочно"
        times[1] = "🕐 Время клиента"
    rows = []
    for index in range(0, len(times), 3):
        rows.append([KeyboardButton(text=time) for time in times[index : index + 3]])
    return ReplyKeyboardMarkup(keyboard=with_back(rows, lang), resize_keyboard=True, one_time_keyboard=True)


def yes_no_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=with_back([[KeyboardButton(text=tr_button("yes", lang)), KeyboardButton(text=tr_button("no", lang))]], lang),
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def skip_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=with_back([[KeyboardButton(text=tr_button("skip_comment", lang))]], lang),
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def language_keyboard():
    builder = InlineKeyboardBuilder()
    builder.button(text="🇺🇿 Ўзбекча", callback_data="lang:uz")
    builder.button(text="🇷🇺 Русский", callback_data="lang:ru")
    builder.adjust(2)
    return builder.as_markup()


def admin_driver_keyboard(driver_id: int):
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Тасдиқлаш", callback_data=f"driver:approve:{driver_id}")
    builder.button(text="❌ Рад этиш", callback_data=f"driver:reject:{driver_id}")
    builder.adjust(2)
    return builder.as_markup()


def admin_driver_manage_keyboard(driver_id: int, status: str):
    builder = InlineKeyboardBuilder()
    if status == "pending":
        builder.button(text="✅ Тасдиқлаш", callback_data=f"driver:approve:{driver_id}")
        builder.button(text="❌ Рад этиш", callback_data=f"driver:reject:{driver_id}")
    elif status == "active":
        builder.button(text="🚫 Блоклаш", callback_data=f"driver:block:{driver_id}")
    elif status == "blocked":
        builder.button(text="✅ Блокдан чиқариш", callback_data=f"driver:unblock:{driver_id}")
    builder.adjust(2 if status == "pending" else 1)
    return builder.as_markup()


def broadcast_target_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    if lang == "ru":
        rows = [
            [KeyboardButton(text="Всем")],
            [KeyboardButton(text="Пассажирам")],
            [KeyboardButton(text="Водителям")],
        ]
    else:
        rows = [
            [KeyboardButton(text="Ҳаммага")],
            [KeyboardButton(text="Йўловчиларга")],
            [KeyboardButton(text="Ҳайдовчиларга")],
        ]
    return ReplyKeyboardMarkup(keyboard=with_back(rows, lang), resize_keyboard=True, one_time_keyboard=True)


def order_keyboard(order_id: int, lang: str = "uz"):
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Қабул қилиш" if lang == "uz" else "✅ Принять", callback_data=f"order:accept:{order_id}")
    builder.button(text="↪️ Ўтказиб юбориш" if lang == "uz" else "↪️ Пропустить", callback_data=f"order:skip:{order_id}")
    builder.adjust(2)
    return builder.as_markup()


def trip_select_keyboard(trip_id: int, lang: str = "uz"):
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Танлаш" if lang == "uz" else "✅ Выбрать", callback_data=f"trip:select:{trip_id}")
    return builder.as_markup()


def channel_trip_keyboard(trip_id: int, bot_username: str):
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🚕 Ботда танлаш",
        url=f"https://t.me/{bot_username}?start=trip_{trip_id}",
    )
    return builder.as_markup()


def channel_order_keyboard(order_id: int, bot_username: str):
    builder = InlineKeyboardBuilder()
    builder.button(
        text="🚕 Қабул қилиш",
        url=f"https://t.me/{bot_username}?start=order_{order_id}",
    )
    return builder.as_markup()


def driver_services_keyboard() -> ReplyKeyboardMarkup:
    """Ҳайдовчи ўзига хос хизматларини белгилаш тугмалари."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🚗 Оддий"), KeyboardButton(text="🚪 Олди-бош хизмати")],
        ],
        resize_keyboard=True,
    )


def order_type_keyboard(lang: str = "uz") -> ReplyKeyboardMarkup:
    """Йўловчи буюртма тури: йўловчи ёки почта."""
    if lang == "uz":
        return ReplyKeyboardMarkup(
            keyboard=with_back([
                [KeyboardButton(text="🧍 Йўловчи"), KeyboardButton(text="📦 Почта/буюм юбориш")],
            ], lang),
            resize_keyboard=True,
        )
    return ReplyKeyboardMarkup(
        keyboard=with_back([
            [KeyboardButton(text="🧍 Пассажир"), KeyboardButton(text="📦 Отправить посылку")],
        ], lang),
        resize_keyboard=True,
    )


def subscribe_keyboard(channel_id: str, resume: str | None = None):
    channel_url = f"https://t.me/{channel_id.lstrip('@')}" if channel_id.startswith("@") else "https://t.me/SafarX_0"
    builder = InlineKeyboardBuilder()
    builder.button(text="📢 Каналга аъзо бўлиш", url=channel_url)
    callback_data = f"check_sub:{resume}" if resume else "check_sub"
    builder.button(text="✅ Текшириш", callback_data=callback_data)
    builder.adjust(1)
    return builder.as_markup()


def admin_contacts_keyboard(admin_ids: list[int], lang: str = "uz"):
    builder = InlineKeyboardBuilder()
    label = "Админ" if lang == "uz" else "Админ"
    for index, admin_id in enumerate(admin_ids, start=1):
        builder.button(text=f"{label} {index}", url=f"tg://user?id={admin_id}")
    builder.adjust(1)
    return builder.as_markup()


def accepted_order_keyboard(order_id: int, passenger_telegram_id: int, lang: str = "uz"):
    builder = InlineKeyboardBuilder()
    builder.button(text="👤 Клиент личкаси" if lang == "uz" else "👤 Профиль клиента", url=f"tg://user?id={passenger_telegram_id}")
    builder.button(text="✅ Сафарни якунлаш" if lang == "uz" else "✅ Завершить поездку", callback_data=f"order:finish:{order_id}")
    builder.button(text="❌ Буюртмани бекор қилиш" if lang == "uz" else "❌ Отменить заказ", callback_data=f"order:cancel:{order_id}")
    builder.adjust(1)
    return builder.as_markup()


def completion_confirmation_keyboard(order_id: int, lang: str = "uz"):
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Ҳа, сафар якунланди" if lang == "uz" else "✅ Да, поездка завершена",
        callback_data=f"complete:confirm:{order_id}",
    )
    builder.button(
        text="⚠️ Муаммо / шикоят" if lang == "uz" else "⚠️ Проблема / жалоба",
        callback_data=f"complete:complaint:{order_id}",
    )
    builder.adjust(1)
    return builder.as_markup()


def rating_keyboard(order_id: int):
    builder = InlineKeyboardBuilder()
    for stars in range(1, 6):
        builder.button(text=f"{stars} ⭐", callback_data=f"rating:{stars}:{order_id}")
    builder.button(text="⚠️ Шикоят / Жалоба", callback_data=f"complete:complaint:{order_id}")
    builder.adjust(5, 1)
    return builder.as_markup()


def complaint_reason_keyboard(order_id: int, lang: str = "uz"):
    reasons = (
        [("Ҳайдовчи келмади", "no_show"), ("Муомала ёмон", "behavior"), ("Хавфли ҳайдаш", "unsafe"), ("Нарх муаммоси", "price"), ("Бошқа", "other")]
        if lang == "uz" else
        [("Водитель не приехал", "no_show"), ("Грубое отношение", "behavior"), ("Опасное вождение", "unsafe"), ("Проблема с ценой", "price"), ("Другое", "other")]
    )
    builder = InlineKeyboardBuilder()
    for label, code in reasons:
        builder.button(text=label, callback_data=f"complaint_reason:{code}:{order_id}")
    builder.adjust(1)
    return builder.as_markup()


def passenger_order_keyboard(order_id: int, lang: str = "uz"):
    builder = InlineKeyboardBuilder()
    builder.button(
        text="❌ Буюртмани бекор қилиш" if lang == "uz" else "❌ Отменить заказ",
        callback_data=f"passenger_order:cancel:{order_id}",
    )
    return builder.as_markup()


def admin_order_keyboard(order_id: int, passenger_telegram_id: int, lang: str = "uz"):
    builder = InlineKeyboardBuilder()
    builder.button(
        text="👤 Йўловчи" if lang == "uz" else "👤 Пассажир",
        url=f"tg://user?id={passenger_telegram_id}",
    )
    builder.button(
        text="❌ Буюртмани ёпиш" if lang == "uz" else "❌ Закрыть заказ",
        callback_data=f"admin_order:cancel:{order_id}",
    )
    builder.adjust(1)
    return builder.as_markup()


def admin_analysis_keyboard(lang: str = "uz"):
    builder = InlineKeyboardBuilder()
    if lang == "ru":
        buttons = [
            ("📈 Общая", "summary"),
            ("🚕 Водители", "drivers"),
            ("🧍 Пассажиры", "passengers"),
            ("⭐ Рейтинг/жалобы", "ratings"),
            ("❌ Закрыть", "close"),
        ]
    else:
        buttons = [
            ("📈 Умумий", "summary"),
            ("🚕 Ҳайдовчилар", "drivers"),
            ("🧍 Йўловчилар", "passengers"),
            ("⭐ Рейтинг/Шикоят", "ratings"),
            ("❌ Ёпиш", "close"),
        ]
    for label, section in buttons:
        builder.button(text=label, callback_data=f"admin_analysis:{section}")
    builder.adjust(2, 2, 1)
    return builder.as_markup()
