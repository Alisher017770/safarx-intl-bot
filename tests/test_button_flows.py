import ast
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("ADMIN_IDS", "7074563321,8654583177")
os.environ.setdefault("CHANNEL_ID", "@SafarX_Intl")

import main
from keyboards import (
    accepted_order_keyboard,
    admin_analysis_keyboard,
    admin_driver_keyboard,
    admin_driver_manage_keyboard,
    admin_order_keyboard,
    assistant_keyboard,
    complaint_reason_keyboard,
    completion_confirmation_keyboard,
    date_keyboard,
    main_menu,
    max_price_keyboard,
    order_keyboard,
    order_type_keyboard,
    passenger_order_keyboard,
    rating_keyboard,
    subscribe_keyboard,
    trip_select_keyboard,
    weather_keyboard,
    yes_no_keyboard,
)


class FakeState:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.state = None

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **values):
        self.data.update(values)

    async def set_state(self, state):
        self.state = state

    async def get_state(self):
        return self.state.state if hasattr(self.state, "state") else self.state


def keyboard_texts(markup):
    return [button.text for row in markup.keyboard for button in row]


def global_text_handlers():
    source = Path(main.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    labels = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            for part in ast.walk(decorator):
                if isinstance(part, ast.Compare) and len(part.comparators) == 1:
                    value = part.comparators[0]
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        labels.add(value.value)
                if (
                    isinstance(part, ast.Call)
                    and isinstance(part.func, ast.Attribute)
                    and part.func.attr == "in_"
                    and part.args
                    and isinstance(part.args[0], (ast.Set, ast.List, ast.Tuple))
                ):
                    for item in part.args[0].elts:
                        if isinstance(item, ast.Constant) and isinstance(item.value, str):
                            labels.add(item.value)
    return labels


def callback_handlers():
    source = Path(main.__file__).read_text(encoding="utf-8")
    exact = set()
    prefixes = set()
    for match in __import__("re").finditer(
        r'@router\.callback_query\(F\.data\s*(==|\.startswith\()\s*"([^"]+)"',
        source,
    ):
        if match.group(1) == "==":
            exact.add(match.group(2))
        else:
            prefixes.add(match.group(2))
    return exact, prefixes


def inline_callback_data(markup):
    return [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
        if button.callback_data
    ]


class ButtonFlowTests(unittest.IsolatedAsyncioTestCase):
    def test_international_price_keyboard_has_three_expected_options(self):
        labels = keyboard_texts(max_price_keyboard("uz"))
        self.assertIn("1 500 000 сўмгача", labels)
        self.assertIn("1 750 000 сўмгача", labels)
        self.assertIn("2 000 000 сўмгача", labels)
        self.assertEqual(3, sum("сўмгача" in label for label in labels))

    async def test_parcel_weight_calculates_fixed_ruble_price(self):
        state = FakeState({"lang": "uz", "order_type": "parcel"})
        message = SimpleNamespace(
            text="2,5 кг",
            from_user=SimpleNamespace(id=1),
            answer=AsyncMock(),
        )
        with patch.object(main, "get_user_language", new=AsyncMock(return_value="uz")):
            await main.passenger_parcel_weight(message, state)
        self.assertEqual(2.5, state.data["parcel_weight_kg"])
        self.assertEqual(500, state.data["parcel_price_rub"])
        self.assertEqual(main.PassengerOrder.roof_luggage, state.state)
        self.assertIn("500 рубль", message.answer.await_args.args[0])

    def test_parcel_card_shows_weight_instead_of_passenger_price(self):
        order = SimpleNamespace(
            id=10,
            order_type="parcel",
            parcel_weight_kg=3.0,
            parcel_price_rub=600,
            passengers_count=0,
            has_female_passenger=False,
            from_city="Андижон",
            to_city="Москва",
            date="2026-07-30",
            time=main.NEGOTIABLE_TIME,
            price_per_person=None,
            roof_luggage="Йўқ",
            comment=None,
        )
        text = main.format_order_for_channel(order)
        self.assertIn("3 кг", text)
        self.assertIn("600 рубль", text)
        self.assertNotIn("Макс нарх", text)
        self.assertNotIn("Йўловчи сони", text)

    def test_all_visible_menu_buttons_have_handlers(self):
        handled = global_text_handlers()
        for language in ("uz", "ru"):
            for admin in (False, True):
                for label in keyboard_texts(main_menu(admin, language)):
                    self.assertIn(label, handled, label)
            for label in keyboard_texts(main.driver_menu(language)):
                self.assertIn(label, handled, label)

    def test_date_buttons_parse_to_iso_dates(self):
        for language in ("uz", "ru"):
            labels = keyboard_texts(date_keyboard(language))[:-1]
            for label in labels:
                parsed = main.parse_date_choice(label)
                self.assertIsNotNone(parsed, label)
                self.assertEqual(10, len(parsed))

    async def test_every_max_price_button_is_accepted(self):
        prices = keyboard_texts(max_price_keyboard("uz"))[:-2]
        with patch.object(main, "get_user_language", new=AsyncMock(return_value="uz")):
            for label in prices:
                state = FakeState({"lang": "uz"})
                message = SimpleNamespace(
                    text=label,
                    from_user=SimpleNamespace(id=1),
                    answer=AsyncMock(),
                )
                await main.passenger_max_price(message, state)
                self.assertEqual(main.clean_int(label), state.data.get("max_price"), label)
                self.assertEqual(main.PassengerOrder.comment, state.state, label)

    async def test_every_order_type_button_is_accepted(self):
        with patch.object(main, "get_user_language", new=AsyncMock(return_value="uz")):
            for language in ("uz", "ru"):
                labels = keyboard_texts(order_type_keyboard(language))[:-1]
                for label in labels:
                    state = FakeState({"lang": language})
                    message = SimpleNamespace(
                        text=label,
                        from_user=SimpleNamespace(id=1),
                        answer=AsyncMock(),
                    )
                    await main.passenger_order_type(message, state)
                    self.assertEqual(main.PassengerOrder.from_country, state.state, label)

    def test_all_inline_callbacks_have_handlers(self):
        exact, prefixes = callback_handlers()
        markups = [
            admin_driver_keyboard(1),
            admin_driver_manage_keyboard(1, "pending"),
            admin_driver_manage_keyboard(1, "active"),
            admin_driver_manage_keyboard(1, "blocked"),
            order_keyboard(1),
            trip_select_keyboard(1),
            subscribe_keyboard("@SafarX_Intl"),
            accepted_order_keyboard(1, 2),
            completion_confirmation_keyboard(1),
            rating_keyboard(1),
            complaint_reason_keyboard(1),
            passenger_order_keyboard(1),
            admin_order_keyboard(1, 2),
            admin_analysis_keyboard(),
        ]
        for markup in markups:
            for callback_data in inline_callback_data(markup):
                self.assertTrue(
                    callback_data in exact
                    or any(callback_data.startswith(prefix) for prefix in prefixes),
                    callback_data,
                )

    def test_subscription_keyboard_preserves_deep_link(self):
        callbacks = inline_callback_data(subscribe_keyboard("@SafarX_Intl", "trip_42"))
        self.assertIn("check_sub:trip_42", callbacks)

    def test_input_validation_helpers(self):
        self.assertEqual("+998901234567", main.normalize_phone("+998 90 123-45-67"))
        self.assertIsNone(main.normalize_phone("123"))
        self.assertEqual("08:30", main.normalize_time_choice("08:30"))
        self.assertIsNone(main.normalize_time_choice("29:75"))
        self.assertEqual("Андижон", main.valid_text("Андижон", 2, 30))
        self.assertIsNone(main.valid_text("A", 2, 30))

    async def test_back_button_returns_only_one_step(self):
        state = FakeState({"lang": "uz"})
        state.state = main.PassengerOrder.max_price
        message = SimpleNamespace(
            text=main.BACK_BUTTON,
            from_user=SimpleNamespace(id=1),
            answer=AsyncMock(),
        )
        await main.back_one_step(message, state)
        self.assertEqual(main.PassengerOrder.roof_luggage, state.state)
        message.answer.assert_awaited_once()

    async def test_rate_limit_blocks_burst_after_twelve_events(self):
        middleware = main.RateLimitMiddleware()
        handler = AsyncMock(return_value=None)
        event = SimpleNamespace(from_user=SimpleNamespace(id=123))
        for _ in range(13):
            await middleware(handler, event, {})
        self.assertEqual(12, handler.await_count)

    def test_order_type_and_yes_no_buttons_are_localized(self):
        self.assertIn("⬅️ Орқага", keyboard_texts(order_type_keyboard("uz")))
        self.assertIn("⬅️ Назад", keyboard_texts(order_type_keyboard("ru")))
        self.assertEqual(["Да", "Нет", "⬅️ Назад"], keyboard_texts(yes_no_keyboard("ru")))

    def test_free_assistant_is_visible_and_answers_every_topic(self):
        for language, assistant_label in (("uz", "🤖 Ёрдамчи"), ("ru", "🤖 Помощник")):
            self.assertIn(assistant_label, keyboard_texts(main_menu(False, language)))
            self.assertNotIn(assistant_label, keyboard_texts(main_menu(True, language)))
            self.assertIn(
                "➕ Админ қўшиш" if language == "uz" else "➕ Добавить админа",
                keyboard_texts(main_menu(True, language)),
            )
            topics = keyboard_texts(assistant_keyboard(language))[:-1]
            self.assertEqual(7, len(topics))
            for topic in topics:
                answer, _show_admin = main.assistant_answer(topic, language)
                self.assertNotIn("тушунмадим", answer.casefold(), topic)
                self.assertNotIn("не понял", answer.casefold(), topic)

    def test_weather_menu_requests_location_and_formats_forecast(self):
        button = weather_keyboard("uz").keyboard[0][0]
        self.assertTrue(button.request_location)
        text = main.format_weather(
            {
                "current": {
                    "temperature_2m": 27,
                    "apparent_temperature": 29,
                    "relative_humidity_2m": 41,
                    "weather_code": 0,
                    "wind_speed_10m": 12,
                },
                "daily": {
                    "temperature_2m_max": [33],
                    "temperature_2m_min": [21],
                    "precipitation_probability_max": [5],
                },
            },
            "uz",
        )
        self.assertIn("27 °C", text)
        self.assertIn("Очиқ", text)
        self.assertIn("Open-Meteo", text)

    def test_free_assistant_does_not_route_unknown_question_to_admin(self):
        answer, show_admin = main.assistant_answer("mutlaqo noma'lum savol", "uz")
        self.assertFalse(show_admin)
        self.assertIn("аниқ жавоб", answer.casefold())

    def test_free_assistant_understands_common_written_questions(self):
        questions = {
            "botni qande ishlataman": "1.",
            "pochta jo'natmoqchiman": "📦",
            "bu bepulmi yoki pulmi": "💰",
            "buyurtmam holati qanaqa": "👤",
            "tilni ruscha qilaman": "🌐",
            "xavfsizmi ishonchlimi": "🛡",
        }
        for question, expected in questions.items():
            answer, show_admin = main.assistant_answer(question, "uz")
            self.assertFalse(show_admin, question)
            self.assertIn(expected, answer, question)

        _answer, show_admin = main.assistant_answer("admin bilan gaplashaman", "uz")
        self.assertTrue(show_admin)

    def test_assistant_answers_include_relevant_action_buttons(self):
        expected_actions = {
            "🚕 Буюртма бериш": "🚕 Йўловчиман",
            "🚘 Ҳайдовчи бўлиш": "🚘 Ҳайдовчиман",
            "🔍 Ҳайдовчи топиш": "🚕 Йўловчиман",
            "❌ Буюртмани бекор қилиш": "📦 Буюртмаларим",
            "📍 Локация юбориш": "🚕 Йўловчиман",
        }
        for question, expected_button in expected_actions.items():
            answer, _show_admin = main.assistant_answer(question, "uz")
            markup = main.assistant_reply_markup(answer, "uz")
            self.assertIn(expected_button, keyboard_texts(markup), question)

        parcel_answer, _ = main.assistant_answer("pochta jo'natmoqchiman", "uz")
        self.assertIn("📦 Почта/Буюм", keyboard_texts(main.assistant_reply_markup(parcel_answer, "uz")))

        for question in ("kanal haqida", "tilni o'zgartirish", "admin kerak"):
            answer, _show_admin = main.assistant_answer(question, "uz")
            markup = main.assistant_reply_markup(answer, "uz")
            self.assertTrue(markup.inline_keyboard, question)

    async def test_assistant_action_starts_parcel_flow(self):
        state = FakeState({"lang": "uz"})
        message = SimpleNamespace(
            text="📦 Почта/Буюм",
            from_user=SimpleNamespace(id=1),
            answer=AsyncMock(),
        )
        with patch.object(main, "parcel_start", new=AsyncMock()) as parcel_start:
            await main.assistant_question(message, state)
            parcel_start.assert_awaited_once_with(message, state)

    async def test_passenger_route_skips_district_steps(self):
        with patch.object(main, "get_user_language", new=AsyncMock(return_value="uz")):
            state = FakeState({"lang": "uz", "from_country": "uz"})
            message = SimpleNamespace(
                text="Андижон",
                from_user=SimpleNamespace(id=1),
                answer=AsyncMock(),
            )
            await main.passenger_from_city(message, state)
            self.assertEqual("Андижон", state.data["from_city"])
            self.assertEqual(main.PassengerOrder.to_city, state.state)

            message.text = "Москва"
            await main.passenger_to_city(message, state)
            self.assertEqual("Москва", state.data["to_city"])
            self.assertEqual(main.PassengerOrder.location, state.state)

    async def test_passenger_order_skips_time_step(self):
        date_label = keyboard_texts(date_keyboard("uz"))[0]
        state = FakeState({"lang": "uz", "order_type": "passenger"})
        message = SimpleNamespace(
            text=date_label,
            from_user=SimpleNamespace(id=1),
            answer=AsyncMock(),
        )
        with patch.object(main, "get_user_language", new=AsyncMock(return_value="uz")):
            await main.passenger_date(message, state)
        self.assertEqual(main.NEGOTIABLE_TIME, state.data["time"])
        self.assertEqual(main.PassengerOrder.passengers_count, state.state)
        self.assertIn("Нечта йўловчи", message.answer.await_args.args[0])

    async def test_selected_trip_uses_prefilled_time_without_asking_again(self):
        state = FakeState({
            "lang": "uz",
            "prefill_trip_id": 9,
            "time": "08:30",
        })
        message = SimpleNamespace(
            location=SimpleNamespace(latitude=41.3, longitude=69.2),
            from_user=SimpleNamespace(id=1),
            answer=AsyncMock(),
        )
        with patch.object(main, "get_user_language", new=AsyncMock(return_value="uz")):
            await main.passenger_location(message, state)
        self.assertEqual("08:30", state.data["time"])
        self.assertEqual(main.PassengerOrder.passengers_count, state.state)

    def test_negotiable_time_matches_all_driver_times(self):
        self.assertEqual("true", str(main.time_match_condition(main.NEGOTIABLE_TIME)))
        self.assertEqual(
            "Ҳайдовчи билан келишилади",
            main.order_time_label(main.NEGOTIABLE_TIME),
        )

    async def test_driver_route_skips_district_steps(self):
        with patch.object(main, "get_user_language", new=AsyncMock(return_value="uz")):
            state = FakeState({"lang": "uz", "from_country": "uz"})
            message = SimpleNamespace(
                text="Андижон",
                from_user=SimpleNamespace(id=1),
                answer=AsyncMock(),
            )
            await main.trip_from_city(message, state)
            self.assertEqual("Андижон", state.data["from_city"])
            self.assertEqual(main.DriverTripCreate.to_city, state.state)

            message.text = "Москва"
            await main.trip_to_city(message, state)
            self.assertEqual("Москва", state.data["to_city"])
            self.assertEqual(main.DriverTripCreate.date, state.state)


if __name__ == "__main__":
    unittest.main()
