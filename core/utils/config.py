import copy
import json
import os
import re
import sys
import hashlib
import tempfile
import urllib.request
import uuid
from urllib.parse import urlparse
from core.utils.platform_utils import get_default_user_data_dir
from core.logger import get_logger
from core.secret_store import (
    CONFIG_SECRET_MAPPING,
    delete_api_key as delete_api_key,
    delete_secret,
    get_api_key as get_api_key,
    get_secret,
    set_api_key as set_api_key,
    set_secret,
)

logger = get_logger("config")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.normpath(os.path.join(BASE_DIR, "..", ".."))

# Автоматическая детекция автономного / скомпилированного режима (Nuitka, PyInstaller и др.)
if getattr(sys, "frozen", False) or "__compiled__" in globals() or (
    sys.executable and not os.path.basename(sys.executable).lower().startswith("python")
):
    sys.frozen = True

if getattr(sys, 'frozen', False):
    APP_DIR = os.path.dirname(os.path.realpath(sys.executable))
    USER_DATA_DIR = get_default_user_data_dir()
else:
    APP_DIR = ROOT_DIR
    USER_DATA_DIR = os.path.join(ROOT_DIR, "personal_data")

CONFIG_DIR = os.path.join(USER_DATA_DIR, "configs")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
CREATOR_KEY_FILE = os.path.join(CONFIG_DIR, "creator.key")

CREATOR_KEY_HASHES: set[str] = set()
_REMOTE_CREATOR_VERIFY_CACHE: dict[str, bool] = {}

AKIRA_GIT_AUTHOR_NAME = "Akira"
AKIRA_GIT_AUTHOR_EMAIL = "362359100+akira-mira@users.noreply.github.com"
AKIRA_GIT_AUTHOR_STRING = f"{AKIRA_GIT_AUTHOR_NAME} <{AKIRA_GIT_AUTHOR_EMAIL}>"

DEFAULT_HUB_URL = ""
HUB_BASE_URL = DEFAULT_HUB_URL
LEGACY_HUB_URLS = ()
_LEGACY_IPV4_PORT_8000_RE = re.compile(r"^(?:https?://)?(?:\d{1,3}\.){3}\d{1,3}:8000$")


def _is_legacy_hub_url(raw_url: str) -> bool:
    norm = str(raw_url or "").strip().rstrip("/").lower()
    if not norm:
        return False
    if norm in {u.strip().rstrip("/").lower() for u in LEGACY_HUB_URLS}:
        return True
    env_legacy = os.environ.get("AKIRA_LEGACY_HUB_URLS", "")
    if env_legacy:
        extra = {u.strip().rstrip("/").lower() for u in env_legacy.split(",") if u.strip()}
        if norm in extra:
            return True
    if _LEGACY_IPV4_PORT_8000_RE.match(norm):
        host = norm.split("://", 1)[-1].split(":", 1)[0]
        if not host.startswith(("127.", "10.", "192.168.")):
            return True
    return False


def _read_private_json_file(filename: str) -> dict:
    candidates = [
        os.path.join(USER_DATA_DIR, "private", filename),
        os.path.join(ROOT_DIR, "personal_data", "private", filename),
    ]
    for path in candidates:
        if path and os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    parsed = json.load(fh)
                if isinstance(parsed, dict):
                    return parsed
            except Exception as exc:
                logger.debug("Private config file read failed (%s): %s", path, exc)
    return {}


def _load_local_creator_hashes() -> set[str]:
    hashes = {str(h).strip().lower() for h in CREATOR_KEY_HASHES if str(h or "").strip()}
    env_raw = os.environ.get("AKIRA_CREATOR_KEY_HASHES", "").strip()
    if env_raw:
        for part in env_raw.split(","):
            cleaned = part.strip().lower()
            if cleaned:
                hashes.add(cleaned)
    private_data = _read_private_json_file("creator_hashes.json")
    raw_list = private_data.get("hashes") if isinstance(private_data, dict) else None
    if isinstance(raw_list, list):
        for entry in raw_list:
            cleaned = str(entry or "").strip().lower()
            if cleaned:
                hashes.add(cleaned)
    return hashes


