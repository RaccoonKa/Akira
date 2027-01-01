import json
import os
import stat
import threading
import keyring
from keyring.errors import KeyringError, NoKeyringError
from core.logger import get_logger, register_sensitive_value, unregister_sensitive_value

logger = get_logger("secret_store")

SERVICE_NAME = "AkiraAssistant"

CONFIG_SECRET_MAPPING: dict[str, str] = {
    "routerai": "routerai_key",
    "openrouter": "openrouter_key",
    "gigachat": "gigachat_auth_key",
    "telegram_token": "telegram_bot_token",
    "yandex_music_token": "yandex_music_token",
    "yandex_iot_token": "yandex_iot_token",
    "yandex_iot_client_id": "yandex_iot_client_id",
    "spotify_client_id": "spotify_client_id",
}

_SECRET_TO_CONFIG_MAPPING: dict[str, str] = {v: k for k, v in CONFIG_SECRET_MAPPING.items()}


def _default_fallback_path() -> str:
    try:
        from core.utils import config as cfg_mod
        cfg_file = getattr(cfg_mod, "CONFIG_FILE", "")
        if cfg_file:
            return os.path.join(os.path.dirname(os.path.abspath(cfg_file)), ".secrets.json")
        cfg_dir = getattr(cfg_mod, "CONFIG_DIR", "")
        if cfg_dir:
            return os.path.join(os.path.abspath(cfg_dir), ".secrets.json")
    except Exception as exc:
        logger.debug("Fallback config path lookup failed: %s", exc)
    root_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    return os.path.join(root_dir, "personal_data", "configs", ".secrets.json")


