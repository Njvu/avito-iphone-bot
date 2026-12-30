# iPhone Finder

[Русская версия](README.ru.md)

![tests](https://github.com/Njvu/avito-iphone-bot/actions/workflows/tests.yml/badge.svg)

This is a Telegram bot with a Mini App that watches [Avito](https://www.avito.ru) for used iPhones (X through 18, plus Air, Duo, 16e and 17e). It compares each listing with Avito's own price estimator and sends the cheap ones to a Telegram group and to subscribers' private chats. The interface is in Russian.

It looks in Krasnodar, and in Moscow as long as somebody there has an active search. Only Krasnodar finds go to the group.

## How it works

The bot polls the first page of search results, newest first, about every 4 seconds, using the same JSON request the site makes. Every 10 minutes it also walks pages 1-5 to pick up anything it missed. Model and storage are parsed out of free text, including typos and things like "13 про макс".

A lot gets thrown away: locked iCloud, broken Face ID, water damage, parts phones, shops. A cracked screen or back glass is allowed through with a note in the post. So is a listing that says nothing about condition.

For the group, a price has to be at least 1000 ₽ (`MIN_PROFIT`) under the top of the estimator range. The post goes out 1-3 seconds after the bot sees the listing. Then the bot opens the listing page, and either deletes the post (it turned out to be a shop, damaged, already gone) or adds the description, publication time and full-size photos. A later price cut gets a reply under the post.

```
🔥 НИЖЕ РЫНКА
📱 iPhone 15 Pro, 256 ГБ
💰 36 000 ₽ (рынок Авито 38 000-44 000 ₽, средняя 41 000 ₽)
✅ Face ID
🔋 АКБ 86%
🕒 сегодня в 12:58
📍 Краснодар · частное лицо
🔗 ссылка
```

The code is Python 3.12+ with aiogram 3, Playwright, aiohttp and SQLite. It all runs as one process (`python -m bot`). The front end in `webapp/` is plain HTML and JS with no build step.

## Running on Windows

You need Python 3.12 or newer from [python.org](https://www.python.org/downloads/) (tick "Add python.exe to PATH"), a token from [@BotFather](https://t.me/BotFather), and a Telegram group where the bot is an admin with rights to post and delete. A Russian mobile proxy with a "change IP" link is strongly advised. A home IP works but gets blocked more often, and datacenter IPs are blocked almost at once. If Telegram doesn't open directly on your network, you'll also want a local proxy such as v2rayN in system proxy mode.

```bat
git clone https://github.com/Njvu/avito-iphone-bot.git C:\iphone-bot
```

Downloading the ZIP from GitHub works too.

Double-click `setup_env.bat`. The first run creates `.venv` and downloads Chromium, which takes a few minutes. It then asks for the bot token, the proxy (`host:port:login:password` or `http://login:password@host:port`) and the IP change link. Press Enter to skip either of the last two. Everything lands in `.env`.

Open `.env` and look at these:

- `ADMIN_IDS`: your Telegram ID. You can fill it in after the first start, `/myid` tells you the number.
- `GROUP_CHAT_ID`: optional, sending `/add_here` in the group does the same.
- `TG_PROXY`: for example `socks5://127.0.0.1:10808`, only if Telegram needs it.
- `HEADLESS=false` if you want to see the bot's browser window.

Then start `run.bat` and leave the window open. It restarts the bot 15 seconds after a crash. Don't launch it twice. Stop it with `Ctrl+C`.

Once it's up, send `/myid`, put the number into `ADMIN_IDS` and restart. Send `/add_here` in the group. For a channel, make the bot an admin there and forward it any post from the channel. `/start` in a private chat opens the admin panel.

### First start

There will be no posts until the price base is filled. It refreshes daily at 02:00 Moscow time, so send `/prices` if you don't want to wait. The requests go in small batches to avoid a block, and `/status` shows progress.

### Avito account (optional)

A logged-in visitor sees new listings sooner: in my measurements 1-1.5 minutes after publication instead of 3-5. Use a spare account. Stop the bot, run `open_browser.bat`, log in, close the window and start `run.bat` again. The session stays in `data/browser`. The same window is handy for solving a captcha by hand.

## Running on Linux

A VPS with Ubuntu 24.04, 2 vCPU and 4 GB of RAM is enough. Avito will only work from there through a mobile proxy.

```bash
git clone https://github.com/Njvu/avito-iphone-bot.git
cd avito-iphone-bot
sudo bash deploy/setup.sh
sudo nano /opt/avito-iphone-bot/.env
sudo systemctl restart avito-bot
```

The script copies the project to `/opt/avito-iphone-bot`, creates a user, installs dependencies and Chromium and enables the `avito-bot` systemd service. In the server's `.env` set `PROXY_URL` and `PROXY_ROTATE_URL`, and leave `TG_PROXY` empty.

The captcha and login page listens on `127.0.0.1:8080` and the Mini App on `127.0.0.1:8090`. To expose them you need your own HTTPS reverse proxy (I use Caddy); don't open 8080 to the internet. Replace `https://example.com` in `deploy/avito-bot.service` with your address before running the script, because the service's `PUBLIC_URL` overrides the one in `.env`.

To move from a PC, stop the bot there and copy the folder, `.env` and `data/bot.sqlite3` included, to the server before running `setup.sh`. The Windows browser profile doesn't carry over, so log in to Avito again: send `/browser` to the bot, open the link it replies with (good for 15 minutes, one device), log in, then send `/resume`. Without a reverse proxy, tunnel in with `ssh -L 8080:127.0.0.1:8080 root@SERVER_IP` and open the link at `http://127.0.0.1:8080`.

```bash
sudo systemctl status avito-bot
sudo journalctl -u avito-bot -f
```

## Subscribers and the Mini App

Besides the group, people can get finds in private. They choose a city, models, storage, price and how much below market they want. Only private sellers are sent, and never anything priced above the estimator range. Each person currently gets one search in one city. A card can be followed by hiding the seller or marking the listing as irrelevant, and old cards can be cleared automatically.

Set `WEBAPP_URL` to the public HTTPS address of port 8090 and the bot shows a Mini App with the search, a market price chart, a small stock and profit ledger for resellers, and the subscription screen. Admins get an extra tab there. With `WEBAPP_URL` empty, the setup happens through menus in the chat.

Sales are closed by default, so only admins and people you've let in with `/add_tester ID [days]` receive anything. Open them with `/sales on`. Terms are a day, a week or a month, and the trial (off by default) is set in hours. Payment goes through Telegram invoices (`PAYMENT_PROVIDER_TOKEN`) or YooKassa, whose shop ID and key are entered in the app's admin tab.

A new payment adds to the current end date and nothing is charged automatically. Reminders go out 3 days, 1 day and 1 hour before the end. There are percentage promo codes, and a referral link that gives both sides 3 extra days once the friend pays for a week or more. Refunds come in as support requests and are processed by someone listed in `DEVELOPER_IDS`.

## Commands

Admin only, apart from `/myid`, `/terms` and `/paysupport`. Most are also buttons in the panel. Money commands are limited to owners from `ADMIN_IDS`.

| Command | What it does |
|---|---|
| `/status`, `/stats`, `/speed` | State, price analytics, speed over the last hour |
| `/pause`, `/resume`, `/restart` | Control the search and the process |
| `/list`, `/add 13 Pro`, `/remove all` | Tracked models |
| `/market 13 Pro 256`, `/prices` | Price ranges, refresh them now |
| `/repair 13 Pro 9000 4000` | Screen and back repair prices |
| `/check <url>`, `/why <url>` | Would a listing be posted, why was it or wasn't it |
| `/add_here`, `/remove_here`, `/channels`, `/remove_chat ID` | Where finds are posted |
| `/block <url>`, `/unblock <url>` | Seller blacklist |
| `/status_here`, `/status_off` | A pinned status message that updates itself |
| `/log 50`, `/logfile`, `/errors 60` | Logs |
| `/ip`, `/rotate`, `/screen`, `/browser` | Proxy IP, browser screenshot, live browser |
| `/users`, `/user ID`, `/export` | User base and Excel export |
| `/admins`, `/add_admin`, `/remove_admin` | Manage admins |
| `/add_tester ID [days]`, `/remove_tester ID`, `/testers` | Free access |
| `/tariffs`, `/set_price day 49`, `/set_trial 24`, `/sales on` | Sales settings (`day`, `week`, `month`) |
| `/promo_add CODE 20 [uses] [days]`, `/promos`, `/promo_off CODE` | Promo codes |
| `/debug` | The rest of the debug commands |

## Settings

Restart after editing `.env`. All options are commented in [`.env.example`](.env.example); the defaults below are the ones from that file.

| Option | Default | Meaning |
|---|---|---|
| `BOT_TOKEN` | | Token from @BotFather |
| `ADMIN_IDS` | | Owner IDs, comma-separated |
| `DEVELOPER_IDS` | | Who may process refunds |
| `GROUP_CHAT_ID` | | Group for finds |
| `TG_PROXY` | empty | Proxy for Telegram only |
| `CITY`, `CITY_NAME` | `krasnodar`, `Краснодар` | City that goes to the group |
| `PROXY_URL`, `PROXY_ROTATE_URL` | empty | Avito proxy and its IP change link |
| `PROXY_URL_2`, `PROXY_ROTATE_URL_2` | empty | A second proxy; both search in parallel |
| `PROXY_LIST` | empty | Spare proxies, comma-separated |
| `HEADLESS` | `true` | `false` shows the browser |
| `FAST_JSON_SEC` | `2` | Pause between first-page checks, seconds |
| `CHECK_INTERVAL_MIN`, `CHECK_INTERVAL_MAX` | `10` | Full pass, minutes |
| `DEEP_PAGES` | `4` | Extra pages in a full pass |
| `SECOND_PAGE_SEC` | `30` | How often to check page 2, 0 is off |
| `AVITO_EVAL_HOUR` | `2` | Moscow hour of the price refresh |
| `MAX_AGE_HOURS` | `24` | Ignore older listings |
| `MAX_POST_DELAY_SEC` | `43200` | Don't post later than this after publication |
| `MIN_PROFIT` | `1000` | Required gap below the range maximum, ₽ |
| `INSTANT_ALL` | `true` | Post first, verify after |
| `MAX_PHOTOS` | `4` | Photos per post |
| `UNCLEAR_MODE` | `warn` | Unknown condition: `warn` or `skip` |
| `REMOTE_PORT`, `PUBLIC_URL` | `8080`, empty | Captcha page and its address |
| `TUNNEL` | empty | `cloudflared` for a temporary public link (needs `tools/cloudflared.exe`) |
| `AI_PROVIDER` | `none` | Extra check of text and photos: `openai`, `ollama`, `claude` |
| `DAILY_RESTART_HOUR` | `5` | Restart to free memory, -1 is off |
| `HEALTHCHECK_URL` | empty | External monitoring ping |
| `WEBAPP_URL` | empty | HTTPS address of the Mini App |
| `PAYMENT_PROVIDER_TOKEN` | empty | Telegram payments token |

## When something breaks

On a block the bot changes the proxy IP and carries on, checking a bit less often for 5 minutes. A few of those a day are normal. Admins only get a captcha (screenshot and link) when changing the IP didn't help. They're also told if Avito couldn't be checked for 30 minutes or the login was lost.

| Symptom | Fix |
|---|---|
| "Python not found" | Install Python 3.12+ with "Add python.exe to PATH" |
| Invalid token | Check `BOT_TOKEN`, no spaces or quotes |
| Telegram unreachable | Turn on the VPN, set `TG_PROXY` |
| No posts | `/status`, then `/errors 60`, then `/check <url>` on a listing you expected. Right after install, `/prices` |
| Blocks one after another | Get a mobile proxy with IP rotation, or try `/rotate` |
| Not logged in to Avito | Stop the bot, run `open_browser.bat` (on a server, `/browser`) |
| Port 8080 busy | Change `REMOTE_PORT` |
| Nothing in the group | Is the bot a group admin? See `/channels` |

Don't run a VPN in TUN mode on the same machine, or Avito traffic goes through it too.

Data lives in `data/`: the database `bot.sqlite3`, daily backups in `backup/` (last 7), `bot.log` and the browser profile.

## Tests

```bash
pip install -r requirements.txt
python -m pytest -q
```

GitHub Actions runs them on Python 3.12 and 3.14. They don't read your `.env`.

## Disclaimer

A personal, educational project, not affiliated with Avito. Automated access may break Avito's terms, so keep the request rate low and use it at your own risk. The privacy policy template is in [docs/legal/privacy.md](docs/legal/privacy.md).

## License

[MIT](LICENSE)