def get_hub_client_token() -> str:
    env_token = os.environ.get("AKIRA_HUB_TOKEN", "").strip()
    if env_token:
        return env_token
    private_data = _read_private_json_file("hub_config.json")
    return str(private_data.get("client_token", "") or "").strip()


def _verify_creator_hash_remote(key_hash: str) -> bool:
    if key_hash in _REMOTE_CREATOR_VERIFY_CACHE:
        return _REMOTE_CREATOR_VERIFY_CACHE[key_hash]
    hub_url = get_hub_base_url({})
    if not hub_url:
        return False
    endpoint = f"{hub_url}/api/auth/verify-creator"
    headers = {"Content-Type": "application/json"}
    headers.update(get_hub_request_headers({}, include_client_token=True))
    body = json.dumps({"key_hash": key_hash}).encode("utf-8")
    req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            if getattr(resp, "status", 0) != 200:
                return False
            parsed = json.loads(resp.read().decode("utf-8", errors="ignore"))
            verified = bool(isinstance(parsed, dict) and parsed.get("is_developer"))
            _REMOTE_CREATOR_VERIFY_CACHE[key_hash] = verified
            return verified
    except Exception as exc:
        logger.debug("Remote creator key check skipped (%s): %s", endpoint, exc)
        return False


def is_creator_key_valid() -> bool:
    candidates = [
        CREATOR_KEY_FILE,
        os.path.join(USER_DATA_DIR, "creator.key"),
        os.path.join(CONFIG_DIR, "developer.key"),
        os.path.join(USER_DATA_DIR, "developer.key"),
        os.path.join(APP_DIR, "creator.key"),
        os.path.join(APP_DIR, "personal_data", "configs", "creator.key"),
        os.path.join(ROOT_DIR, "personal_data", "configs", "creator.key"),
        os.path.join(ROOT_DIR, "personal_data", "creator.key"),
    ]
    local_hashes = _load_local_creator_hashes()
    for p in candidates:
        if p and os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    content = f.read().strip()
                if not content:
                    continue
                computed_hash = hashlib.sha256(content.encode("utf-8")).hexdigest().lower()
                if computed_hash in local_hashes or content.lower() in local_hashes:
                    return True
                if _verify_creator_hash_remote(computed_hash):
                    return True
            except Exception as e:
                logger.debug("Creator key read failed (%s): %s", p, e)
    return False

MAX_USER_NAME_LENGTH = 12


def sanitize_user_name(name: str, default: str = "друг") -> str:
    cleaned = str(name or "").strip()
    if not cleaned:
        return default
    return cleaned[:MAX_USER_NAME_LENGTH].strip() or default


DEFAULT_CONFIG = {
    "is_developer": False,
    "user_name": "друг",
    "assistant_name": "Акира",
    "user_gender": "male",
    "city": "Москва",
    "theme": "dark",
    "autostart": False,
    "first_run": True,
    "is_configured": False,
    "activation_token": "",
    "activated_key": "",
    "device_uuid": "",
    "music_service": "yandex",
    "use_spotify": False,
    "vpn_service": "none",
    "voice_volume": 100,
    "alarm_sound": "alarm_1",
    "custom_alarm_path": "",
    "target_fps": 60,
    "is_muted": False,
    "is_game_mode": False,
    "is_mini_mode": False,
    "is_whisper_mode": False,
    "is_ambient_chatter_enabled": False,
    "live_vision_enabled": False,
    "live_vision_ambient_enabled": False,
    "telegram_cloud_chat_enabled": True,
    "chattiness_mode": "balanced",
    "new_year_greeted_year": 0,
    "work_apps": [
        "https://github.com"
    ],
    "rest_apps": [
        "https://youtube.com"
    ],
    "modules": {
        "vision": False,
        "gestures": False,
        "face_recognition": False,
        "eye_tracking": False,
        "telegram": False,
        "gigachat": False,
        "routerai": False,
        "memory": True
    },
    "ide_bridge": {
        "enabled": True,
        "port": 11435
    },
    "daily_budget_limit_rub": 50.0,
    "ide_session_limit_rub": 25.0,
    "hub_url": DEFAULT_HUB_URL,
    "api_keys": {
        "gigachat": "",
        "routerai": "",
        "openrouter": "",
        "telegram_token": "",
        "telegram_admin_id": 0,
        "yandex_music_token": "",
        "spotify_client_id": "",
        "yandex_iot_token": ""
    }
}


