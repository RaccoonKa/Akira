import copy
import json
import os
import sys
import hashlib
import tempfile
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

CREATOR_KEY_HASHES = {
    "656f5b924d4dbffcdfeac93e1dae4e989fea2fcff15c4181416592998d47bc69",
    "3b5a1b3ddbf829a877995be989a3fcbf376f4e150ffae3ca04ba2e9dfa3e4309"
}

AKIRA_GIT_AUTHOR_NAME = "Akira"
AKIRA_GIT_AUTHOR_EMAIL = "362359100+akira-mira@users.noreply.github.com"
AKIRA_GIT_AUTHOR_STRING = f"{AKIRA_GIT_AUTHOR_NAME} <{AKIRA_GIT_AUTHOR_EMAIL}>"

DEFAULT_HUB_URL = "http://185.79.139.120:8000"
HUB_BASE_URL = DEFAULT_HUB_URL


def is_creator_key_valid() -> bool:
    """
    Проверяет наличие и криптографическую валидность ключа Создателя.
    Ищет creator.key в personal_data/configs/ или personal_data/.
    """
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
    for p in candidates:
        if p and os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    content = f.read().strip()
                if not content:
                    continue
                computed_hash = hashlib.sha256(content.encode("utf-8")).hexdigest().lower()
                if computed_hash in CREATOR_KEY_HASHES or content.lower() in CREATOR_KEY_HASHES:
                    return True
            except Exception as e:
                logger.debug("Creator key read failed (%s): %s", p, e)
    return False

DEFAULT_CONFIG = {
    "is_developer": False,
    "user_name": "друг",
    "assistant_name": "Акира",
    "user_gender": "male",
    "city": "Калининград",
    "theme": "dark",
    "autostart": False,
    "first_run": True,
    "is_configured": False,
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
    "is_ambient_chatter_enabled": True,
    "telegram_cloud_chat_enabled": True,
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

    sanitized, migrated = _strip_and_store_secrets(cfg, delete_empty=False)
    if migrated > 0:
        _write_raw_config_json(sanitized)
        logger.info("Migrated %d API secret(s) from config JSON into secure secret store.", migrated)

    cfg = _hydrate_secrets_in_memory(cfg)
    cfg["is_developer"] = is_creator_key_valid()
    return cfg


def save_config(config_data: dict):
    sanitized, _ = _strip_and_store_secrets(config_data, delete_empty=True)
    _write_raw_config_json(sanitized)


def get_hub_base_url(cfg: dict | None = None) -> str:
    env_url = os.environ.get("AKIRA_HUB_URL", "").strip()
    raw = env_url
    if not raw:
        data = cfg if isinstance(cfg, dict) else load_config()
        raw = str(data.get("hub_url", "") or "").strip()
    if not raw:
        raw = DEFAULT_HUB_URL
    if "://" not in raw:
        raw = f"http://{raw}"
    return raw.rstrip("/")


def get_hub_ws_url(device_id: str, cfg: dict | None = None) -> str:
    base_url = get_hub_base_url(cfg)
    parsed = urlparse(base_url)
    ws_scheme = "wss" if parsed.scheme == "https" else "ws"
    base_path = parsed.path.rstrip("/")
    return f"{ws_scheme}://{parsed.netloc}{base_path}/ws/{device_id}"