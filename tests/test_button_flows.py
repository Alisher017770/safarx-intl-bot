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

    def test_order_type_and_yes_no_buttons_are_localized(self):
        self.assertIn("⬅️ Орқага", keyboard_texts(order_type_keyboard("uz")))
        self.assertIn("⬅️ Назад", keyboard_texts(order_type_keyboard("ru")))
        self.assertEqual(["Да", "Нет", "⬅️ Назад"], keyboard_texts(yes_no_keyboard("ru")))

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