def get_resource_path(*subpaths) -> str:
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(os.path.realpath(sys.executable))
        candidates = [
            os.path.join(exe_dir, "_internal", *subpaths),
            os.path.join(exe_dir, *subpaths),
        ]
        if hasattr(sys, '_MEIPASS'):
            candidates.insert(0, os.path.join(sys._MEIPASS, *subpaths))

        for cand in candidates:
            if os.path.exists(cand):
                return cand
        return candidates[0]
    else:
        return os.path.join(ROOT_DIR, *subpaths)


def get_user_data_path(*subpaths) -> str:
    global USER_DATA_DIR, CONFIG_DIR, CONFIG_FILE, CREATOR_KEY_FILE
    path = os.path.join(USER_DATA_DIR, *subpaths)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    except (PermissionError, OSError):
        USER_DATA_DIR = get_default_user_data_dir()
        CONFIG_DIR = os.path.join(USER_DATA_DIR, "configs")
        CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
        CREATOR_KEY_FILE = os.path.join(CONFIG_DIR, "creator.key")
        path = os.path.join(USER_DATA_DIR, *subpaths)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        except Exception as e:
            logger.warning("Fallback user data dir creation failed (%s): %s", path, e)
    return path


def _deep_merge(default: dict, custom: dict) -> dict:
    merged = copy.deepcopy(default)
    for key, value in custom.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _write_raw_config_json(config_data: dict):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config_data, f, ensure_ascii=False, indent=4)
    except (PermissionError, OSError):
        fallback_cfg_dir = get_user_data_path("configs")
        fallback_cfg_file = os.path.join(fallback_cfg_dir, "config.json")
        try:
            os.makedirs(fallback_cfg_dir, exist_ok=True)
            with open(fallback_cfg_file, "w", encoding="utf-8") as f:
                json.dump(config_data, f, ensure_ascii=False, indent=4)
        except Exception as e:
            logger.error("Config save error: %s", e)


def _strip_and_store_secrets(config_data: dict, delete_empty: bool = True) -> tuple[dict, int]:
    sanitized = copy.deepcopy(config_data)
    api_keys = sanitized.get("api_keys")
    if not isinstance(api_keys, dict):
        return sanitized, 0

    stored_count = 0
    is_temp_cfg = os.path.abspath(CONFIG_FILE).startswith(os.path.abspath(tempfile.gettempdir()))
    for json_key, secret_name in CONFIG_SECRET_MAPPING.items():
        if json_key not in api_keys:
            continue
        raw_val = str(api_keys.get(json_key, "") or "").strip()
        if raw_val:
            set_secret(secret_name, raw_val)
            api_keys[json_key] = ""
            stored_count += 1
        elif delete_empty and not is_temp_cfg:
            delete_secret(secret_name)
    return sanitized, stored_count


def _hydrate_secrets_in_memory(cfg: dict) -> dict:
    api_keys = cfg.get("api_keys")
    if not isinstance(api_keys, dict):
        api_keys = {}
        cfg["api_keys"] = api_keys
    for json_key, secret_name in CONFIG_SECRET_MAPPING.items():
        if str(api_keys.get(json_key, "") or "").strip():
            continue
        stored = get_secret(secret_name)
        if stored:
            api_keys[json_key] = stored
    return cfg


