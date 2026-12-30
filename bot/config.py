import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
if not os.getenv("BOT_SKIP_DOTENV"):
    load_dotenv(ROOT / ".env")
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)

SEARCH_PATH = "telefony/mobilnye_telefony/apple-ASgBAgICAkS0wA3OqzmwwQ2I_Dc"
CITY = os.getenv("CITY", "").strip() or "krasnodar"
CITY_NAME = os.getenv("CITY_NAME", "").strip() or "Краснодар"
REGIONS = {CITY: CITY_NAME}


def proxy_url(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw or "://" in raw:
        return raw
    parts = raw.split(":")
    if len(parts) == 4:
        host, port, login, password = parts
        return f"http://{login}:{password}@{host}:{port}"
    return f"http://{raw}"


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, "").strip() or default)


def _float(name: str, default: float) -> float:
    return float(os.getenv(name, "").strip() or default)


def _hours(name: str, default: str) -> tuple[int, int]:
    lo, hi = (os.getenv(name, "").strip() or default).split("-")
    return int(lo), int(hi)


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    bot_token: str = os.getenv("BOT_TOKEN", "")
    group_chat_id: int = _int("GROUP_CHAT_ID", 0)
    admin_ids: set[int] = field(default_factory=lambda: {
        int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x
    })
    developer_ids: set[int] = field(default_factory=lambda: {
        int(x) for x in os.getenv("DEVELOPER_IDS", "").replace(" ", "").split(",") if x
    })
    partner_ids: set[int] = field(default_factory=lambda: {
        int(x) for x in (os.getenv("PARTNER_IDS") or "1000000002").replace(" ", "").split(",") if x
    })

    check_interval_min: int = max(3, _int("CHECK_INTERVAL_MIN", 3))
    check_interval_max: int = max(3, _int("CHECK_INTERVAL_MAX", 5))
    block_pause_min: int = _int("BLOCK_PAUSE_MIN", 10)
    block_pause_max: int = _int("BLOCK_PAUSE_MAX", 15)
    fast_interval_sec: int = _int("FAST_INTERVAL_SEC", 45)
    fast_jitter_sec: int = _int("FAST_JITTER_SEC", 10)
    night_fast_sec: int = _int("NIGHT_FAST_SEC", 0)
    fast_turbo_sec: int = _int("FAST_TURBO_SEC", 30)
    turbo_after_min: int = _int("TURBO_AFTER_MIN", 20)
    block_slowdown_min: int = _int("BLOCK_SLOWDOWN_MIN", 5)
    block_slowdown_factor: float = _float("BLOCK_SLOWDOWN_FACTOR", 1.5)
    fast_json: bool = _bool("FAST_JSON", True)
    fast_json_sec: float = _float("FAST_JSON_SEC", 2.0)
    json_gap_sec: float = _float("JSON_GAP_SEC", 3.0)
    instant_below_min: bool = _bool("INSTANT_BELOW_MIN", True)
    instant_all: bool = _bool("INSTANT_ALL", True)
    model_sweep: int = _int("MODEL_SWEEP", 0)
    live_status_sec: int = max(2, _int("LIVE_STATUS_SEC", 2))
    avito_eval: bool = _bool("AVITO_EVAL", True)
    avito_eval_city: str = os.getenv("AVITO_EVAL_CITY", "").strip() or CITY_NAME
    avito_eval_per_step: int = _int("AVITO_EVAL_PER_STEP", 40)
    avito_eval_hour: int = _int("AVITO_EVAL_HOUR", 0)
    avito_eval_end_hour: int = _int("AVITO_EVAL_END_HOUR", 7)
    avito_eval_lanes: int = _int("AVITO_EVAL_LANES", 2)
    night_hours: tuple[int, int] = field(default_factory=lambda: _hours("NIGHT_HOURS", "1-5"))
    deep_pages: int = _int("DEEP_PAGES", 2)
    second_page_sec: int = _int("SECOND_PAGE_SEC", 30)
    max_age_hours: int = _int("MAX_AGE_HOURS", 24)
    max_send_age_min: float = _float("MAX_SEND_AGE_MIN", 5)
    list_page_timeout_sec: float = _float("LIST_PAGE_TIMEOUT_SEC", 30)
    slow_page_probe: bool = _bool("SLOW_PAGE_PROBE", True)
    slow_page_probe_sec: float = _float("SLOW_PAGE_PROBE_SEC", 6)
    json_refusals_for_page: int = _int("JSON_REFUSALS_FOR_PAGE", 3)
    max_post_delay_sec: int = _int("MAX_POST_DELAY_SEC", 12 * 3600)
    max_photos: int = _int("MAX_PHOTOS", 4)
    proxy_list: list[str] = field(default_factory=lambda: [
        proxy_url(x) for x in os.getenv("PROXY_LIST", "").split(",") if x.strip()])
    free_proxies: bool = _bool("FREE_PROXIES", False)
    captcha_relay: bool = _bool("CAPTCHA_RELAY", True)
    captcha_wait_min: int = _int("CAPTCHA_WAIT_MIN", 10)
    captcha_cooldown_min: int = _int("CAPTCHA_COOLDOWN_MIN", 60)
    remote_enabled: bool = _bool("REMOTE_ENABLED", True)
    remote_host: str = os.getenv("REMOTE_HOST", "127.0.0.1")
    remote_port: int = _int("REMOTE_PORT", 8080)
    public_url: str = os.getenv("PUBLIC_URL", "").strip()
    tunnel: str = os.getenv("TUNNEL", "").strip().lower()
    cloudflared_path: str = os.getenv("CLOUDFLARED_PATH", "").strip() or str(ROOT / "tools" / "cloudflared.exe")
    bootstrap_pages: int = _int("BOOTSTRAP_PAGES", 5)
    headless: bool = _bool("HEADLESS", True)
    light_pages: bool = _bool("LIGHT_PAGES", False)
    proxy_url: str = proxy_url(os.getenv("PROXY_URL", ""))
    proxy_rotate_url: str = os.getenv("PROXY_ROTATE_URL", "").strip()
    proxy_url_2: str = field(default_factory=lambda: proxy_url(os.getenv("PROXY_URL_2", "")))
    proxy_rotate_url_2: str = field(default_factory=lambda: os.getenv("PROXY_ROTATE_URL_2", "").strip())
    proxy_rotate_wait: int = _int("PROXY_ROTATE_WAIT", 15)
    proxy_rotate_every: int = _int("PROXY_ROTATE_EVERY", 0)
    parallel_scan: bool = _bool("PARALLEL_SCAN", True)
    cover_sec: float = _float("COVER_SEC", 12)
    lead_lane: bool = _bool("LEAD_LANE", True)
    lead_single: bool = _bool("LEAD_SINGLE", False)
    lead_prefer: int = _int("LEAD_PREFER", 0)
    separate_accounts: bool = _bool("SEPARATE_ACCOUNTS", False)
    mobile_probe_min: float = _float("MOBILE_PROBE_MIN", 0)
    mobile_probe_sec: float = _float("MOBILE_PROBE_SEC", 10)
    cities_off: frozenset[str] = field(default_factory=lambda: frozenset(
        x.strip() for x in os.getenv("CITIES_OFF", "").split(",") if x.strip()))
    pace_adapt: bool = _bool("PACE_ADAPT", True)
    refused_reset: bool = _bool("REFUSED_RESET", False)
    refused_ip: bool = _bool("REFUSED_IP", True)
    lead_gap_sec: float = _float("LEAD_GAP_SEC", 2.0)
    lead_brake_min: int = _int("LEAD_BRAKE_MIN", 30)
    account_gap_sec: float = _float("ACCOUNT_GAP_SEC", 4.0)
    partner_calm_min: float = _float("PARTNER_CALM_MIN", 10)
    fast_return: bool = _bool("FAST_RETURN", True)
    phase_poll: bool = _bool("PHASE_POLL", False)
    phase_span_sec: float = _float("PHASE_SPAN_SEC", 0)
    phase_idle_sec: float = _float("PHASE_IDLE_SEC", 12)
    phase_stagger_sec: float = _float("PHASE_STAGGER_SEC", 1.4)
    phase_lanes: frozenset[int] = field(default_factory=lambda: frozenset(
        int(x) for x in os.getenv("PHASE_LANES", "").split(",") if x.strip().isdigit()))
    tg_proxy: str = os.getenv("TG_PROXY", "").strip()
    tg_api_url: str = os.getenv("TG_API_URL", "").strip().rstrip("/")

    min_profit: int = _int("MIN_PROFIT", 1000)
    min_profit_broken: int = _int("MIN_PROFIT_BROKEN", 2500)
    unclear_mode: str = os.getenv("UNCLEAR_MODE", "warn")

    ai_provider: str = os.getenv("AI_PROVIDER", "ollama")
    ai_fallback: str = os.getenv("AI_FALLBACK", "none")
    ai_base_url: str = os.getenv("AI_BASE_URL", "").strip()
    ai_api_key: str = os.getenv("AI_API_KEY", "").strip()
    ai_models: list[str] = field(default_factory=lambda: [
        x.strip() for x in os.getenv("AI_MODEL", "gemini-3.5-flash").split(",") if x.strip()])
    ai_proxy: str = os.getenv("AI_PROXY", "").strip()
    ollama_url: str = os.getenv("OLLAMA_URL", "http://localhost:11434")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "qwen2.5vl:7b")
    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    claude_model: str = os.getenv("CLAUDE_MODEL", "claude-haiku-5-5")
    ai_max_photos: int = _int("AI_MAX_PHOTOS", 3)

    stale_minutes: int = _int("STALE_MINUTES", 30)
    daily_restart_hour: int = _int("DAILY_RESTART_HOUR", 7)
    healthcheck_url: str = os.getenv("HEALTHCHECK_URL", "").strip()

    db_path: Path = ROOT / os.getenv("DB_PATH", "data/bot.sqlite3")

    payment_token: str = os.getenv("PAYMENT_PROVIDER_TOKEN", "").strip()
    payment_currency: str = os.getenv("PAYMENT_CURRENCY", "RUB").strip().upper()
    offer_url: str = os.getenv("OFFER_URL", "").strip()
    seller_name: str = os.getenv("SELLER_NAME", "").strip()
    seller_inn: str = os.getenv("SELLER_INN", "").strip()
    contact_email: str = os.getenv("CONTACT_EMAIL", "").strip()
    seller_phone: str = os.getenv("SELLER_PHONE", "").strip()
    seller_city: str = os.getenv("SELLER_CITY", "").strip()
    webapp_url: str = os.getenv("WEBAPP_URL", "").strip()


settings = Settings()
