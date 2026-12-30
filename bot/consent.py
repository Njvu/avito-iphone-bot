import re
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from bot.config import settings

FOLDER = Path(__file__).parent.parent / "webapp" / "legal"
PREFIX = "cs:"
REFERRAL_PARAM = re.compile(r"ref_([0-9]{1,15})")
PENDING_KEEP = 10_000
VERSION = "2026-11-19"
ERASED = ("профиль, поиски и настройки, склад, обращения в поддержку, подписка, служебные сообщения бота; "
          "платежи, возвраты, история подписки и промокоды отвязаны от вас")
KEPT = ("Суммы и даты платежей остаются в учёте доходов без привязки к вам. По номеру Telegram остаются только отметки "
        "об удалении данных, использованном пробном периоде и промокодах, блокировка (если была) и записи журнала "
        "безопасности без IP и подробностей — до 180 дней.")
KINDS = {"pd": "Принимаю согласие с политикой обработки персональных данных"}
NEEDED = "Чтобы продолжить, примите документы"
PAY_IN_APP = "Чтобы оплатить, откройте приложение и примите документы"
START_NEW = ("✅ Привет! Это iPhone Finder — инструмент для тех, кто занимается перепродажей iPhone и хочет первым "
             "находить выгодные предложения на Авито.\n\n"
             "⏱ Новые объявления приходят в Telegram практически сразу после публикации. Больше не нужно "
             "часами обновлять Авито и искать вручную.\n\n"
             "🔍 Настрой поиск под себя: только объявления ниже рынка или собственные цены для каждой модели "
             "и объёма памяти.\n\n"
             "🔒 Магазины и ненужные объявления можно скрыть одним нажатием.\n\n"
             "🎁 Первый день — абсолютно бесплатно!\n\n"
             "🚨 Не упускай выгодные предложения, пока их забирают другие. Запусти iPhone Finder прямо сейчас "
             "и начни находить их раньше конкурентов.\n\n"
             "📱 Нажимай кнопку ниже — настройка займёт всего пару секунд. Поехали!")
START_IMAGE = "start"
DONE_IN_APP = "Согласия принимаются в приложении. Откройте его кнопкой «Открыть приложение»."
pending_referrers: dict[int, int] = {}


def hold_referrer(uid: int, referrer: int) -> None:
    if len(pending_referrers) >= PENDING_KEEP and uid not in pending_referrers:
        pending_referrers.pop(next(iter(pending_referrers)))
    pending_referrers[uid] = referrer


def referrer_in(param: str | None) -> int | None:
    match = REFERRAL_PARAM.fullmatch(param or "")
    return int(match.group(1)) if match else None


@dataclass(frozen=True)
class Doc:
    file: str
    title: str
    path: str

    @property
    def location(self) -> Path:
        return FOLDER / self.file

    @property
    def filename(self) -> str:
        return f"{self.title}.pdf"


DOCS = (Doc("policy.pdf", "Политика обработки персональных данных", "/privacy"),
        Doc("consent.pdf", "Согласие на обработку персональных данных", "/consent"))
OFERTA = Doc("oferta.pdf", "Публичная оферта", "/oferta")
PAGES = {doc.path: doc for doc in (*DOCS, OFERTA)}


def deletion_act(at: datetime, basis: str) -> str:
    operator = ", ".join(part for part in (settings.seller_name, f"ИНН {settings.seller_inn}" if settings.seller_inn else "") if part)
    return "\n".join(["Акт об уничтожении персональных данных", "",
                      f"Дата: {at:%d.%m.%Y}",
                      f"Оператор: {operator}" if operator else "Оператор: не указан",
                      f"Основание: {basis}",
                      f"Удалено: {ERASED}.",
                      "Способ: удаление из базы.", "", KEPT])


def site() -> str:
    parts = urlsplit(settings.webapp_url or "")
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""


def links(docs: tuple[Doc, ...] | None = None) -> list[tuple[str, str]]:
    base = site()
    return [(doc.title, f"{base}{doc.path}") for doc in (DOCS if docs is None else docs)] if base else []
