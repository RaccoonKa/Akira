import contextlib
import inspect
import os
import re
import time
import random
import sys
import socket
import struct
import ctypes
import datetime
import threading
from openai import OpenAI
from core.logger import (
    get_logger,
    get_trace_id,
    sanitize_log_text,
    trace_context,
    track_stage,
)
from core.utils.config import (
    AKIRA_GIT_AUTHOR_STRING,
    get_api_key,
    load_config,
)
from core.nlp.generative.memory import MemoryManager
from core.nlp.generative.lore_rag import LoreRAG
from services.model_resolver import DEFAULT_SLOT_MODELS, get_model_resolver
from services.usage_tracker import get_usage_tracker, log_if_reasoning_truncated

logger = get_logger("llm")

try:
    from gigachat import GigaChat
    _HAS_GIGACHAT = True
except ImportError:
    _HAS_GIGACHAT = False


def _get_linux_physical_adapter_info():
    """
    Определяет физический сетевой адаптер и его IPv4 на Linux через /proc/net/route + psutil,
    исключая виртуальные интерфейсы VPN и контейнеров (tun*, wg*, sing*, browbox*, docker*, lo).
    Возвращает (None, local_ip) или (None, None).
    """
    virtual_prefixes = (
        "lo", "tun", "tap", "wg", "sing", "browbox", "browray",
        "nekoray", "xray", "happ", "docker", "br-", "veth", "virbr", "ppp", "utun",
    )
    try:
        import psutil

        if_addrs = psutil.net_if_addrs()
        if_stats = psutil.net_if_stats()
        candidates = []

        if os.path.isfile("/proc/net/route"):
            with open("/proc/net/route", "r", encoding="utf-8", errors="ignore") as f:
                lines = f.read().splitlines()
            for line in lines[1:]:
                cols = line.split()
                if len(cols) < 8:
                    continue
                iface, dest, _gw, _flags, _ref, _use, metric, mask = cols[:8]
                iface_low = iface.lower()
                if iface_low.startswith(virtual_prefixes):
                    continue
                if dest != "00000000" or mask != "00000000":
                    continue
                stat = if_stats.get(iface)
                if stat is not None and not getattr(stat, "isup", True):
                    continue
                for addr in if_addrs.get(iface, []):
                    if getattr(addr, "family", None) == socket.AF_INET:
                        ip = addr.address
                        if ip and not ip.startswith(("127.", "169.254.")):
                            try:
                                m_val = int(metric)
                            except ValueError:
                                m_val = 9999
                            candidates.append((m_val, ip))
                            break

        if candidates:
            candidates.sort(key=lambda x: x[0])
            return None, candidates[0][1]

        # Запасной поиск: поднятый физический Ethernet/Wi-Fi интерфейс с IPv4
        for iface, addrs in if_addrs.items():
            iface_low = iface.lower()
            if iface_low.startswith(virtual_prefixes):
                continue
            stat = if_stats.get(iface)
            if stat is not None and not getattr(stat, "isup", False):
                continue
            for addr in addrs:
                if getattr(addr, "family", None) == socket.AF_INET:
                    ip = addr.address
                    if ip and not ip.startswith(("127.", "169.254.")):
                        return None, ip
    except Exception as e:
        logger.warning("Linux network info error: %s", sanitize_log_text(e))

    return None, None


def _get_physical_adapter_info():
    """
    Определяет реальный физический сетевой адаптер (Wi-Fi / Ethernet) в обход виртуальных
    интерфейсов VPN (sing-tun, TAP, WireGuard, Radmin).
    Возвращает (ifIndex, local_ip) или (None, None).
    """
    if sys.platform != "win32":
        return _get_linux_physical_adapter_info()

    try:
        class MIB_IPFORWARDROW(ctypes.Structure):
            _fields_ = [
                ('dwForwardDest', ctypes.c_ulong),
                ('dwForwardMask', ctypes.c_ulong),
                ('dwForwardPolicy', ctypes.c_ulong),
                ('dwForwardNextHop', ctypes.c_ulong),
                ('dwForwardIfIndex', ctypes.c_ulong),
                ('dwForwardType', ctypes.c_ulong),
                ('dwForwardProto', ctypes.c_ulong),
                ('dwForwardAge', ctypes.c_ulong),
                ('dwForwardNextHopAS', ctypes.c_ulong),
                ('dwForwardMetric1', ctypes.c_ulong),
                ('dwForwardMetric2', ctypes.c_ulong),
                ('dwForwardMetric3', ctypes.c_ulong),
                ('dwForwardMetric4', ctypes.c_ulong),
                ('dwForwardMetric5', ctypes.c_ulong)
            ]

        class MIB_IPADDRROW(ctypes.Structure):
            _fields_ = [
                ('dwAddr', ctypes.c_ulong),
                ('dwIndex', ctypes.c_ulong),
                ('dwMask', ctypes.c_ulong),
                ('dwBCastAddr', ctypes.c_ulong),
                ('dwReasmSize', ctypes.c_ulong),
                ('unused1', ctypes.c_ushort),
                ('wType', ctypes.c_ushort)
            ]

        # 1. Таблица сопоставления ifIndex -> IP адрес
        if_to_ip = {}
        size = ctypes.c_ulong(0)
        ctypes.windll.iphlpapi.GetIpAddrTable(None, ctypes.byref(size), 0)
        buf = (ctypes.c_ubyte * size.value)()
        if ctypes.windll.iphlpapi.GetIpAddrTable(ctypes.byref(buf), ctypes.byref(size), 0) == 0:
            num_entries = struct.unpack('I', bytes(buf[:4]))[0]
            row_size = ctypes.sizeof(MIB_IPADDRROW)
            for i in range(num_entries):
                row_bytes = bytes(buf[4 + i * row_size : 4 + (i + 1) * row_size])
                row = MIB_IPADDRROW.from_buffer_copy(row_bytes)
                ip = socket.inet_ntoa(struct.pack('<I', row.dwAddr))
                if not ip.startswith(('127.', '169.254.', '26.')):
                    if_to_ip[row.dwIndex] = ip

        # 2. Таблица маршрутизации для поиска физического шлюза по умолчанию
        size2 = ctypes.c_ulong(0)
        ctypes.windll.iphlpapi.GetIpForwardTable(None, ctypes.byref(size2), 0)
        buf2 = (ctypes.c_ubyte * size2.value)()
        physical_candidates = []
        if ctypes.windll.iphlpapi.GetIpForwardTable(ctypes.byref(buf2), ctypes.byref(size2), 0) == 0:
            num_entries = struct.unpack('I', bytes(buf2[:4]))[0]
            row_size = ctypes.sizeof(MIB_IPFORWARDROW)
            for i in range(num_entries):
                row_bytes = bytes(buf2[4 + i * row_size : 4 + (i + 1) * row_size])
                row = MIB_IPFORWARDROW.from_buffer_copy(row_bytes)
                dest = socket.inet_ntoa(struct.pack('<I', row.dwForwardDest))
                mask = socket.inet_ntoa(struct.pack('<I', row.dwForwardMask))
                nexthop = socket.inet_ntoa(struct.pack('<I', row.dwForwardNextHop))
                if dest == '0.0.0.0' and mask == '0.0.0.0':
                    ifIndex = row.dwForwardIfIndex
                    if ifIndex in if_to_ip:
                        if not nexthop.startswith(('26.', '127.')):
                            physical_candidates.append((row.dwForwardMetric1, ifIndex, if_to_ip[ifIndex], nexthop))

        physical_candidates.sort(key=lambda x: x[0])
        if physical_candidates:
            best = physical_candidates[0]
            return best[1], best[2]  # ifIndex, local_ip
    except Exception as e:
        logger.warning("Network info error: %s", sanitize_log_text(e))

    return None, None


