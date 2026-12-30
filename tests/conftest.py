import os

import pytest

os.environ["BOT_SKIP_DOTENV"] = "1"


def pytest_configure(config):
    config.addinivalue_line("markers", "asks_consent: склад, оплата и поддержка требуют согласия")


@pytest.fixture(autouse=True)
def _consent_given(request, monkeypatch):
    if "asks_consent" not in request.keywords:
        from bot.users import Users
        monkeypatch.setattr(Users, "consented", lambda self, uid: True)


@pytest.fixture(autouse=True)
def _test_settings(monkeypatch):
    from bot import admin_groups, adminapi, support
    from bot.config import settings
    adminapi.exports.clear()
    admin_groups.mailing.clear()
    monkeypatch.setattr(settings, "group_chat_id", -1001234567890)
    monkeypatch.setattr(settings, "ai_provider", "none")
    for state in (support.sending, support.photo_cache, support.photo_jobs, support.staff_sent):
        state.clear()
    support.staff_held[0], support.staff_summary[0] = 0, None
