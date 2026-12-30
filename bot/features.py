from bot import rights

TABS = {"searches": "Поиски", "market": "Рынок", "stock": "Склад", "subscription": "Подписка", "support": "Поддержка"}
ADMIN = {"people": "Люди", "export": "Выгрузить в Excel", "pause": "Пауза поиска", "access": "Доступ", "groups": "Рассылка",
         "helpdesk": "Поддержка в админке", "ops": "Состояние и отладка", "search": "Поиск и цены", "lab": "Эксперименты"}
FEATURES = {**TABS, **ADMIN}
PATHS = (("/api/searches", "searches"), ("/api/market", "market"), ("/api/stock", "stock"), ("/api/deals", "stock"),
         ("/api/trial", "subscription"), ("/api/promo", "subscription"), ("/api/invoice", "subscription"), ("/api/payment", "subscription"),
         ("/api/support", "support"),
         ("/api/admin/people", "people"), ("/api/admin/export", "export"), ("/api/admin/pause", "pause"), ("/api/admin/ops/pause", "pause"),
         ("/api/admin/ops/resume", "pause"), ("/api/admin/access", "access"),
         ("/api/admin/groups", "groups"), ("/api/admin/support", "helpdesk"), ("/api/admin/ops", "ops"), ("/api/admin/search", "search"),
         ("/api/admin/lab", "lab"))
COMMANDS = {
    "people": ("users", "user"), "export": ("export",), "pause": ("pause", "resume"),
    "access": ("add_tester", "remove_tester", "testers", "convert_testers", "admins", "add_admin", "remove_admin", "nope"),
    "groups": ("say_admins", "status_here", "status_off"),
    "ops": ("status", "speed", "log", "logfile", "errors", "rotate", "ip", "screen", "browser", "browser2", "emu", "restart", "debug"),
    "search": ("why", "check", "avito_models", "list", "add", "remove", "market", "stats", "repair", "prices", "block", "unblock"),
    "lab": ("race", "compare_city", "scan", "probe"),
}
CALLBACKS = {"people": ("ua:", "fq:"), "ops": ("rs:", "mt:", "cap:", "st"), "search": ("mk:", "tg:")}
BUTTONS = {"pause": ("⏸ Пауза", "▶️ Запуск"), "ops": ("📊 Статус", "🔁 Рестарт"),
           "search": ("📱 Модели", "💰 Рынок", "🔧 Ремонт", "🔄 Цены Авито", "📈 Аналитика")}


def hidden(uid: int | None) -> frozenset[str]:
    if not rights.partner(uid):
        return frozenset()
    from bot import userbot
    store = getattr(userbot, "partners", None)
    return frozenset(store.hidden(uid)) if store else frozenset()


def closed_path(uid: int | None, path: str) -> bool:
    off = hidden(uid)
    return bool(off) and any((path == prefix or path.startswith(prefix + "/")) and key in off for prefix, key in PATHS)


def closed_command(uid: int | None, name: str) -> bool:
    off = hidden(uid)
    return bool(off) and any(name in COMMANDS.get(key, ()) for key in off)


def closed_button(uid: int | None, text: str | None) -> bool:
    off = hidden(uid) if text else frozenset()
    return bool(off) and any(text in BUTTONS.get(key, ()) for key in off)


def closed_callback(uid: int | None, data: str) -> bool:
    off = hidden(uid)
    return bool(off) and any(data.startswith(prefix) if prefix.endswith(":") else data == prefix for key in off for prefix in CALLBACKS.get(key, ()))


def layout(uid: int | None) -> dict | None:
    if not rights.partner(uid):
        return None
    off = hidden(uid)
    return {"tabs": [key for key in TABS if key not in off], "admin": [key for key in ADMIN if key not in off]}
