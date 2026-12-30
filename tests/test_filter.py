import bot.control as control
import bot.monitor as mon
from bot.damage import BAD, DEFAULT_ALLOWED, PROBLEMS, REASON_KEYS, blocked, inspect_damage
from bot.db import Store
from bot.models import reject_reason


def test_every_rejection_reason_has_a_key():
    assert all(r in REASON_KEYS for _, r in BAD if r != "__icloud__")
    assert set(REASON_KEYS.values()) <= PROBLEMS and DEFAULT_ALLOWED <= PROBLEMS
    assert PROBLEMS == set(REASON_KEYS.values()) | {"screen", "back", "unclear", "repair", "other"}


def test_default_filter_keeps_current_behaviour():
    assert not inspect_damage("Не работает Face ID, экран целый").accepted
    ok = inspect_damage("Разбит экран, всё работает, Face ID работает, iCloud чистый")
    assert ok.accepted and ok.damage == ("разбит экран/стекло",)


def test_allowed_defect_passes_with_warning_and_disallowed_screen_rejects():
    allowed = DEFAULT_ALLOWED | {"faceid"}
    dmg = inspect_damage("Не работает Face ID, в остальном всё отлично", "Хорошее", "warn", allowed)
    assert dmg.accepted and "не работает Face ID" in dmg.damage
    assert any("поломка: не работает Face ID" in w for w in dmg.warnings)
    no_screen = frozenset({"back", "unclear"})
    assert not inspect_damage("Разбит экран, всё работает", "Хорошее", "warn", no_screen).accepted
    assert inspect_damage("Утопленник, не включается", "", "warn", DEFAULT_ALLOWED | {"water"}).reason == \
        "не включается/плата"


def test_reject_reasons_follow_switches():
    reason = reject_reason("iPhone 13, 128 ГБ", "залочен под оператора")
    assert reason == "лочка/R-SIM" and blocked(reason) and not blocked(reason, DEFAULT_ALLOWED | {"lock"})
    assert not blocked(None) and blocked("что-то новое", PROBLEMS)


def test_old_admin_damage_filter_is_dropped_at_start(tmp_path):
    path = tmp_path / "t.sqlite"
    store = Store(path)
    store.set_state("allowed_defects", "faceid,water")
    store.set_state("paused", "1")
    store.db.close()
    for _ in range(2):
        store = Store(path)
        assert store.get_state("allowed_defects") is None and store.get_state("paused") == "1"
        store.db.close()
    assert not hasattr(mon.Monitor, "allowed") and not hasattr(Store, "allowed_defects")
    assert not hasattr(control, "cb_filter") and "/filter" not in control.debug_help(True)


def test_allowed_module_with_several_phrasings_is_not_caught_as_other_fault():
    allowed = DEFAULT_ALLOWED | {"module"}
    dmg = inspect_damage("Не работает камера, камера сломана, остальное отлично", "Хорошее", "warn", allowed)
    assert dmg.accepted and {REASON_KEYS[d] for d in dmg.damage} == {"module"}
