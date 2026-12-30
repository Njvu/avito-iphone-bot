import re
import sys

from bot.config import ROOT, proxy_url

ENV = ROOT / ".env"
LANGS = ("ru", "en")
RUSSIAN = ("Вставьте значение и нажмите Enter. Пустая строка — оставить как есть.\n", "1) Токен бота от @BotFather: ",
           "2) Ваш Telegram ID, бот пришлёт его в ответ на любое сообщение: ", "3) Прокси (host:port:login:password или http://…): ",
           "4) Ссылка смены IP: ", "\nСохранено в {0}. Бот подхватит настройки при следующем запуске.")
ENGLISH = ("Paste a value and press Enter. An empty line keeps the current value.\n", "1) Bot token from @BotFather: ",
           "2) Your Telegram ID, the bot sends it in reply to any message: ", "3) Proxy (host:port:login:password or http://…): ",
           "4) IP change link: ", "\nSaved to {0}. The bot will use the settings after the next start.")


def set_value(text: str, key: str, value: str) -> str:
    line = f"{key}={value}"
    if re.search(rf"^{key}=.*$", text, flags=re.M):
        return re.sub(rf"^{key}=.*$", lambda _: line, text, flags=re.M)
    return text.rstrip("\n") + f"\n{line}\n"


def main():
    text = ENV.read_text(encoding="utf-8") if ENV.exists() else (ROOT / ".env.example").read_text(encoding="utf-8")
    choice = input("Язык / Language [ru/en]: ").strip().lower()
    if choice in LANGS:
        text = set_value(text, "BOT_LANGUAGE", choice)
    english = re.search(r"^BOT_LANGUAGE=en", text, flags=re.M) is not None
    words = ENGLISH if english else RUSSIAN
    print(words[0])
    answers = {
        "BOT_TOKEN": input(words[1]).strip(),
        "ADMIN_IDS": input(words[2]).replace(" ", ""),
        "PROXY_URL": proxy_url(input(words[3])),
        "PROXY_ROTATE_URL": input(words[4]).strip(),
    }
    for key, value in answers.items():
        if value:
            text = set_value(text, key, value)
    ENV.write_text(text, encoding="utf-8")
    print(words[5].format(ENV))


if __name__ == "__main__":
    sys.exit(main())