class SecretStore:
    def __init__(
        self,
        service_name: str = SERVICE_NAME,
        fallback_path: str | None = None,
    ):
        self.service_name = service_name
        self._explicit_fallback_path = fallback_path
        self._lock = threading.RLock()
        self._warned_fallback = False
        self._cache: dict[tuple[str, int, str], str] = {}

    def _resolve_fallback_path(self) -> str:
        if self._explicit_fallback_path:
            return self._explicit_fallback_path
        return _default_fallback_path()

    def _log_fallback_warning_once(self, reason: Exception | str) -> None:
        if not self._warned_fallback:
            self._warned_fallback = True
            logger.warning(
                "System keyring backend unavailable (%s); falling back to mode-0600 file store.",
                reason,
            )

    def _read_fallback_dict(self) -> dict[str, str]:
        path = self._resolve_fallback_path()
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items() if v is not None}
        except Exception as exc:
            logger.warning("Failed to read fallback secret file: %s", exc)
        return {}

    def _write_fallback_dict(self, data: dict[str, str]) -> None:
        path = self._resolve_fallback_path()
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(path, flags, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
        except Exception as exc:
            logger.warning("Failed to write fallback secret file: %s", exc)
            try:
                os.close(fd)
            except OSError as close_exc:
                logger.debug("Unable to close fallback file descriptor: %s", close_exc)
            raise
        if os.name == "posix":
            try:
                os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
            except OSError as exc:
                logger.warning("Unable to apply chmod 0600 on fallback secret file: %s", exc)

    def is_keyring_available(self) -> bool:
        try:
            backend = keyring.get_keyring()
            mod_name = type(backend).__module__
            cls_name = type(backend).__name__
            if "fail" in mod_name.lower() or cls_name == "Keyring" and "fail" in mod_name:
                return False
            return True
        except Exception as exc:
            logger.debug("Keyring backend inspection failed: %s", exc)
            return False

    def get_secret(self, key_name: str, default: str = "") -> str:
        clean_key = str(key_name or "").strip()
        if not clean_key:
            return default
        with self._lock:
            cache_key = (self._resolve_fallback_path(), id(keyring.get_password), clean_key)
            if cache_key in self._cache:
                cached_val = self._cache[cache_key]
                return cached_val if cached_val else default
            try:
                val = keyring.get_password(self.service_name, clean_key)
                if val is not None:
                    text = str(val)
                    register_sensitive_value(text)
                    self._cache[cache_key] = text
                    return text
            except (NoKeyringError, KeyringError, RuntimeError, Exception) as exc:
                self._log_fallback_warning_once(exc)

            fallback = self._read_fallback_dict()
            if clean_key in fallback:
                text = str(fallback[clean_key])
                register_sensitive_value(text)
                self._cache[cache_key] = text
                return text
            self._cache[cache_key] = ""
            return default

    def set_secret(self, key_name: str, value: str) -> str:
        clean_key = str(key_name or "").strip()
        if not clean_key:
            raise ValueError("Secret key name cannot be empty")
        clean_val = str(value or "")
        if not clean_val:
            self.delete_secret(clean_key)
            return "deleted"

        register_sensitive_value(clean_val)
        with self._lock:
            self._cache = {k: v for k, v in self._cache.items() if k[2] != clean_key}
            try:
                keyring.set_password(self.service_name, clean_key, clean_val)
                self._cache[(self._resolve_fallback_path(), id(keyring.get_password), clean_key)] = clean_val
                return "keyring"
            except (NoKeyringError, KeyringError, RuntimeError, Exception) as exc:
                self._log_fallback_warning_once(exc)
                fallback = self._read_fallback_dict()
                fallback[clean_key] = clean_val
                self._write_fallback_dict(fallback)
                self._cache[(self._resolve_fallback_path(), id(keyring.get_password), clean_key)] = clean_val
                return "fallback"

    def delete_secret(self, key_name: str) -> bool:
        clean_key = str(key_name or "").strip()
        if not clean_key:
            return False
        removed = False
        with self._lock:
            self._cache = {k: v for k, v in self._cache.items() if k[2] != clean_key}
            try:
                old_val = keyring.get_password(self.service_name, clean_key)
                if old_val:
                    unregister_sensitive_value(old_val)
                    keyring.delete_password(self.service_name, clean_key)
                    removed = True
            except (NoKeyringError, KeyringError, RuntimeError, Exception):
                pass

            fallback = self._read_fallback_dict()
            if clean_key in fallback:
                unregister_sensitive_value(fallback[clean_key])
                del fallback[clean_key]
                self._write_fallback_dict(fallback)
                removed = True
        return removed


_default_store_lock = threading.Lock()
_default_store: SecretStore | None = None


def get_secret_store() -> SecretStore:
    global _default_store
    with _default_store_lock:
        if _default_store is None:
            _default_store = SecretStore()
        return _default_store


def set_default_secret_store(store: SecretStore | None) -> None:
    global _default_store
    with _default_store_lock:
        _default_store = store


def get_secret(key_name: str, default: str = "") -> str:
    return get_secret_store().get_secret(key_name, default=default)


def set_secret(key_name: str, value: str) -> str:
    return get_secret_store().set_secret(key_name, value)


def delete_secret(key_name: str) -> bool:
    return get_secret_store().delete_secret(key_name)


def get_api_key(name: str, cfg: dict | None = None) -> str:
    clean = str(name or "").strip()
    if not clean:
        return ""
    config_key = _SECRET_TO_CONFIG_MAPPING.get(clean, clean)
    secret_key = CONFIG_SECRET_MAPPING.get(clean, clean)

    if isinstance(cfg, dict):
        api_keys = cfg.get("api_keys")
        if isinstance(api_keys, dict):
            inline_val = str(api_keys.get(config_key, "") or "").strip()
            if inline_val:
                register_sensitive_value(inline_val)
                return inline_val

    stored = get_secret(secret_key)
    if stored:
        return stored.strip()

    if cfg is None:
        try:
            from core.utils.config import load_config
            loaded = load_config()
            if isinstance(loaded, dict):
                api_keys = loaded.get("api_keys")
                if isinstance(api_keys, dict):
                    val = str(api_keys.get(config_key, "") or "").strip()
                    if val:
                        register_sensitive_value(val)
                        return val
        except Exception as exc:
            logger.debug("Fallback API key lookup from config skipped: %s", exc)
    return ""


def set_api_key(name: str, value: str) -> str:
    clean = str(name or "").strip()
    secret_key = CONFIG_SECRET_MAPPING.get(clean, clean)
    return set_secret(secret_key, value)


def delete_api_key(name: str) -> bool:
    clean = str(name or "").strip()
    secret_key = CONFIG_SECRET_MAPPING.get(clean, clean)
    return delete_secret(secret_key)
