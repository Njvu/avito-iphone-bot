import time

import pytest

from bot.damage import confirmed, flag_confirmed, inspect_damage, prepared

BASE = "Продаю iPhone 13, состояние хорошее, всё работает, батарея 88%. "


@pytest.mark.parametrize("word", ["чехол", "экран", "стекло", "кабель", "коробка", "блок", "разбит"])
def test_long_glued_text_is_checked_instantly(word):
    text = BASE + word + "а1_" * 2500
    started = time.perf_counter()
    inspect_damage(text, "Хорошее")
    confirmed(text)
    flag_confirmed("поломка экрана", text)
    assert time.perf_counter() - started < 1.0


def test_words_longer_than_forty_letters_are_cut_and_text_is_capped():
    assert prepared("экран" + "ж" * 100) == "экран" + "ж" * 35
    assert len(prepared("слово " * 10000)) <= 20000


@pytest.mark.parametrize("text, accepted", [
    ("Экран разбит, остальное работает", False),
    ("Защитное стекло немного треснуло, экран целый", True),
    ("Кабель не оригинал, телефон идеал", True),
    ("Корпус чуть поцарапан, крышка треснула", None),
])
def test_damage_rules_still_work(text, accepted):
    result = inspect_damage(text, "Хорошее", "warn", frozenset())
    if accepted is not None:
        assert result.accepted is accepted