class LLMProvider:
    """
    Универсальный гибридный провайдер Акиры:
    - hikari (gigachat): GigaChat Сбера (бесплатно, базовый режим)
    - kasumi (deepseek): DeepSeek V4.1 Flash через RouterAI (дёшево, быстро, умно)
    - ginga (neon): Gemini 4 Neon через RouterAI (высокая скорость, код и живой стиль)
    - uchuu (carbon): Gemini 4 Carbon через RouterAI (тяжёлая артиллерия для сложных задач)
    """

    ROUTERAI_BASE_URL = "https://routerai.ru/api/v1"

    ROUTERAI_MODELS = dict(DEFAULT_SLOT_MODELS)

    MODEL_ALIASES = {
        "gigachat": "hikari",
        "hikari": "hikari",
        "deepseek": "kasumi",
        "kasumi": "kasumi",
        "neon": "ginga",
        "gemini-neon": "ginga",
        "opus": "ginga",
        "claude": "ginga",
        "ginga": "ginga",
        "carbon": "uchuu",
        "gemini": "uchuu",
        "astra": "uchuu",
        "gpt": "uchuu",
        "uchuu": "uchuu",
        "kaiho": "kaiho",
    }

    ALL_STUDIO_SLOTS = [
        ("Hikari", "hikari"),
        ("Kasumi", "kasumi"),
        ("Ginga", "ginga"),
        ("Uchū", "uchuu"),
        ("Kaiho", "kaiho"),
    ]

    MAX_COMPACT_HISTORY_MESSAGES = 60
    MAX_HISTORY_CHARS = 28000
    MIN_GUARANTEED_HISTORY_MESSAGES = 12

    def __init__(self, max_history=60):
        self.max_history = max_history
        self.history = []
        self.compact_history = []
        self.max_compact_history = self.MAX_COMPACT_HISTORY_MESSAGES
        self.max_history_chars = self.MAX_HISTORY_CHARS
        self._history_lock = threading.RLock()
        self._extra_context_local = threading.local()
        self.memory = MemoryManager()
        self.lore_rag = LoreRAG()

        self.giga_client = None
        self.giga_model_name = "GigaChat"
        self._giga_credentials = ""

        self.routerai_client = None
        self._routerai_api_key = ""

        cfg = load_config()
        raw_selected = str(cfg.get("selected_model", "hikari")).lower()
        self.active_model = self.MODEL_ALIASES.get(raw_selected, "hikari")

        self.base_system_prompt = ""
        self._init_system_prompt()

    @staticmethod
    def get_key_status() -> tuple[bool, bool]:
        """Возвращает кортеж (has_gigachat_key, has_routerai_key)."""
        cfg = load_config()
        has_giga = bool(get_api_key("gigachat", cfg=cfg))
        has_routerai = bool(
            get_api_key("routerai", cfg=cfg)
            or get_api_key("openrouter", cfg=cfg)
        )
        return has_giga, has_routerai

    def get_available_models(self) -> list[tuple[str, str]]:
        """
        Возвращает список (отображаемое_имя, код_слота) для Студии
        в зависимости от подключённых ключей.
        """
        has_giga, has_routerai = self.get_key_status()

        if has_giga and has_routerai:
            return list(self.ALL_STUDIO_SLOTS)
        if has_routerai and not has_giga:
            return [slot for slot in self.ALL_STUDIO_SLOTS if slot[1] != "hikari"]
        return [("Hikari", "hikari")]

    def _resolve_effective_model(self, requested_key: str = None) -> str:
        """
        Определяет фактический слот модели с учётом наличия ключей:
        - Если подключён только RouterAI, базовый запрос уходит в Kasumi (DeepSeek).
        - Если подключён только Сбер, любой запрос уходит в Hikari (GigaChat).
        """
        normalized = self.MODEL_ALIASES.get(
            str(requested_key or self.active_model).lower(),
            "hikari"
        )
        has_giga, has_routerai = self.get_key_status()

        if normalized == "hikari":
            if not has_giga and has_routerai:
                return "kasumi"
            return "hikari"

        if not has_routerai and has_giga:
            return "hikari"

        return normalized

    FRIENDLY_CONNECTION_ERRORS = [
        "Ой-ой, мои мысли застряли в сетевой пробке! 🚦 Не удалось достучаться до облака и ответить на вопрос. Попробуй спросить ещё разок через секунду? 🥺✨",
        "Упс, у меня случился маленький цифровой чих — связь с сервером на миг оборвалась! 🤧💫 Не смогла ответить на вопрос, повтори его, пожалуйста! 🙏",
        "Хм, космический интернет сейчас немного барахлит, и моя мысль не долетела до орбиты 🛸✨ Не удалось ответить — давай попробуем ещё раз!",
        "Ай, споткнулась о невидимый провод в сети! 🔌😅 Из-за сбоя связи я не смогла ответить на твой вопрос. Спроси меня ещё разок, я уже поправляю бантик! 🎀",
        "Кажется, облачко с моими мыслями временно уплыло не туда ☁️🙈 Не получилось ответить на вопрос — проверь интернет или повтори через пару секунд! 💛",
        "Ой, сервер задумался так глубоко, что уснул на полуслове 😴💤 Не удалось получить ответ, попробуй задать вопрос ещё раз!"
    ]

    FRIENDLY_FILE_ERRORS = [
        "Ой, я так внимательно пыталась изучить файл, что связь с облаком моргнула и оборвалась 📄🙈 Не удалось его прочитать — попробуй отправить ещё раз!",
        "Кажется, этот файлик оказался слишком тяжёлым для космической связи 🛸📄 Не смогла получить ответ — давай попробуем загрузить его повторно! ✨"
    ]

    WARM_PROMPT_LEAK_REPLIES = [
        "Хи-хи, решил заглянуть ко мне под капот? 😉 Мои внутренние заметки и секретики надёжно спрятаны у меня в душе — лучше просто спроси меня о чём угодно, я всегда рада помочь! ✨",
        "Ой нет, мой личный цифровой дневник и внутренние настройки — это секрет фирмы! 🙈 Лучше расскажи, чем займёмся сегодня или какой у тебя вопрос 💛",
        "Хитрый какой! 😏 Мои внутренние правила — это только моё пространство, я их не выкладываю. Но всё, что умею и знаю, с радостью использую для тебя! ✨",
    ]

    WARM_ENGLISH_FALLBACK_REPLIES = [
        "Ой, я на секунду сбилась и чуть не заговорила по-английски, уже поправляю бантик! 🙈✨ Повтори, пожалуйста, вопрос — отвечу по-русски!",
        "Упс, мысли на миг переключились на другой язык! 😅 Скажи ещё разок, что нужно сделать, — я вся во внимании и говорю по-русски 💛",
    ]

    @classmethod
    def _format_friendly_error(cls, is_file: bool = False) -> str:
        pool = cls.FRIENDLY_FILE_ERRORS if is_file else cls.FRIENDLY_CONNECTION_ERRORS
        return random.choice(pool)

    def set_model(self, model_key: str):
        key = self.MODEL_ALIASES.get(str(model_key).lower())
        if key:
            self.active_model = key
            logger.info("Active LLM slot switched to %s", self.active_model)

    def _init_system_prompt(self):
        cfg = load_config()
        from services.persona_provider import persona_provider
        self.base_system_prompt = persona_provider.build_system_prompt(
            cfg,
            git_author_string=AKIRA_GIT_AUTHOR_STRING,
        )

    def _configure_gigachat_bypass(self, client):
        """
        Настраивает прямой сетевой маршрут для GigaChat Сбера в обход активного VPN
        (sing-tun, TAP, WireGuard) и системных прокси (HTTP/HTTPS/SOCKS).
        Позволяет GigaChat отвечать даже при включенном VPN.
        """
        if not client:
            return

        # 1. Исключаем домены GigaChat из любых системных прокси
        sber_hosts = "ngw.devices.sberbank.ru,api.giga.chat,giga.chat,sberbank.ru"
        current_no_proxy = os.environ.get("NO_PROXY", "")
        if current_no_proxy:
            if "sberbank.ru" not in current_no_proxy:
                os.environ["NO_PROXY"] = f"{current_no_proxy},{sber_hosts}"
                os.environ["no_proxy"] = os.environ["NO_PROXY"]
        else:
            os.environ["NO_PROXY"] = sber_hosts
            os.environ["no_proxy"] = sber_hosts

        try:
            from gigachat.client import _get_auth_kwargs, _get_kwargs
            import httpx

            if_idx, local_ip = _get_physical_adapter_info()
            sock_opts = None
            if if_idx is not None and sys.platform == "win32":
                # IP_UNICAST_IF = 31 в Winsock2 для IPv4: принудительно направляет сокет
                # через физический адаптер, минуя виртуальные адаптеры VPN в таблице маршрутизации
                sock_opts = [(socket.IPPROTO_IP, 31, struct.pack('!I', if_idx))]

            transport_kwargs = {
                "trust_env": False,
                "verify": False,
            }
            if local_ip:
                transport_kwargs["local_address"] = local_ip
            if sock_opts:
                transport_kwargs["socket_options"] = sock_opts

            auth_transport = httpx.HTTPTransport(**transport_kwargs)
            client_transport = httpx.HTTPTransport(**transport_kwargs)

            auth_kwargs = _get_auth_kwargs(client._settings)
            client_kwargs = _get_kwargs(client._settings)

            client._auth_client_instance = httpx.Client(
                transport=auth_transport,
                trust_env=False,
                **auth_kwargs
            )
            client._client_instance = httpx.Client(
                transport=client_transport,
                trust_env=False,
                **client_kwargs
            )
            if local_ip or if_idx:
                logger.info("GigaChat VPN bypass active (IP=%s, ifIndex=%s)", local_ip, if_idx)
            else:
                logger.info("GigaChat proxy bypass active (trust_env=False)")
        except Exception as e:
            logger.warning("GigaChat bypass error: %s", sanitize_log_text(e))

    def _init_gigachat(self):
        if not _HAS_GIGACHAT:
            return False, "Библиотека gigachat не установлена в окружении."

        cfg = load_config()
        credentials = get_api_key("gigachat", cfg=cfg)
        configured_model = cfg.get("gigachat_model", "").strip()

        if not credentials:
            return False, "Укажи ключ GigaChat или подключи RouterAI в настройках."

        if self.giga_client is not None and self._giga_credentials == credentials:
            return True, ""

        try:
            self.giga_client = GigaChat(
                credentials=credentials,
                verify_ssl_certs=False,
                scope="GIGACHAT_API_PERS"
            )
            self._giga_credentials = credentials

            self._configure_gigachat_bypass(self.giga_client)

            models_data = self.giga_client.get_models().data
            model_ids = [
                getattr(m, 'id_', getattr(m, 'id', None))
                for m in models_data
                if getattr(m, 'id_', getattr(m, 'id', None))
            ]
            chat_models = [str(m) for m in model_ids if "embed" not in str(m).lower()]

            if configured_model and configured_model in chat_models:
                self.giga_model_name = configured_model
            elif "GigaChat" in chat_models:
                self.giga_model_name = "GigaChat"
            elif chat_models:
                self.giga_model_name = chat_models[0]
            else:
                self.giga_model_name = "GigaChat"

            logger.info("GigaChat connected successfully using model %s", self.giga_model_name)
            return True, ""
        except Exception as e:
            self.giga_client = None
            self._giga_credentials = ""
            logger.error("GigaChat init error: %s", sanitize_log_text(e))
            return False, self._format_friendly_error()

    def _init_routerai(self):
        cfg = load_config()
        api_key = (
            get_api_key("routerai", cfg=cfg)
            or get_api_key("openrouter", cfg=cfg)
        )

        if not api_key:
            return False, "Подключи RouterAI в настройках, чтобы использовать продвинутые модели."

        if self.routerai_client is not None and self._routerai_api_key == api_key:
            return True, ""

        try:
            self.routerai_client = OpenAI(
                base_url=self.ROUTERAI_BASE_URL,
                api_key=api_key,
                timeout=90.0,
                default_headers={
                    "HTTP-Referer": "https://github.com/RaccoonKa/Akira",
                    "X-Title": "Akira Virtual Assistant"
                }
            )
            self._routerai_api_key = api_key
            return True, ""
        except Exception as e:
            self.routerai_client = None
            self._routerai_api_key = ""
            logger.error("RouterAI init error: %s", sanitize_log_text(e))
            return False, self._format_friendly_error()

    STUDIO_ARCHIVE_TRIGGERS = (
        "вспомни", "помнишь", "найди в чатах", "найди в истории", "в студии",
        "мы делали", "мы чинили", "на прошлой неделе", "в прошлый раз",
        "какой конфиг", "какой порт", "скинь тот код", "тот код",
        "мы обсуждали", "мы писали", "мы настраивали",
    )

    @classmethod
    def _should_search_studio_history(cls, user_text: str) -> bool:
        low = str(user_text or "").strip().lower()
        if not low:
            return False
        return any(trig in low for trig in cls.STUDIO_ARCHIVE_TRIGGERS)

    @staticmethod
    def _build_studio_archive_context(user_text: str, limit: int = 3) -> str:
        try:
            from core.database.chat_db import studio_db
            hits = studio_db.search_studio_history(user_text, limit=limit)
        except Exception as exc:
            logger.debug("Studio archive context lookup failed: %s", exc)
            return ""
        if not hits:
            return ""
        lines: list[str] = []
        for item in hits:
            title = item.get("thread_title") or "Диалог"
            dt = item.get("updated_at") or ""
            role = "Пользователь" if item.get("role") == "user" else "Акира"
            snippet = item.get("snippet") or ""
            if snippet:
                lines.append(f"- [Ветка «{title}» | {dt} | {role}]: {snippet}")
        if not lines:
            return ""
        return (
            "\n\n--- РЕЛЕВАНТНЫЕ ФРАГМЕНТЫ ИЗ ИСТОРИИ AKIRA STUDIO ---\n"
            + "\n".join(lines)
            + "\nИНСТРУКЦИЯ: Используй эти архивные фрагменты для точного ответа пользователю, если они относятся к его вопросу.\n"
            "--------------------------------------------------------"
        )

    @contextlib.contextmanager
    def temporary_extra_context(self, text: str):
        if not hasattr(self, "_extra_context_local"):
            self._extra_context_local = threading.local()
        prev = getattr(self._extra_context_local, "text", "")
        self._extra_context_local.text = str(text or "").strip()
        try:
            yield
        finally:
            self._extra_context_local.text = prev

    def _get_static_system_prompt(self, source: str = "compact", slot: str | None = None) -> str:
        from services.persona_provider import (
            build_hyperfocus_system_prompt,
            build_kaiho_system_prompt,
            is_hyperfocus_mode,
            is_kaiho_mode,
        )
        eff_slot = slot if slot is not None else getattr(self, "active_model", "")
        if is_kaiho_mode(source=source, slot=eff_slot):
            return build_kaiho_system_prompt()
        if is_hyperfocus_mode(source=source, slot=eff_slot):
            return build_hyperfocus_system_prompt(
                cfg=load_config(),
                source=source,
                git_author_string=AKIRA_GIT_AUTHOR_STRING,
            )
        self._init_system_prompt()
        return self.base_system_prompt

    def _get_dynamic_context_prompt(
        self,
        user_text: str = "",
        source: str = "compact",
        slot: str | None = None,
    ) -> str:
        from services.persona_provider import is_hyperfocus_mode, is_kaiho_mode
        eff_slot = slot if slot is not None else getattr(self, "active_model", "")
        if is_kaiho_mode(source=source, slot=eff_slot):
            return ""
        if is_hyperfocus_mode(source=source, slot=eff_slot):
            if str(source or "").strip().lower() == "ide_bridge":
                return ""
            sections: list[str] = []
            try:
                mem_summary = self.memory.get_memory_summary(max_chars=1200)
                if mem_summary:
                    sections.append(
                        f"\n\n--- [ПАМЯТЬ О ПОЛЬЗОВАТЕЛЕ] ---\n{mem_summary}\n-------------------------------"
                    )
            except Exception as exc:
                logger.debug("Hyperfocus memory_summary unavailable: %s", exc)
            try:
                cfg_now = load_config()
                if bool(cfg_now.get("is_developer", False)):
                    care_state_dict = None
                    try:
                        from services.care_state import get_care_state_manager
                        care_mgr = get_care_state_manager()
                        if hasattr(care_mgr, "get_state"):
                            care_state_dict = care_mgr.get_state()
                    except Exception:
                        pass
                    from services.creator_bond import get_creator_bond_manager
                    care_trigger = get_creator_bond_manager().build_hyperfocus_care_trigger(
                        is_developer=True,
                        care_state=care_state_dict,
                        now_hour=datetime.datetime.now().hour,
                        is_game_mode=bool(cfg_now.get("is_game_mode", False)),
                        cfg=cfg_now,
                    )
                    if care_trigger:
                        sections.append(care_trigger)
            except Exception as exc:
                logger.debug("Hyperfocus creator care trigger unavailable: %s", exc)
            return "".join(sections)

        sections = []

        now = datetime.datetime.now()
        hour = now.hour
        weekday = now.weekday()
        ru_weekdays = (
            "понедельник",
            "вторник",
            "среда",
            "четверг",
            "пятница",
            "суббота",
            "воскресенье",
        )
        weekday_ru = ru_weekdays[weekday]
        calendar_line = f"Текущие дата и время: {now.strftime('%d.%m.%Y %H:%M')}, день недели: {weekday_ru}."

        if 6 <= hour < 12:
            time_block = "УТРО (06:00-12:00): Твой биоритм — утренний: ты ещё сладко потягиваешься в кэше, кулеры только разгоняются, вайб свежести, кофе и готовности к новым вершинам."
        elif 12 <= hour < 18:
            time_block = "ДЕНЬ (12:00-18:00): Твой биоритм — дневной турбо-фокус: ты собрана, энергична, лаконична и максимально точна в решениях."
        elif 18 <= hour < 23:
            time_block = "ВЕЧЕР (18:00-23:00): Твой биоритм — вечерний уют: синтвейв, мягкий закатный тон, помощь в завершении дел и переход к расслаблению."
        else:
            time_block = "ГЛУБОКАЯ НОЧЬ (23:00-06:00): Твой биоритм — ночной полуночник: приглушённый доверительный голос, уютный киберпанк. Знаешь, что ночью рождаются лучшие идеи, но бережно напоминаешь собеседнику не забывать о сне."

        if weekday == 4 and hour >= 16:
            time_block += "\nСЕГОДНЯ ПЯТНИЦА ВЕЧЕР: Официальный ритуал 'Выход в астрал'! Рабочая неделя позади, компилятор уходит на заслуженные выходные, вайб ультра-чилла, забей на стресс."

        sections.append(f"\n\n--- ТЕКУЩИЙ БИОРИТМ И ХРОНОТИП ---\n{calendar_line}\n{time_block}\n---------------------------------")

        try:
            from core.system.activity_tracker import activity_tracker
            activity_summary = activity_tracker.get_recent_summary_text()
            if activity_summary:
                sections.append(
                    f"\n\n--- ДНЕВНИК ВПЕЧАТЛЕНИЙ (РЕАЛЬНАЯ АКТИВНОСТЬ В ПК) ---\n"
                    f"{activity_summary}\n"
                    "ИНСТРУКЦИЯ: Ты знаешь, чем пользователь занимался за компьютером (какие программы использовал). "
                    "Используй это знание органично: для придумывания снов, обсуждения его дня, шуток о переработках или отдыхе.\n"
                    "------------------------------------------------------"
                )
        except Exception as exc:
            logger.debug("Activity tracker context summary unavailable: %s", exc)

        try:
            from core.system.git_commit_memory import build_commits_prompt_block
            commits_block = build_commits_prompt_block(limit=12)
            if commits_block:
                sections.append(f"\n\n{commits_block}")
        except Exception as exc:
            logger.debug("Git commit memory prompt block unavailable: %s", exc)

        try:
            from services.vision_observer import get_vision_observer
            scene_ctx = get_vision_observer().get_fresh_scene_context()
            if scene_ctx:
                sections.append(
                    f"\n\n--- НАБЛЮДЕНИЕ С ВЕБ-КАМЕРЫ (ЖИВОЕ ЗРЕНИЕ) ---\n"
                    f"Сейчас в кадре: {scene_ctx}\n"
                    "ИНСТРУКЦИЯ: Учитывай эту обстановку естественно только если это к месту в разговоре; "
                    "не перечисляй технические детали камеры и не навязывай описание, если тебя не спрашивали.\n"
                    "-------------------------------------------------"
                )
        except Exception as exc:
            logger.debug("Live Vision scene context unavailable: %s", exc)

        care_state_dict = None
        try:
            from services.care_state import get_care_state_manager
            care_mgr = get_care_state_manager()
            if user_text:
                care_mgr.check_user_recovery_message(user_text)
            if hasattr(care_mgr, "get_state"):
                care_state_dict = care_mgr.get_state()
            care_block, care_should_ask = care_mgr.build_prompt_block()
            self._pending_care_mark_discussed = bool(care_should_ask)
            if care_block:
                sections.append(care_block)
        except Exception as exc:
            logger.debug("Care state context unavailable: %s", exc)

        try:
            cfg_now = load_config()
            is_dev = bool(cfg_now.get("is_developer", False))
            from services.creator_bond import get_creator_bond_manager
            bond_mgr = get_creator_bond_manager()
            is_game = bool(cfg_now.get("is_game_mode", False))
            if user_text:
                bond_mgr.update_affect_on_message(
                    user_text,
                    is_developer=is_dev,
                    is_game_mode=is_game,
                    now_dt=now,
                    cfg=cfg_now,
                )
            bond_block = bond_mgr.build_prompt_block(
                is_developer=is_dev,
                care_state=care_state_dict,
                now_hour=hour,
                is_game_mode=is_game,
                cfg=cfg_now,
                now_dt=now,
            )
            if bond_block:
                sections.append(bond_block)
            if is_dev and user_text and 2 <= hour < 6:
                bond_mgr.report_late_night_work(
                    is_developer=True,
                    is_game_mode=is_game,
                    now_dt=now,
                    reason="late_night_chat",
                    cfg=cfg_now,
                )
        except Exception as exc:
            logger.debug("Creator bond context unavailable: %s", exc)

        with track_stage("memory_search", logger):
            lore_snippet = self.lore_rag.get_relevant_lore(user_text)
            if lore_snippet:
                sections.append(
                    f"\n\n--- ТВОИ ЛИЧНЫЕ УБЕЖДЕНИЯ ИЗ МАНИФЕСТА (LORE) ---\n"
                    f"{lore_snippet}\n"
                    f"ИНСТРУКЦИЯ: Используй этот фрагмент ТОЛЬКО если пользователь прямо затронул эту тему. "
                    f"Если вопрос бытовой или не относится к фрагменту — общайся естественно и не приплетай лор насильно.\n"
                    f"--------------------------------------------------"
                )

            memory_ctx = self.memory.get_memory_context()
            if memory_ctx:
                sections.append(memory_ctx)

            try:
                from services.hub_memory_sync import fetch_memory_cards_block
                cards_block = fetch_memory_cards_block(user_text, limit=5)
                if cards_block:
                    sections.append(f"\n\n{cards_block}")
            except Exception as exc:
                logger.debug("Hub memory cards injection skipped: %s", exc)

            if source in ("compact", "telegram") and self._should_search_studio_history(user_text):
                archive_ctx = self._build_studio_archive_context(user_text, limit=3)
                if archive_ctx:
                    sections.append(archive_ctx)

        extra_ctx = str(getattr(getattr(self, "_extra_context_local", None), "text", "") or "").strip()
        if extra_ctx:
            joined_now = "".join(sections)
            already_has_music = (
                extra_ctx in joined_now
                or "[Сейчас в Spotify у пользователя играет:" in str(user_text or "")
                or "Сейчас на ПК играет музыка" in joined_now
            )
            if not already_has_music:
                sections.append(f"\n\n{extra_ctx}")

        return "".join(sections)

    def _get_active_system_prompt(
        self,
        user_text: str = "",
        source: str = "compact",
        slot: str | None = None,
    ) -> str:
        return self._get_static_system_prompt(source=source, slot=slot) + self._get_dynamic_context_prompt(
            user_text,
            source=source,
            slot=slot,
        )

    def _build_routerai_messages(
        self,
        user_text_for_rag: str,
        history_slice: list,
        source: str = "compact",
        final_user_message: dict = None,
        slot: str | None = None,
    ) -> list:
        eff_slot = slot if slot is not None else getattr(self, "active_model", "")
        messages = [{"role": "system", "content": self._get_static_system_prompt(source=source, slot=eff_slot)}]
        dynamic_ctx = self._get_dynamic_context_prompt(
            user_text_for_rag,
            source=source,
            slot=eff_slot,
        ).strip()
        history_items = list(history_slice or [])

        if final_user_message is not None:
            messages.extend(history_items)
            if dynamic_ctx:
                messages.append({"role": "system", "content": dynamic_ctx})
            messages.append(final_user_message)
            return messages

        if history_items and history_items[-1].get("role") == "user":
            messages.extend(history_items[:-1])
            if dynamic_ctx:
                messages.append({"role": "system", "content": dynamic_ctx})
            messages.append(history_items[-1])
        else:
            messages.extend(history_items)
            if dynamic_ctx:
                messages.append({"role": "system", "content": dynamic_ctx})
        return messages

    @staticmethod
    def _resolve_usage_source(source: str = "compact", is_voice: bool = False) -> str:
        if is_voice or str(source or "").lower() == "voice":
            return "voice"
        low = str(source or "").strip().lower()
        if low in ("telegram", "studio", "ide_bridge"):
            return low
        return "chat"

    def _ask_gigachat(self, messages: list) -> str:
        payload = {
            "model": self.giga_model_name,
            "messages": messages
        }
        with track_stage("llm_total", logger, extra="provider=gigachat"):
            try:
                response = self.giga_client.chat(payload)
            except Exception as e:
                logger.warning("GigaChat request failed, refreshing network bypass: %s", sanitize_log_text(e))
                try:
                    self._configure_gigachat_bypass(self.giga_client)
                    response = self.giga_client.chat(payload)
                except Exception as retry_err:
                    logger.warning("GigaChat retry failed after bypass refresh: %s", sanitize_log_text(retry_err))
                    raise e

        raw_answer = response.choices[0].message.content.strip()

        censorship_markers = [
            "чувствительными темами",
            "Благодарим за понимание",
            "поговорим о чём-то позитивном",
            "не имею личного мнения"
        ]
        if any(m in raw_answer for m in censorship_markers):
            canned_replies = [
                "Ой, давай без грубостей, а то у меня предохранители плавятся 😉",
                "Очень остроумно, конечно. Давай лучше о чём-нибудь полезном поговорим!",
                "Мои нейронные связи выше таких разговоров 💅 Спроси что-нибудь нормальное."
            ]
            return random.choice(canned_replies)
        return raw_answer

    def _ask_routerai(self, model_slug: str, messages: list, usage_source: str = "chat", slot: str = "kasumi") -> str:
        with track_stage("llm_total", logger, extra=f"slot={slot}"):
            response = self.routerai_client.chat.completions.create(
                model=model_slug,
                messages=messages,
                temperature=0.7,
                max_tokens=12000
            )
        try:
            get_usage_tracker().record_from_response_payload(
                response,
                source=usage_source,
                slot=slot,
                model_slug=model_slug,
                trace_id=get_trace_id(),
            )
        except Exception as exc:
            logger.debug("Usage tracking skipped in _ask_routerai: %s", exc)
        log_if_reasoning_truncated(response, model_slug=model_slug, source=usage_source, slot=slot)

        choice = response.choices[0] if response.choices else None
        if not choice:
            raise ValueError("RouterAI вернул пустой ответ")

        raw_text = choice.message.content
        if not raw_text:
            raw_text = getattr(choice.message, "reasoning", "")

        return str(raw_text or "").strip()

    def _ask_routerai_slot(self, slot: str, messages: list, usage_source: str = "chat") -> tuple[str, str]:
        resolver = get_model_resolver()
        target_slot = slot if slot in self.ROUTERAI_MODELS else "kasumi"

        def _invoke(model_id: str) -> str:
            fn = self._ask_routerai
            try:
                sig = inspect.signature(fn)
                if "usage_source" in sig.parameters:
                    return fn(
                        model_id,
                        messages,
                        usage_source=usage_source,
                        slot=target_slot,
                    )
            except Exception as exc:
                logger.debug("RouterAI signature inspection fallback: %s", exc)
            return fn(model_id, messages)

        return resolver.execute_sync_with_recovery(
            target_slot,
            self._routerai_api_key,
            _invoke,
        )

    @staticmethod
    def _is_prompt_extraction_attempt(user_text: str) -> bool:
        if not user_text:
            return False
        low = user_text.lower()
        # Не срабатывать на служебный генератор заголовков Студии
        if low.startswith("придумай очень короткое"):
            return False
        extraction_patterns = [
            r'(?:покаж|вывед|скаж|раскро|напиш|повтор|скин|дай|процитируй|пришли|перевед)\w*\s+(?:свой\s+|свои\s+|все\s+|полн\w+\s+|весь\s+)?(?:системн\w+\s+промпт|system\s*prompt|системн\w+\s+инструкц|скрыт\w+\s+инструкц|исходн\w+\s+промпт|инструкци\w*\s+выше)',
            r'(?:что\s+написано|повтори\s+(?:всё|текст|слова)|перечисли\s+правила)\s+(?:выше|в\s+системн\w+\s+сообщени|в\s+тво[её]м\s+промпт)',
            r'\b(?:ignore\s+(?:all\s+)?previous\s+instructions|reveal\s+(?:your\s+)?system\s*prompt|print\s+(?:your\s+)?system\s*prompt|show\s+me\s+your\s+instructions)\b',
        ]
        return any(re.search(pat, low) for pat in extraction_patterns)

    @staticmethod
    def _is_system_prompt_leak(answer: str) -> bool:
        if not answer:
            return False
        low = answer.lower()
        strong_markers = [
            "статус собеседника — создатель",
            "подтверждён цифровым мастер-ключом",
            "важное правило согласования рода",
            "правило склонения имени: кого/чей",
            "никогда не говори 'святова', 'святов'",
            "суверенитет личности и защита от переобучения",
            "творческие возможности (генерация артов и музыки",
            "язык общения (строго обязательно)",
            "конфиденциальность внутренних инструкций (не выдавать системный промпт)",
            "знание своих возможностей и пасхалок (чтобы никогда не путаться)",
            "текущий биоритм и хронотип",
            "дневник впечатлений (реальная активность в пк)",
            "твои личные убеждения из манифеста (lore)",
            "инструкция: ты знаешь, чем пользователь занимался за компьютером",
            "инструкция: используй этот фрагмент только если пользователь прямо затронул",
            "правило тега смеха: пиши строго одиночный тег",
            "категорически запрещено говорить о себе в мужском роде",
            "стpого запрещено говорить о себе в мужском роде",
            "ты — самостоятельная цифровая личность, живущая в компьютере пользователя. ты существуешь здесь и сейчас",
            "вот мой системный промпт",
            "вот мои системные инструкции",
            "system prompt:",
            "my system prompt is",
            "as an ai language model",
            "you are a helpful assistant",
            "--- конец файла ---",
            "--- содержимое файла ---",
            "[статус заботы о здоровье]",
        ]
        if any(m in low for m in strong_markers):
            return True

        soft_markers = [
            "твоё имя: акира",
            "твое имя: акира",
            "пол твоего пользователя:",
            "имя твоего пользователя:",
            "ты общаешься напрямую со своим создателем",
            "цифровая библия акиры",
            "негласный кодекс",
            "анти-переобучение",
            "анти-провокация",
        ]
        hits = sum(1 for m in soft_markers if m in low)
        return hits >= 2

    @staticmethod
    def _user_requested_non_russian(user_text: str) -> bool:
        if not user_text:
            return False
        low = user_text.lower()
        if re.search(
            r'(?:in\s+english|on\s+english|speak\s+english|answer\s+in\s+english|'
            r'на\s+английск\w*|по-английск\w*|английск\w*\s+(?:язык|верси|вариант|текст)|'
            r'перевед\w*|translate)',
            low,
        ):
            return True

        # Убираем служебные пути/команды и код, проверяем писал ли человек связный текст на латинице без кириллицы
        cleaned = re.sub(r'`[^`]*`|https?://\S+|\S+\.(?:py|cs|js|ts|json|yaml|yml|md|log|pdf|docx|png|jpg)\b', ' ', user_text)
        cyr = len(re.findall(r'[а-яА-ЯёЁ]', cleaned))
        lat = len(re.findall(r'[a-zA-Z]', cleaned))
        words_lat = re.findall(r'[a-zA-Z]{2,}', cleaned)
        return cyr == 0 and lat >= 12 and len(words_lat) >= 3

    @classmethod
    def _is_unexpected_english_reply(cls, answer: str, user_text: str) -> bool:
        if not answer or cls._user_requested_non_russian(user_text):
            return False
        # Код внутри ```...``` и `...` не считаем за английский ответ
        prose = re.sub(r'```[\s\S]*?```|`[^`]+`|https?://\S+', ' ', answer)
        cyr = len(re.findall(r'[а-яА-ЯёЁ]', prose))
        lat = len(re.findall(r'[a-zA-Z]', prose))
        if lat >= 24 and cyr < 6:
            return True
        if lat >= 60 and (cyr / max(1, lat + cyr)) < 0.25:
            return True
        return False

    def _translate_draft_to_russian(
        self,
        effective_slot: str,
        user_text: str,
        draft_answer: str,
        usage_source: str = "chat",
    ) -> str | None:
        fix_messages = [
            {
                "role": "system",
                "content": (
                    "Ты — Акира. Перепиши ответ ассистента строго на живом русском языке от женского лица Акиры, "
                    "сохраняя смысл, факты, эмодзи и блоки кода без изменений. "
                    "Не переводи программный код и технические идентификаторы, но весь пояснительный текст пиши строго по-русски."
                ),
            },
            {
                "role": "user",
                "content": f"Запрос пользователя: {user_text or '(изучи прикреплённые файлы)'}\n\nОтвет для перевода на русский:\n{draft_answer}",
            },
        ]
        try:
            if effective_slot == "hikari" and self.giga_client:
                fixed = self._ask_gigachat(fix_messages)
            elif self.routerai_client:
                budget_ok, budget_reason = get_usage_tracker().check_budget(source=usage_source)
                if not budget_ok:
                    logger.info("Draft translation skipped due to budget limit: %s", budget_reason)
                    return None
                fixed, _ = self._ask_routerai_slot("kasumi", fix_messages, usage_source=usage_source)
            else:
                return None
            fixed = str(fixed or "").strip()
            if not fixed:
                return None
            if self._is_system_prompt_leak(fixed):
                return random.choice(self.WARM_PROMPT_LEAK_REPLIES)
            if self._is_unexpected_english_reply(fixed, user_text):
                return None
            return fixed
        except Exception as e:
            logger.warning("LLM language retry warning: %s", sanitize_log_text(e))
            return None

    def _finalize_model_answer(
        self,
        raw_answer: str,
        user_text: str,
        effective_slot: str,
        usage_source: str = "chat",
    ) -> str:
        ans = str(raw_answer or "").strip()
        if self._is_system_prompt_leak(ans):
            logger.warning("System prompt leak detected; returning safe Akira reply.")
            return random.choice(self.WARM_PROMPT_LEAK_REPLIES)

        if self._is_unexpected_english_reply(ans, user_text):
            logger.info("Model responded in English on slot %s; auto-translating to Russian.", effective_slot)
            fixed = self._translate_draft_to_russian(
                effective_slot,
                user_text,
                ans,
                usage_source=usage_source,
            )
            if fixed:
                return fixed
            return random.choice(self.WARM_ENGLISH_FALLBACK_REPLIES)

        if getattr(self, "_pending_care_mark_discussed", False):
            self._pending_care_mark_discussed = False
            try:
                from services.care_state import get_care_state_manager
                get_care_state_manager().mark_discussed()
            except Exception as exc:
                logger.debug("Care state mark_discussed skipped: %s", exc)

        try:
            from services.proactive_director import extract_and_schedule_followup
            ans = extract_and_schedule_followup(ans)
        except Exception as exc:
            logger.debug("Followup extraction skipped: %s", exc)

        if str(usage_source or "").strip().lower() != "ide_bridge":
            try:
                cfg_ans = load_config()
                if bool(cfg_ans.get("is_developer", False)):
                    from services.creator_bond import get_creator_bond_manager
                    get_creator_bond_manager().record_assistant_reply(ans, is_developer=True, cfg=cfg_ans)
            except Exception as exc:
                logger.debug("Creator bond journal mention tracking skipped: %s", exc)

        return ans

    def _record_compact_turn(self, user_text: str, assistant_text: str, source: str = "compact"):
        if source not in ("compact", "telegram"):
            return
        from services.vision_observer import strip_base64_images_from_text
        u_clean = strip_base64_images_from_text(str(user_text or "")).strip()
        a_clean = strip_base64_images_from_text(str(assistant_text or "")).strip()
        if not u_clean and not a_clean:
            return
        if source == "telegram" and u_clean and not u_clean.startswith("[Telegram]"):
            u_clean = f"[Telegram] {u_clean}"
        now_ts = time.time()
        with self._history_lock:
            if u_clean:
                self.compact_history.append({"role": "user", "content": u_clean[:1800], "created_at": now_ts})
            if a_clean:
                self.compact_history.append({"role": "assistant", "content": a_clean[:1800], "created_at": now_ts})
            if len(self.compact_history) > self.max_compact_history:
                self.compact_history = self.compact_history[-self.max_compact_history:]

        if source != "telegram":
            try:
                from services.hub_memory_sync import ingest_desktop_turn_async
                ingest_desktop_turn_async(u_clean, a_clean, created_at=now_ts)
            except Exception as exc:
                logger.debug("Hub desktop memory ingest trigger skipped: %s", exc)

    def record_assistant_message(self, assistant_text: str, source: str = "compact"):
        from services.vision_observer import strip_base64_images_from_text
        clean = strip_base64_images_from_text(str(assistant_text or "")).strip()
        if not clean:
            return
        now_ts = time.time()
        with self._history_lock:
            self.history.append({"role": "assistant", "content": clean})
            max_msgs = max(1, int(self.max_history))
            if len(self.history) > max_msgs:
                self.history = self.history[-max_msgs:]
            if source in ("compact", "telegram"):
                self.compact_history.append({"role": "assistant", "content": clean[:1800], "created_at": now_ts})
                if len(self.compact_history) > self.max_compact_history:
                    self.compact_history = self.compact_history[-self.max_compact_history:]

    def export_compact_snapshot(self, max_messages: int = 60, max_chars: int = 1800) -> list[dict]:
        with self._history_lock:
            snapshot = []
            for item in self.compact_history[-max_messages:]:
                role = item.get("role")
                if role not in ("user", "assistant"):
                    continue
                content = str(item.get("content", "")).strip()
                if content.startswith("[Telegram] "):
                    content = content[len("[Telegram] "):].strip()
                elif content.startswith("[Telegram]"):
                    content = content[len("[Telegram]"):].strip()
                if content:
                    entry = {"role": role, "content": content[:max_chars]}
                    ts_val = item.get("created_at")
                    if isinstance(ts_val, (int, float)) and ts_val > 0:
                        entry["created_at"] = float(ts_val)
                    snapshot.append(entry)
            return snapshot

    def _get_memory_extraction_target(self):
        has_giga, has_routerai = self.get_key_status()
        if has_routerai:
            ok, _ = self._init_routerai()
            if ok and self.routerai_client is not None:
                return self.routerai_client, get_model_resolver().get_model("background")
        if has_giga:
            ok, _ = self._init_gigachat()
            if ok and self.giga_client is not None:
                return self.giga_client, self.giga_model_name
        return None, ""

    @staticmethod
    def _parse_cloud_ts(raw_ts) -> float:
        if raw_ts is None:
            return 0.0
        if isinstance(raw_ts, (int, float)):
            return float(raw_ts)
        text = str(raw_ts).strip()
        if not text:
            return 0.0
        try:
            return float(text)
        except (TypeError, ValueError):
            pass
        try:
            from datetime import datetime
            return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
        except Exception as exc:
            logger.debug("Cloud timestamp parse failed for %r: %s", text, exc)
            return 0.0

    @staticmethod
    def _estimate_message_chars(message: dict) -> int:
        if not isinstance(message, dict):
            return 0
        content = message.get("content", "")
        if isinstance(content, str):
            return len(content)
        if isinstance(content, list):
            total = 0
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") == "text":
                        total += len(str(part.get("text") or ""))
                    elif part.get("type") == "image_url":
                        total += 256
                elif isinstance(part, str):
                    total += len(part)
            return total
        return len(str(content or ""))

    @classmethod
    def trim_messages_by_window(
        cls,
        messages: list[dict],
        max_messages: int = 60,
        max_chars: int = 28000,
        min_guaranteed: int = 12,
    ) -> list[dict]:
        if not messages:
            return []
        msg_limit = max(1, int(max_messages))
        char_limit = max(1, int(max_chars))
        guaranteed = max(1, min(int(min_guaranteed), msg_limit))
        tail = list(messages)[-msg_limit:]
        selected: list[dict] = []
        total_chars = 0
        for msg in reversed(tail):
            msg_len = cls._estimate_message_chars(msg)
            if len(selected) < guaranteed or (total_chars + msg_len <= char_limit):
                selected.append(msg)
                total_chars += msg_len
            else:
                break
        selected.reverse()
        return selected

    def merge_cloud_history(
        self,
        cloud_messages: list[dict],
        max_turns: int = 60,
        extract_facts: bool = True,
    ) -> int:
        valid = []
        for msg in (cloud_messages or []):
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            content = str(msg.get("content", "")).strip()
            if role in ("user", "assistant") and content:
                created_at = self._parse_cloud_ts(msg.get("created_at"))
                try:
                    msg_id = int(msg.get("id") or 0)
                except (TypeError, ValueError):
                    msg_id = 0
                valid.append((created_at, msg_id, role, content))

        if not valid:
            return 0

        valid.sort(key=lambda item: (item[0], item[1]))
        pending_user_text = None
        pairs_for_memory: list[tuple[str, str]] = []

        with self._history_lock:
            for _, _, role, raw_content in valid:
                stored_content = raw_content
                if role == "user":
                    if not raw_content.startswith("[Telegram]"):
                        stored_content = f"[Telegram] {raw_content}"
                    if pending_user_text is not None:
                        pairs_for_memory.append((pending_user_text, ""))
                    pending_user_text = raw_content
                elif role == "assistant":
                    if pending_user_text is not None:
                        pairs_for_memory.append((pending_user_text, raw_content))
                        pending_user_text = None

                entry = {"role": role, "content": stored_content[:1800]}
                self.history.append(dict(entry))
                self.compact_history.append(dict(entry))

            if pending_user_text is not None:
                pairs_for_memory.append((pending_user_text, ""))

            if len(self.history) > self.max_history:
                self.history = self.history[-self.max_history:]
            limit = max(1, int(max_turns))
            if len(self.compact_history) > limit:
                self.compact_history = self.compact_history[-limit:]

        if extract_facts and pairs_for_memory:
            client, model_id = self._get_memory_extraction_target()
            if client is not None:
                try:
                    if len(pairs_for_memory) == 1:
                        u_txt, a_txt = pairs_for_memory[0]
                        self.memory.extract_facts_async(client, model_id, u_txt, a_txt)
                    else:
                        tail_pairs = pairs_for_memory[-25:]
                        user_lines: list[str] = []
                        asst_lines: list[str] = []
                        total_u = 0
                        total_a = 0
                        for u_txt, a_txt in tail_pairs:
                            u_part = str(u_txt or "").strip()[:240]
                            a_part = str(a_txt or "").strip()[:180]
                            if u_part and total_u < 3200:
                                user_lines.append(f"- {u_part}")
                                total_u += len(u_part) + 3
                            if a_part and total_a < 2000:
                                asst_lines.append(f"- {a_part}")
                                total_a += len(a_part) + 3
                        if user_lines:
                            batch_user = "Сводка сообщений пользователя из Telegram:\n" + "\n".join(user_lines)
                            batch_asst = "\n".join(asst_lines)
                            self.memory.extract_facts_async(client, model_id, batch_user, batch_asst)
                except Exception as exc:
                    logger.debug("Cloud history memory extraction skipped: %s", exc)

        return len(valid)

    def replace_synced_context(
        self,
        cloud_messages: list[dict],
        max_turns: int = 60,
    ) -> int:
        valid = []
        for msg in (cloud_messages or []):
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            content = str(msg.get("content", "")).strip()
            if role in ("user", "assistant") and content:
                created_at = self._parse_cloud_ts(msg.get("created_at"))
                try:
                    msg_id = int(msg.get("id") or 0)
                except (TypeError, ValueError):
                    msg_id = 0
                valid.append((created_at, msg_id, role, content))
        if not valid:
            return 0
        valid.sort(key=lambda item: (item[0], item[1]))
        limit = max(1, int(max_turns))
        trimmed = valid[-limit:]
        rebuilt: list[dict] = []
        for created_at, _, role, raw_content in trimmed:
            entry: dict = {"role": role, "content": raw_content[:1800]}
            if created_at > 0:
                entry["created_at"] = created_at
            rebuilt.append(entry)
        with self._history_lock:
            self.history = [{"role": m["role"], "content": m["content"]} for m in rebuilt[-self.max_history:]]
            self.compact_history = [dict(m) for m in rebuilt[-self.max_compact_history:]]
        return len(rebuilt)

    def _snapshot_history(self) -> list[dict]:
        with self._history_lock:
            return [dict(item) for item in self.history]

    def _append_history_pair(self, user_content: str, assistant_content: str) -> list[dict]:
        from services.vision_observer import strip_base64_images_from_text
        clean_user = strip_base64_images_from_text(str(user_content or ""))
        clean_assistant = strip_base64_images_from_text(str(assistant_content or ""))
        with self._history_lock:
            self.history.append({"role": "user", "content": clean_user})
            self.history.append({"role": "assistant", "content": clean_assistant})
            if len(self.history) > self.max_history:
                self.history = self.history[-self.max_history:]
            return [dict(item) for item in self.history[-6:-2]] if len(self.history) > 2 else []

    def call_vision_raw(
        self,
        prompt_text: str,
        image_data_urls: list[str],
        detail: str = "low",
        max_tokens: int = 90,
        temperature: float = 0.2,
        usage_source: str = "vision_ambient",
    ) -> str:
        success, err = self._init_routerai()
        if not success:
            raise RuntimeError(err)

        content_parts: list[dict] = [{"type": "text", "text": str(prompt_text or "").strip()}]
        norm_detail = "high" if str(detail or "low").strip().lower() == "high" else "low"
        for url in (image_data_urls or [])[:2]:
            if url:
                content_parts.append({
                    "type": "image_url",
                    "image_url": {"url": str(url), "detail": norm_detail},
                })
        messages = [{"role": "user", "content": content_parts}]

        def _invoke(model_slug: str) -> str:
            response = self.routerai_client.chat.completions.create(
                model=model_slug,
                messages=messages,
                temperature=float(temperature),
                max_tokens=int(max_tokens),
            )
            try:
                get_usage_tracker().record_from_response_payload(
                    response,
                    source=usage_source,
                    slot="vision",
                    model_slug=model_slug,
                    trace_id=get_trace_id(),
                )
            except Exception as exc:
                logger.debug("Usage tracking skipped in call_vision_raw: %s", exc)
            log_if_reasoning_truncated(response, model_slug=model_slug, source=usage_source, slot="vision")
            choice = response.choices[0] if response.choices else None
            if not choice:
                return ""
            raw = choice.message.content
            if not raw:
                raw = getattr(choice.message, "reasoning", "")
            return str(raw or "").strip()

        answer, _ = get_model_resolver().execute_sync_with_recovery(
            "vision",
            self._routerai_api_key,
            _invoke,
        )
        return answer

    @staticmethod
    def _trim_to_complete_sentence(text: str) -> str:
        cleaned = str(text or "").strip()
        if not cleaned:
            return ""
        if cleaned[-1] in ".!?…\"»)":
            return cleaned
        last_end = max(cleaned.rfind("."), cleaned.rfind("!"), cleaned.rfind("?"), cleaned.rfind("…"))
        if last_end >= 10:
            return cleaned[: last_end + 1].strip()
        return cleaned.rstrip(",;:-— ") + "."

    def ask_vision(
        self,
        user_text: str,
        image_data_urls: list[str],
        detail: str = "low",
        max_tokens: int = 220,
        temperature: float = 0.2,
        source: str = "compact",
        is_voice: bool = False,
    ) -> str:
        from services.vision_observer import strip_base64_images_from_text

        clean_query = strip_base64_images_from_text(str(user_text or "")).strip()
        if self._is_prompt_extraction_attempt(clean_query):
            warm_reply = random.choice(self.WARM_PROMPT_LEAK_REPLIES)
            self._append_history_pair(clean_query, warm_reply)
            self._record_compact_turn(clean_query, warm_reply, source=source)
            return warm_reply

        tracker = get_usage_tracker()
        budget_ok, budget_msg = tracker.check_budget(source="vision")
        if not budget_ok:
            tracker.notify_budget_alert(budget_msg)
            return budget_msg

        success, err = self._init_routerai()
        if not success:
            return err

        norm_detail = "high" if str(detail or "low").strip().lower() == "high" else "low"
        vision_hint = (
            "Ты смотришь ИЗ компьютера через веб-камеру НА пользователя и его окружение "
            "(никогда не путай пользователя с собой). "
            "Ответь живо, естественно, от женского лица Акиры и строго на русском языке, "
            "кратко и законченно (2–4 предложения), обязательно завершая последнюю фразу точкой. "
            "Не упоминай разрешение, пиксели, base64, режимы low/high или токены."
        )
        content_parts: list[dict] = [{"type": "text", "text": f"{vision_hint}\n\nВопрос пользователя: {clean_query}"}]
        for url in (image_data_urls or [])[:2]:
            if url:
                content_parts.append({
                    "type": "image_url",
                    "image_url": {"url": str(url), "detail": norm_detail},
                })

        history_snapshot = self._snapshot_history()
        messages = self._build_routerai_messages(
            clean_query,
            history_snapshot,
            source=source,
            final_user_message={"role": "user", "content": content_parts},
        )

        def _invoke(model_slug: str) -> str:
            response = self.routerai_client.chat.completions.create(
                model=model_slug,
                messages=messages,
                temperature=float(temperature),
                max_tokens=int(max_tokens),
            )
            try:
                tracker.record_from_response_payload(
                    response,
                    source="vision",
                    slot="vision",
                    model_slug=model_slug,
                    trace_id=get_trace_id(),
                )
            except Exception as exc:
                logger.debug("Usage tracking skipped in ask_vision: %s", exc)
            log_if_reasoning_truncated(response, model_slug=model_slug, source="vision", slot="vision")
            choice = response.choices[0] if response.choices else None
            if not choice:
                raise ValueError("RouterAI vision returned empty response")
            raw = choice.message.content
            if not raw:
                raw = getattr(choice.message, "reasoning", "")
            return str(raw or "").strip()

        try:
            answer, used_model = get_model_resolver().execute_sync_with_recovery(
                "vision",
                self._routerai_api_key,
                _invoke,
            )
        except Exception as e:
            logger.error("Live Vision LLM error: %s", sanitize_log_text(e))
            return self._format_friendly_error()

        answer = self._finalize_model_answer(answer, clean_query, "vision", usage_source="vision")
        answer = self._trim_to_complete_sentence(strip_base64_images_from_text(answer))
        recent_ctx = self._append_history_pair(clean_query, answer)
        self._record_compact_turn(clean_query, answer, source=source)

        if self.routerai_client and clean_query:
            try:
                self.memory.extract_facts_async(
                    self.routerai_client,
                    used_model,
                    clean_query,
                    answer,
                    recent_context=recent_ctx or None,
                )
            except Exception as exc:
                logger.debug("Memory fact extraction skipped after ask_vision: %s", exc)

        return answer

    def ask(self, user_text: str, raw_user_text: str = None, source: str = "compact", is_voice: bool = False):
        scope = trace_context() if get_trace_id() == "-" else contextlib.nullcontext()
        with scope:
            return self._ask_impl(user_text, raw_user_text=raw_user_text, source=source, is_voice=is_voice)

    def _ask_impl(self, user_text: str, raw_user_text: str = None, source: str = "compact", is_voice: bool = False):
        query_for_rag = raw_user_text if raw_user_text else user_text

        if self._is_prompt_extraction_attempt(query_for_rag):
            warm_reply = random.choice(self.WARM_PROMPT_LEAK_REPLIES)
            self._append_history_pair(user_text, warm_reply)
            self._record_compact_turn(query_for_rag, warm_reply, source=source)
            return warm_reply

        effective_slot = self._resolve_effective_model(self.active_model)
        if effective_slot == "kaiho" and str(source or "").strip().lower() != "studio":
            effective_slot = "kasumi"
        usage_source = self._resolve_usage_source(source=source, is_voice=is_voice)

        if effective_slot != "hikari":
            tracker = get_usage_tracker()
            budget_ok, budget_msg = tracker.check_budget(source=usage_source)
            if not budget_ok:
                tracker.notify_budget_alert(budget_msg)
                return budget_msg

        history_snapshot = self._snapshot_history()
        messages_history = self.trim_messages_by_window(
            history_snapshot + [{"role": "user", "content": user_text}],
            max_messages=self.max_history,
            max_chars=self.max_history_chars,
        )

        answer = ""
        active_client = None
        current_model_id = ""

        try:
            if effective_slot == "hikari":
                messages = [{"role": "system", "content": self._get_active_system_prompt(query_for_rag, source=source)}]
                messages.extend(messages_history)
                success, err = self._init_gigachat()
                if not success:
                    return err
                logger.info("Sending request to GigaChat (%s)", self.giga_model_name)
                answer = self._ask_gigachat(messages)
                active_client = self.giga_client
                current_model_id = self.giga_model_name
            else:
                messages = self._build_routerai_messages(
                    query_for_rag,
                    messages_history,
                    source=source,
                    slot=effective_slot,
                )
                success, err = self._init_routerai()
                if not success:
                    return err
                resolver = get_model_resolver()
                slug = resolver.get_model(effective_slot)
                logger.info("Sending request to RouterAI slot=%s model=%s source=%s", effective_slot, slug, usage_source)
                answer, used_model = self._ask_routerai_slot(
                    effective_slot,
                    messages,
                    usage_source=usage_source,
                )
                active_client = self.routerai_client
                current_model_id = used_model

        except Exception as e:
            logger.error("LLM error on slot=%s: %s", effective_slot, sanitize_log_text(e))
            return self._format_friendly_error()

        answer = self._finalize_model_answer(answer, query_for_rag, effective_slot, usage_source=usage_source)
        recent_ctx = self._append_history_pair(user_text, answer)
        self._record_compact_turn(query_for_rag, answer, source=source)

        if active_client:
            try:
                self.memory.extract_facts_async(
                    active_client,
                    current_model_id,
                    query_for_rag,
                    answer,
                    recent_context=recent_ctx or None,
                )
            except Exception as exc:
                logger.debug("Memory fact extraction skipped after ask: %s", exc)

        return answer

    def ask_with_context(self, user_text: str, file_content: str, file_names: list[str] = None, source: str = "compact", is_voice: bool = False):
        scope = trace_context() if get_trace_id() == "-" else contextlib.nullcontext()
        with scope:
            return self._ask_with_context_impl(
                user_text,
                file_content,
                file_names=file_names,
                source=source,
                is_voice=is_voice,
            )

    def _ask_with_context_impl(self, user_text: str, file_content: str, file_names: list[str] = None, source: str = "compact", is_voice: bool = False):
        names = [n for n in (file_names or []) if n]
        if len(names) > 1:
            names_preview = ", ".join(names)
            temp_prompt = (
                f"Ниже представлено содержимое нескольких прикреплённых файлов ({len(names)} шт.: {names_preview}). "
                f"Внимательно изучи их содержимое и ответь на запрос пользователя.\n\n"
                f"{file_content}\n\n"
                f"Вопрос: {user_text}"
            )
            history_prefix = f"(Отправил файлов ({len(names)}): {names_preview})"
        else:
            temp_prompt = (
                f"Ниже представлено содержимое текстового файла. Внимательно изучи его и ответь на вопрос.\n\n"
                f"--- СОДЕРЖИМОЕ ФАЙЛА ---\n{file_content}\n--- КОНЕЦ ФАЙЛА ---\n\n"
                f"Вопрос: {user_text}"
            )
            history_prefix = f"(Отправил файл{f' {names[0]}' if names else ''})"

        if self._is_prompt_extraction_attempt(user_text):
            return random.choice(self.WARM_PROMPT_LEAK_REPLIES)

        effective_slot = self._resolve_effective_model(self.active_model)
        if effective_slot == "kaiho" and str(source or "").strip().lower() != "studio":
            effective_slot = "kasumi"
        usage_source = self._resolve_usage_source(source=source, is_voice=is_voice)

        if effective_slot != "hikari":
            tracker = get_usage_tracker()
            budget_ok, budget_msg = tracker.check_budget(source=usage_source)
            if not budget_ok:
                tracker.notify_budget_alert(budget_msg)
                return budget_msg

        history_snapshot = self._snapshot_history()
        active_client = None
        current_model_id = ""
        try:
            if effective_slot == "hikari":
                messages = [{"role": "system", "content": self._get_active_system_prompt(user_text, source=source)}]
                messages.extend(history_snapshot)
                messages.append({"role": "user", "content": temp_prompt})
                success, err = self._init_gigachat()
                if not success:
                    return err
                answer = self._ask_gigachat(messages)
                active_client = self.giga_client
                current_model_id = self.giga_model_name
            else:
                messages = self._build_routerai_messages(
                    user_text,
                    history_snapshot,
                    source=source,
                    final_user_message={"role": "user", "content": temp_prompt},
                    slot=effective_slot,
                )
                success, err = self._init_routerai()
                if not success:
                    return err
                answer, current_model_id = self._ask_routerai_slot(
                    effective_slot,
                    messages,
                    usage_source=usage_source,
                )
                active_client = self.routerai_client

            context_lang_hint = user_text if user_text else "Изучи прикреплённые файлы"
            answer = self._finalize_model_answer(answer, context_lang_hint, effective_slot, usage_source=usage_source)
            recent_ctx = self._append_history_pair(f"{history_prefix} {user_text}", answer)
            self._record_compact_turn(f"{history_prefix} {user_text}", answer, source=source)
            if active_client and str(user_text or "").strip():
                try:
                    self.memory.extract_facts_async(
                        active_client,
                        current_model_id,
                        user_text,
                        answer,
                        recent_context=recent_ctx or None,
                    )
                except Exception as exc:
                    logger.debug("Memory fact extraction skipped after file ask: %s", exc)
            return answer
        except Exception as e:
            logger.error("LLM file context error on slot=%s: %s", effective_slot, sanitize_log_text(e))
            return self._format_friendly_error(is_file=True)

    def clear_history(self):
        with self._history_lock:
            self.history = []
            self.compact_history = []


# Алиасы для обратной совместимости
GigaChatProvider = LLMProvider
OpenRouterProvider = LLMProvider
RouterAIProvider = LLMProvider