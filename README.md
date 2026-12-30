# iPhone Finder

[Russian version](README.ru.md)

![tests](https://github.com/Njvu/avito-iphone-bot/actions/workflows/tests.yml/badge.svg)

Watches [Avito](https://www.avito.ru) for used iPhones priced below market: X through 18, plus Air, Duo, 16e and 17e. Every listing is compared with Avito's own price estimator. Finds arrive in Telegram and pile up in a small app you open in the browser. The bot, the app and the log speak English or Russian.

You run it yourself, for yourself. You can let a few friends in.

## How it works

The bot polls the first page of search results, newest first, every few seconds, using the same JSON request the site makes. Every 10 minutes it also walks pages 1-5 to pick up anything it missed. Model and storage are parsed out of free text, typos and Russian spellings included.

A lot gets thrown away: locked iCloud, broken Face ID, water damage, parts phones, shops. A cracked screen or back glass is allowed through with a note. So is a listing that says nothing about condition.

The message goes out a couple of seconds after the bot sees the listing. Then it opens the listing page to check. If that turns out to be a shop, a damaged phone or something already sold, the message is deleted. Price cuts are sent too if you switch that on.

```
🔥 BELOW MARKET
📱 iPhone 15 Pro · 256 GB
💰 36 000 ₽
📊 12% below the average market price (41 000 ₽)
🧮 Avito estimate: 38 000 - 44 000 ₽

✨ Excellent · 🔋 86% · ✅ Face ID, iCloud clean

📍 Krasnodar · private seller
🕒 today at 12:58
🔗 Listing on Avito
```

## Running it

You need Python 3.12 or newer and a bot token from [@BotFather](https://t.me/BotFather).

Get the code (`git clone https://github.com/Njvu/avito-iphone-bot.git` or the ZIP from GitHub), then:

- on Windows run `setup_env.bat`, then `run.bat`. Tick "Add python.exe to PATH" when installing Python;
- on Mac and Linux run `./run.sh`.

The first start takes a few minutes because it installs the dependencies and Chromium. Then it asks for the language (type `en`), the token, your Telegram ID, a proxy and an IP change link. Everything except the token can be skipped with Enter, but without `en` the bot starts in Russian. The answers go to `.env`.

Don't know your ID? Skip the question and send the bot any message, it replies with the number. Put it in `ADMIN_IDS` and restart.

Now open http://127.0.0.1:8090 on the same computer and create a search: city, models, storage, price and how much below market you want. You can have several.

There will be no finds until the price base is filled. It refreshes daily at 02:00 Moscow time, so send `/prices` to the bot if you don't want to wait. That takes about 25 minutes.

### Proxy

It starts without one, but the search may not get through: Avito blocks home IPs every now and then, and datacenter or VPN addresses nearly always. Look for "Access restricted" in the log. What works is a Russian mobile proxy with a "change IP" link: `PROXY_URL` and `PROXY_ROTATE_URL`. On a block the bot changes the IP and carries on.

If Telegram doesn't open on your network, give it its own proxy in `TG_PROXY`, for example `socks5://127.0.0.1:10808`. Don't run a VPN in TUN mode on the same machine, or Avito traffic goes through it too.

### Language

Russian is the default. Type `en` in the setup, set `BOT_LANGUAGE=en` in `.env`, send `/lang en` to the bot, or switch it in the app under More. A choice made with `/lang` or in the app is remembered and wins over `.env`. There is one language per installation, so your friends see the same one.

Listings themselves stay in Russian, because that is what sellers write. Excluded words have to be in Russian too.

### Avito account (optional)

A logged-in visitor sees new listings sooner: in my measurements 1-1.5 minutes after publication instead of 3-5. Use a spare account. Stop the bot, run `open_browser.bat` (`.venv/bin/python -m bot.browser` on Mac and Linux), log in, close the window and start the bot again. The same window is handy for solving a captcha by hand.

## The app

There are five tabs: Finds, Searches, Market with a price chart, More (quiet hours, pause, auto-delete, hidden sellers), and Admin, which has the search state, logs, the model list and a check of any listing by link.

At 127.0.0.1 the app is reachable only from the same computer and opens as the first ID in `ADMIN_IDS`. To open it inside Telegram you need a domain with HTTPS in front of port 8090. Put the address in `WEBAPP_URL` and the bot gets an app button. The local login is switched off at that point and only a Telegram signature is accepted.

Let a friend in with `/add_admin ID`. They get their own searches and finds. Logs, restarts and settings stay with you.

## Bot commands

| Command | What it does |
|---|---|
| `/status`, `/speed` | What the search is doing, speed over the last hour |
| `/pause`, `/resume`, `/restart` | Control the search and the process |
| `/market 13 Pro 256`, `/prices` | Estimator prices, refresh them now |
| `/check <url>`, `/why <url>` | Would a listing pass, why did it arrive or not |
| `/block <url>`, `/unblock <url>` | Seller blacklist |
| `/repair 13 Pro 9000 4000` | Screen and back repair prices |
| `/list`, `/add 13 Pro`, `/remove 13 Pro` | Models for the group |
| `/ip`, `/rotate`, `/screen`, `/browser` | Proxy IP, change it, browser screenshot, live browser |
| `/log 50`, `/errors 60`, `/logfile` | Logs |
| `/add_admin ID`, `/remove_admin ID`, `/admins` | Who has access |
| `/lang en`, `/lang ru` | Language of the bot and the app |
| `/debug` | Everything else |

## Settings

Every option is explained in [`.env.example`](.env.example). Restart after editing `.env`. The ones you are likely to touch:

| Option | Default | Meaning |
|---|---|---|
| `BOT_TOKEN` | | Token from @BotFather |
| `ADMIN_IDS` | | Your Telegram ID, several are comma-separated |
| `BOT_LANGUAGE` | `ru` | `en` for English |
| `GROUP_CHAT_ID` | empty | Group or channel that also gets finds from the main city |
| `CITY`, `CITY_NAME` | Krasnodar | Main city: its slug from the Avito address and its name in Russian |
| `PROXY_URL`, `PROXY_ROTATE_URL` | empty | Avito proxy and its IP change link |
| `PROXY_URL_2`, `PROXY_ROTATE_URL_2` | empty | A second proxy; both search in parallel |
| `TG_PROXY` | empty | Proxy for Telegram only |
| `HEADLESS` | `true` | `false` shows the browser |
| `FAST_JSON_SEC` | `2` | Pause between first-page checks, seconds |
| `MIN_PROFIT` | `1000` | For the group: required gap below the range maximum, ₽ |
| `MAX_AGE_HOURS` | `24` | Ignore older listings |
| `AVITO_EVAL_HOUR` | `2` | Moscow hour of the price refresh |
| `AI_PROVIDER` | `none` | Extra check of text and photos: `openai`, `ollama`, `claude` |
| `WEBAPP_URL` | empty | HTTPS address of the app |

## When something breaks

| Symptom | Fix |
|---|---|
| "Python not found" | Install Python 3.12+ with "Add python.exe to PATH" |
| Invalid token | Check `BOT_TOKEN`, no spaces or quotes |
| Telegram unreachable | Set `TG_PROXY` |
| The app asks for ADMIN_IDS | Put your ID in `.env` and restart |
| No finds | `/status`, then `/errors 60`, then `/check <url>` on a listing you expected. Right after install, `/prices` |
| Blocks one after another | Get a mobile proxy with IP rotation; `/rotate` helps once |
| Nothing in the group | The bot has to be an admin there, and `GROUP_CHAT_ID` starts with -100 |

The database, logs, backups and browser profile live in `data/`.

## Tests

```bash
pip install -r requirements.txt
python -m pytest -q
```

GitHub Actions runs them on Python 3.12 and 3.14. They don't read your `.env`.

## Disclaimer

A personal, educational project, not affiliated with Avito. Automated access may break Avito's terms, so keep the request rate low and use it at your own risk.

## License

[MIT](LICENSE)