def load_config() -> dict:
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
    except (PermissionError, OSError):
        get_user_data_path("configs")
    cfg = None

    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                cfg = _deep_merge(DEFAULT_CONFIG, loaded)
        except Exception as e:
            logger.warning("Failed to load config %s, falling back: %s", CONFIG_FILE, e)

    if cfg is None:
        template_file = get_resource_path("personal_data", "configs", "config.template.json")
        if os.path.exists(template_file):
            try:
                with open(template_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    cfg = _deep_merge(DEFAULT_CONFIG, data)
                    sanitized, _ = _strip_and_store_secrets(cfg, delete_empty=False)
                    _write_raw_config_json(sanitized)
            except Exception as e:
                logger.warning("Failed to load template config %s: %s", template_file, e)

    if cfg is None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        sanitized, _ = _strip_and_store_secrets(cfg, delete_empty=False)
        _write_raw_config_json(sanitized)

    legacy_cleaned = False
    if _is_legacy_hub_url(cfg.get("hub_url", "")):
        cfg["hub_url"] = ""
        legacy_cleaned = True

    sanitized, migrated = _strip_and_store_secrets(cfg, delete_empty=False)
    if migrated > 0 or legacy_cleaned:
        _write_raw_config_json(sanitized)
        if migrated > 0:
            logger.info("Migrated %d API secret(s) from config JSON into secure secret store.", migrated)
        if legacy_cleaned:
            logger.info("Cleared legacy hub_url from config JSON.")

    cfg = _hydrate_secrets_in_memory(cfg)
    cfg["is_developer"] = is_creator_key_valid()
    return cfg


def save_config(config_data: dict):
    sanitized, _ = _strip_and_store_secrets(config_data, delete_empty=True)
    _write_raw_config_json(sanitized)


def get_activation_token(cfg: dict | None = None) -> str:
    env_token = os.environ.get("AKIRA_ACTIVATION_TOKEN", "").strip()
    if env_token:
        return env_token
    if isinstance(cfg, dict):
        tok = str(cfg.get("activation_token", "") or "").strip()
        if tok:
            return tok
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                tok = str(raw.get("activation_token", "") or "").strip()
                if tok:
                    return tok
        except Exception as exc:
            logger.debug("Activation token read skipped: %s", exc)
    return ""


def get_or_create_device_uuid(cfg: dict | None = None) -> str:
    if isinstance(cfg, dict):
        existing = str(cfg.get("device_uuid", "") or "").strip()
        if existing:
            return existing
    data = cfg if isinstance(cfg, dict) else load_config()
    dev_id = str(data.get("device_uuid", "") or "").strip()
    if not dev_id:
        dev_id = str(uuid.uuid4())
        data["device_uuid"] = dev_id
        try:
            save_config(data)
        except Exception as exc:
            logger.debug("Persisting generated device_uuid skipped: %s", exc)
    return dev_id


def get_hub_request_headers(
    cfg: dict | None = None,
    include_client_token: bool = True,
) -> dict[str, str]:
    headers: dict[str, str] = {}
    if include_client_token:
        client_token = get_hub_client_token()
        if client_token:
            headers["X-Akira-Client-Token"] = client_token
    act_token = get_activation_token(cfg)
    if act_token:
        headers["X-Activation-Token"] = act_token
    return headers


def get_hub_base_url(cfg: dict | None = None) -> str:
    env_url = os.environ.get("AKIRA_HUB_URL", "").strip()
    raw = env_url
    if not raw:
        private_hub = _read_private_json_file("hub_config.json")
        cand = str(private_hub.get("hub_url", "") or "").strip()
        if cand and not _is_legacy_hub_url(cand):
            raw = cand
    if not raw and isinstance(cfg, dict):
        cand = str(cfg.get("hub_url", "") or "").strip()
        if cand and not _is_legacy_hub_url(cand):
            raw = cand
    if not raw and cfg is None:
        data = load_config()
        cand = str(data.get("hub_url", "") or "").strip()
        if cand and not _is_legacy_hub_url(cand):
            raw = cand
    if not raw:
        cand = str(DEFAULT_HUB_URL or "").strip()
        if cand and not _is_legacy_hub_url(cand):
            raw = cand
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"http://{raw}"
    return raw.rstrip("/")


def get_hub_ws_url(device_id: str, cfg: dict | None = None) -> str:
    base_url = get_hub_base_url(cfg)
    if not base_url:
        return ""
    parsed = urlparse(base_url)
    if not parsed.netloc:
        return ""
    scheme_low = parsed.scheme.lower()
    ws_scheme = "wss" if scheme_low in ("https", "wss") else "ws"
    base_path = parsed.path.rstrip("/")
    return f"{ws_scheme}://{parsed.netloc}{base_path}/ws/{device_id}"