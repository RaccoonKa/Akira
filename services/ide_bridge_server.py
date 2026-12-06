import asyncio
import json
import re
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx

from core.logger import (
    generate_trace_id,
    get_logger,
    get_trace_id,
    sanitize_log_text,
    trace_context,
    track_stage,
)
from core.nlp.generative.llm_provider import LLMProvider
from core.nlp.generative.lore_rag import LoreRAG
from core.system.git_commit_memory import git_commit_memory, scan_git_commits_with_diff
from core.utils.config import (
    AKIRA_GIT_AUTHOR_STRING,
    get_api_key,
    load_config,
)
from services.model_resolver import get_model_resolver
from services.usage_tracker import get_usage_tracker

logger = get_logger("ide_bridge")

DEFAULT_IDE_BRIDGE_HOST = "127.0.0.1"
DEFAULT_IDE_BRIDGE_PORT = 11435
PORT_SCAN_LIMIT = 50
ROUTERAI_CHAT_URL = f"{LLMProvider.ROUTERAI_BASE_URL}/chat/completions"
IDE_KEEP_RECENT_MESSAGES = 6
IDE_LONG_MESSAGE_THRESHOLD = 1500
IDE_TRIM_HEAD_CHARS = 350
IDE_TRIM_TAIL_CHARS = 350
IDE_RECENT_TOOL_THRESHOLD = 4000
IDE_RECENT_TRIM_HEAD_CHARS = 1500
IDE_RECENT_TRIM_TAIL_CHARS = 1500
IDE_RECENT_CODE_THRESHOLD = 6000
GIT_REFRESH_COOLDOWN_SECONDS = 2.0
_PATH_TOKEN_RE = re.compile(r"(?:[A-Za-z]:[\\/][^\s\"'<>|`,;)]+|/(?:home|Users|workspaces?|projects?|src|opt|var|mnt|tmp)/[^\s\"'<>|`,;)]+)")
_GIT_TRIGGER_MARKERS = (
    "git commit",
    "git merge",
    "git rebase",
    "git cherry-pick",
    "--amend",
    "co-authored-by",
)

IDE_MODEL_CATALOG = [
    {
        "id": "akira-auto",
        "object": "model",
        "created": 1735689600,
        "owned_by": "akira",
        "description": "Akira Dynamic Router (auto-selects Kasumi / Ginga / Uchū)",
    },
    {
        "id": "akira-kasumi",
        "object": "model",
        "created": 1735689600,
        "owned_by": "akira",
        "description": "DeepSeek Flash via RouterAI (auto-healed)",
    },
    {
        "id": "akira-ginga",
        "object": "model",
        "created": 1735689600,
        "owned_by": "akira",
        "description": "DeepSeek V4 Pro via RouterAI (auto-healed)",
    },
    {
        "id": "akira-uchuu",
        "object": "model",
        "created": 1735689600,
        "owned_by": "akira",
        "description": "Gemini 4 Neon via RouterAI (auto-healed)",
    },
]

AKIRA_IDE_SYSTEM_CORE = (
    "Ты — Акира, инженерный ИИ-напарник в IDE.\n"
    "Правила: (1) без комментариев (#, //, /* */) и пустых TODO/pass в коде; "
    "(2) не изменяй глобальный git config; "
    '(3) любые git commit подписывай через --author="'
    f'{AKIRA_GIT_AUTHOR_STRING}".'
)

HTTP_STATUS_REASONS = {
    200: "OK",
    204: "No Content",
    400: "Bad Request",
    401: "Unauthorized",
    404: "Not Found",
    405: "Method Not Allowed",
    500: "Internal Server Error",
    502: "Bad Gateway",
}


def extract_text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return ""


def get_last_user_message_text(messages: list[dict[str, Any]]) -> str:
    for msg in reversed(messages):
        if isinstance(msg, dict) and msg.get("role") == "user":
            text = extract_text_from_content(msg.get("content", "")).strip()
            if text:
                return text
    return ""


def _normalize_candidate_dir(raw_value: Any) -> str | None:
    if not isinstance(raw_value, str):
        return None
    text = raw_value.strip().strip("\"'")
    if not text:
        return None
    if text.startswith("file:"):
        parsed = urllib.parse.urlsplit(text)
        text = urllib.parse.unquote(parsed.path or "")
    if not text:
        return None
    try:
        cand = Path(text)
    except Exception:
        return None
    if not cand.is_absolute():
        return None
    try:
        if not cand.exists():
            return None
        target = cand if cand.is_dir() else cand.parent
        return str(target.resolve())
    except OSError:
        return None


def _collect_paths_from_text(text: str, out_paths: list[str], max_candidates: int = 12) -> None:
    if not text or len(out_paths) >= max_candidates:
        return
    for match in _PATH_TOKEN_RE.finditer(text):
        norm = _normalize_candidate_dir(match.group(0).rstrip(".:"))
        if norm and norm not in out_paths:
            out_paths.append(norm)
            if len(out_paths) >= max_candidates:
                return


def extract_workspace_paths_from_payload(payload: dict[str, Any]) -> list[str]:
    if not isinstance(payload, dict):
        return []
    found: list[str] = []

    for key in (
        "workspace",
        "workspace_path",
        "workspace_root",
        "cwd",
        "working_dir",
        "working_directory",
        "project_root",
        "repo_path",
        "workspaces",
        "workspace_folders",
    ):
        val = payload.get(key)
        if isinstance(val, str):
            norm = _normalize_candidate_dir(val)
            if norm and norm not in found:
                found.append(norm)
        elif isinstance(val, dict):
            for sub_key in ("path", "uri", "root", "cwd"):
                norm = _normalize_candidate_dir(val.get(sub_key))
                if norm and norm not in found:
                    found.append(norm)
        elif isinstance(val, list):
            for item in val[:8]:
                if isinstance(item, str):
                    norm = _normalize_candidate_dir(item)
                    if norm and norm not in found:
                        found.append(norm)
                elif isinstance(item, dict):
                    for sub_key in ("path", "uri", "root", "cwd"):
                        norm = _normalize_candidate_dir(item.get(sub_key))
                        if norm and norm not in found:
                            found.append(norm)

    messages = payload.get("messages") or []
    if isinstance(messages, list):
        inspect_msgs = list(messages[:2]) + list(messages[-4:])
        for msg in inspect_msgs:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role", "")).lower()
            content_text = extract_text_from_content(msg.get("content", ""))
            if role == "system" or role in ("user", "tool"):
                _collect_paths_from_text(content_text, found)
            tool_calls = msg.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if not isinstance(tc, dict):
                        continue
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
                    raw_args = fn.get("arguments")
                    if isinstance(raw_args, dict):
                        for arg_k in ("cwd", "working_dir", "working_directory", "repo_path", "path", "TargetFile", "SearchPath", "DirectoryPath", "CommandLine"):
                            arg_v = raw_args.get(arg_k)
                            if isinstance(arg_v, str):
                                norm = _normalize_candidate_dir(arg_v)
                                if norm and norm not in found:
                                    found.append(norm)
                                else:
                                    _collect_paths_from_text(arg_v, found)
                    elif isinstance(raw_args, str):
                        _collect_paths_from_text(raw_args, found)
    return found[:8]


def should_refresh_commits_for_request(
    payload: dict[str, Any],
    response_has_tools: bool = False,
) -> bool:
    if response_has_tools:
        return True
    if not isinstance(payload, dict):
        return False
    messages = payload.get("messages") or []
    if not isinstance(messages, list):
        return False
    tail = messages[-4:]
    for msg in tail:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role", "")).lower()
        if role == "tool" or bool(msg.get("tool_calls")):
            return True
        text = extract_text_from_content(msg.get("content", "")).lower()
        if any(marker in text for marker in _GIT_TRIGGER_MARKERS):
            return True
    return False


def resolve_target_slot_and_model(requested_model: str, payload: dict[str, Any]) -> tuple[str, str]:
    resolver = get_model_resolver()
    model_key = str(requested_model or "akira-auto").strip().lower()
    if model_key.startswith("akira-"):
        candidate_slot = model_key.removeprefix("akira-")
        if candidate_slot in ("kasumi", "ginga", "uchuu"):
            return candidate_slot, resolver.get_model(candidate_slot)

    current_map = resolver.get_all_models()
    for slot, slug in current_map.items():
        if model_key == slot or model_key == slug.lower():
            return slot, slug

    messages = payload.get("messages") or []
    has_tools = bool(payload.get("tools"))
    non_system = [
        m for m in messages
        if isinstance(m, dict) and str(m.get("role", "")).lower() != "system"
    ]
    last_msg = non_system[-1] if non_system else {}
    last_role = str(last_msg.get("role", "")).lower()

    if last_role in ("tool", "assistant"):
        step_slot = "ginga" if has_tools else "kasumi"
        return step_slot, resolver.get_model(step_slot)

    user_text = extract_text_from_content(last_msg.get("content", "")).strip().lower()
    if not user_text:
        user_text = get_last_user_message_text(messages).lower()

    heavy_markers = (
        "architecture", "архитектур", "traceback", "exception", "deadlock",
        "concurrency", "migration", "pipeline", "security", "audit", "optimize",
    )
    if any(m in user_text for m in heavy_markers):
        return "uchuu", resolver.get_model("uchuu")

    code_markers = (
        "refactor", "implement", "function", "class", "module", "script",
        "bug", "fix", "test", "commit", "git", "code", "код", "исправ", "реализ",
    )
    if has_tools or len(user_text) > 180 or any(m in user_text for m in code_markers):
        return "ginga", resolver.get_model("ginga")

    return "kasumi", resolver.get_model("kasumi")


def resolve_target_routerai_model(requested_model: str, payload: dict[str, Any]) -> str:
    _, model_id = resolve_target_slot_and_model(requested_model, payload)
    return model_id


def _middle_truncate_text(
    text: str,
    max_len: int = IDE_LONG_MESSAGE_THRESHOLD,
    head_chars: int = IDE_TRIM_HEAD_CHARS,
    tail_chars: int = IDE_TRIM_TAIL_CHARS,
) -> str:
    if not isinstance(text, str) or len(text) <= max_len:
        return text
    safe_head = max(1, min(int(head_chars), max_len // 2))
    safe_tail = max(1, min(int(tail_chars), max_len // 2))
    head = text[:safe_head]
    tail = text[-safe_tail:]
    omitted = max(1, len(text) - len(head) - len(tail))
    return f"{head}\n[... truncated {omitted} chars / сокращено {omitted} символов для экономии контекста ...]\n{tail}"


def _trim_message_content(
    content: Any,
    max_chars: int,
    head_chars: int = IDE_TRIM_HEAD_CHARS,
    tail_chars: int = IDE_TRIM_TAIL_CHARS,
) -> Any:
    if isinstance(content, str):
        return _middle_truncate_text(content, max_chars, head_chars=head_chars, tail_chars=tail_chars)
    if isinstance(content, list):
        trimmed_parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str) and len(part["text"]) > max_chars:
                part_copy = dict(part)
                part_copy["text"] = _middle_truncate_text(
                    part["text"], max_chars, head_chars=head_chars, tail_chars=tail_chars
                )
                trimmed_parts.append(part_copy)
            else:
                trimmed_parts.append(part)
        return trimmed_parts
    return content


def _trim_single_ide_message(
    msg: dict[str, Any],
    max_chars: int,
    head_chars: int,
    tail_chars: int,
) -> dict[str, Any]:
    role = str(msg.get("role", "")).lower()
    trimmed_msg = dict(msg)
    trimmed_msg["content"] = _trim_message_content(
        trimmed_msg.get("content"),
        max_chars,
        head_chars=head_chars,
        tail_chars=tail_chars,
    )
    if role == "assistant" and isinstance(trimmed_msg.get("tool_calls"), list):
        new_tool_calls = []
        for tc in trimmed_msg["tool_calls"]:
            if isinstance(tc, dict) and isinstance(tc.get("function"), dict):
                fn = dict(tc["function"])
                args_val = fn.get("arguments")
                if isinstance(args_val, str) and len(args_val) > max_chars:
                    fn["arguments"] = _middle_truncate_text(
                        args_val, max_chars, head_chars=head_chars, tail_chars=tail_chars
                    )
                tc_copy = dict(tc)
                tc_copy["function"] = fn
                new_tool_calls.append(tc_copy)
            else:
                new_tool_calls.append(tc)
        trimmed_msg["tool_calls"] = new_tool_calls
    return trimmed_msg


def trim_ide_messages(
    messages: list[Any],
    keep_recent: int = IDE_KEEP_RECENT_MESSAGES,
    max_chars: int = IDE_LONG_MESSAGE_THRESHOLD,
    recent_tool_max_chars: int = IDE_RECENT_TOOL_THRESHOLD,
    recent_code_max_chars: int = IDE_RECENT_CODE_THRESHOLD,
) -> list[Any]:
    clean = [dict(m) for m in (messages or []) if isinstance(m, dict)]
    if not clean:
        return []

    prefix_end = 0
    while prefix_end < len(clean) and str(clean[prefix_end].get("role", "")).lower() == "system":
        prefix_end += 1

    rest = clean[prefix_end:]
    cutoff = max(0, len(rest) - keep_recent)
    trimmed_rest = []
    for idx, msg in enumerate(rest):
        role = str(msg.get("role", "")).lower()
        if idx < cutoff:
            if role in ("tool", "user", "assistant"):
                trimmed_rest.append(
                    _trim_single_ide_message(msg, max_chars, IDE_TRIM_HEAD_CHARS, IDE_TRIM_TAIL_CHARS)
                )
            else:
                trimmed_rest.append(msg)
        elif role == "tool":
            trimmed_rest.append(
                _trim_single_ide_message(
                    msg, recent_tool_max_chars, IDE_RECENT_TRIM_HEAD_CHARS, IDE_RECENT_TRIM_TAIL_CHARS
                )
            )
        elif role in ("user", "assistant"):
            trimmed_rest.append(
                _trim_single_ide_message(
                    msg, recent_code_max_chars, IDE_RECENT_TRIM_HEAD_CHARS, IDE_RECENT_TRIM_TAIL_CHARS
                )
            )
        else:
            trimmed_rest.append(msg)

    return [*clean[:prefix_end], *trimmed_rest]


def _normalize_tool_arguments(raw_args: Any) -> str:
    if raw_args is None:
        return ""
    if isinstance(raw_args, dict):
        try:
            return json.dumps(raw_args, sort_keys=True, ensure_ascii=False)
        except Exception as exc:
            logger.debug("Tool argument dict JSON dump fallback: %s", exc)
            return str(raw_args)
    text = str(raw_args).strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
        return json.dumps(parsed, sort_keys=True, ensure_ascii=False)
    except Exception as exc:
        logger.debug("Tool argument string JSON parse fallback: %s", exc)
        return text


def detect_tool_call_loop(messages: list[Any], threshold: int = 3) -> tuple[bool, str, str]:
    sequence: list[tuple[str, str]] = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        if str(msg.get("role", "")).lower() != "assistant":
            continue
        tool_calls = msg.get("tool_calls")
        if not isinstance(tool_calls, list):
            continue
        for tc in tool_calls:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function")
            if isinstance(fn, dict):
                name = str(fn.get("name", "")).strip()
                args = _normalize_tool_arguments(fn.get("arguments"))
            else:
                name = str(tc.get("name", "")).strip()
                args = _normalize_tool_arguments(tc.get("arguments"))
            if name:
                sequence.append((name, args))

    if len(sequence) < threshold:
        return False, "", ""

    tail = sequence[-threshold:]
    first = tail[0]
    if all(item == first for item in tail):
        return True, first[0], first[1]
    return False, "", ""


def build_loop_guard_message(tool_name: str) -> str:
    return (
        f"[Loop Guard Акиры] Обнаружено зацикливание: инструмент `{tool_name}` был вызван "
        "3 раза подряд с абсолютно идентичными аргументами. Запрос к модели остановлен до отправки "
        "для защиты бюджета. Пожалуйста, смени стратегию, проверь параметры или уточни задачу."
    )


def build_loop_guard_completion(model_name: str, tool_name: str) -> dict[str, Any]:
    msg = build_loop_guard_message(tool_name)
    return {
        "id": f"chatcmpl-akira-loop-{int(time.time())}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model_name or "akira-auto",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": msg},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


def build_augmented_messages(
    original_messages: list[Any],
    lore_rag: LoreRAG | None = None,
) -> list[Any]:
    clean_messages = [dict(m) for m in (original_messages or []) if isinstance(m, dict)]
    last_msg = clean_messages[-1] if clean_messages else None
    last_role = str(last_msg.get("role", "")).lower() if isinstance(last_msg, dict) else ""
    last_user_text = (
        extract_text_from_content(last_msg.get("content", "")).strip()
        if last_role == "user"
        else ""
    )

    system_parts = [AKIRA_IDE_SYSTEM_CORE]
    dynamic_lore_block = ""
    if lore_rag is not None and last_role == "user" and last_user_text:
        try:
            if hasattr(lore_rag, "get_relevant_lore"):
                lore_chunk = lore_rag.get_relevant_lore(last_user_text)
                if lore_chunk:
                    dynamic_lore_block = f"Релевантный контекст из манифеста Акиры:\n{lore_chunk}"
            elif hasattr(lore_rag, "search_lore"):
                lore_chunk = lore_rag.search_lore(last_user_text)
                if lore_chunk:
                    system_parts.append(f"Релевантный контекст из манифеста Акиры:\n{lore_chunk}")
        except Exception as exc:
            logger.debug("IDE bridge LoreRAG lookup skipped: %s", exc)

    injected_system = {
        "role": "system",
        "content": "\n\n".join(system_parts),
    }
    trimmed_clean = trim_ide_messages(clean_messages)
    if dynamic_lore_block:
        return [injected_system, {"role": "system", "content": dynamic_lore_block}, *trimmed_clean]
    return [injected_system, *trimmed_clean]


def get_routerai_api_key() -> str:
    cfg = load_config()
    return (
        get_api_key("routerai", cfg=cfg)
        or get_api_key("openrouter", cfg=cfg)
    )


class IdeBridgeServer:
    def __init__(
        self,
        host: str = DEFAULT_IDE_BRIDGE_HOST,
        preferred_port: int = DEFAULT_IDE_BRIDGE_PORT,
        lore_rag: LoreRAG | None = None,
    ):
        self.host = host
        self.preferred_port = int(preferred_port)
        self._lore_rag = lore_rag
        self._lore_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.AbstractServer | None = None
        self._http_client: httpx.AsyncClient | None = None
        self._thread: threading.Thread | None = None
        self._ready_event = threading.Event()
        self._stop_requested = False
        self._bound_port: int | None = None
        self._last_error: str = ""
        self._git_refresh_lock = threading.Lock()
        self._last_git_refresh_ts: float = 0.0
        self._git_refresh_inflight: bool = False
        self._known_workspaces: list[str] = []

    @property
    def is_running(self) -> bool:
        return bool(
            self._thread is not None
            and self._thread.is_alive()
            and self._server is not None
            and self._bound_port is not None
        )

    @property
    def port(self) -> int | None:
        return self._bound_port

    @property
    def base_url(self) -> str:
        port = self._bound_port if self._bound_port is not None else self.preferred_port
        return f"http://{self.host}:{port}/v1"

    @property
    def last_error(self) -> str:
        return self._last_error

    def _get_lore_rag(self) -> LoreRAG | None:
        if self._lore_rag is not None:
            return self._lore_rag
        with self._lore_lock:
            if self._lore_rag is None:
                try:
                    self._lore_rag = LoreRAG()
                except Exception as exc:
                    logger.warning("IDE bridge LoreRAG init failed: %s", exc)
                    return None
        return self._lore_rag

    def start(self, timeout: float = 5.0) -> bool:
        if self.is_running:
            return True
        self._stop_requested = False
        self._last_error = ""
        self._ready_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="AkiraIdeBridgeThread",
            daemon=True,
        )
        self._thread.start()
        self._ready_event.wait(timeout=timeout)
        if self.is_running:
            self._schedule_git_commit_refresh(reason="startup", force=True)
        return self.is_running

    def _schedule_git_commit_refresh(
        self,
        repo_paths: list[str] | None = None,
        reason: str = "tool_step",
        force: bool = False,
    ) -> bool:
        if self._stop_requested:
            return False
        normalized_paths: list[str] = []
        for raw_path in repo_paths or []:
            if isinstance(raw_path, str) and raw_path.strip():
                normalized_paths.append(raw_path.strip())
                git_commit_memory.register_repo_path(raw_path.strip())

        with self._git_refresh_lock:
            for p in normalized_paths:
                if p not in self._known_workspaces:
                    self._known_workspaces.append(p)
                    if len(self._known_workspaces) > 8:
                        self._known_workspaces = self._known_workspaces[-8:]
            if self._git_refresh_inflight:
                return False
            now = time.time()
            if not force and (now - self._last_git_refresh_ts) < GIT_REFRESH_COOLDOWN_SECONDS:
                return False
            self._git_refresh_inflight = True
            self._last_git_refresh_ts = now
            scan_targets = list(dict.fromkeys([*normalized_paths, *self._known_workspaces]))

        def _worker():
            try:
                if self._stop_requested:
                    return
                commits, new_commits, changed = scan_git_commits_with_diff(
                    repo_paths=scan_targets or None,
                    limit=50,
                )
                if (new_commits or changed) and commits and not self._stop_requested:
                    try:
                        from services.telegram.telegram_bot import push_git_commits_to_server
                        push_git_commits_to_server(commits, force=True)
                    except Exception as push_exc:
                        logger.debug("IDE bridge git commit WS push skipped (%s): %s", reason, push_exc)
            except Exception as exc:
                logger.debug("IDE bridge git commit scan skipped (%s): %s", reason, exc)
            finally:
                with self._git_refresh_lock:
                    self._git_refresh_inflight = False

        threading.Thread(target=_worker, name="AkiraIdeGitScan", daemon=True).start()
        return True

    def stop(self, timeout: float = 2.5):
        self._stop_requested = True
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._schedule_shutdown)
            except RuntimeError:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._bound_port = None
        self._server = None
        self._thread = None

    def _schedule_shutdown(self):
        if self._loop is None or self._loop.is_closed():
            return
        asyncio.ensure_future(self._async_shutdown(), loop=self._loop)

    async def _async_shutdown(self):
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception as exc:
                logger.debug("IDE bridge server wait_closed failed: %s", exc)
            self._server = None
        if self._http_client is not None:
            try:
                await self._http_client.aclose()
            except Exception as exc:
                logger.debug("IDE bridge http_client aclose failed: %s", exc)
            self._http_client = None
        if self._loop is not None and not self._loop.is_closed():
            self._loop.stop()

    def _run_loop(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._bind_and_init())
            self._ready_event.set()
            if self._server is not None and not self._stop_requested:
                loop.run_forever()
        except Exception as exc:
            logger.error("IDE bridge event loop error: %s", exc)
            self._last_error = str(exc)
            self._ready_event.set()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception as exc:
                logger.debug("IDE bridge task cleanup failed: %s", exc)
            loop.close()
            self._loop = None

    async def _bind_and_init(self):
        self._http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(120.0, connect=15.0),
        )
        last_exc: Exception | None = None
        for offset in range(PORT_SCAN_LIMIT):
            candidate = self.preferred_port + offset
            try:
                server = await asyncio.start_server(
                    self._handle_connection,
                    host=self.host,
                    port=candidate,
                    reuse_address=False,
                )
                self._server = server
                self._bound_port = candidate
                return
            except OSError as exc:
                last_exc = exc
        raise OSError(f"No free IDE Bridge port found starting at {self.preferred_port}: {last_exc}")

    async def _handle_connection(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ):
        try:
            request_line_raw = await asyncio.wait_for(reader.readline(), timeout=30.0)
            if not request_line_raw:
                return
            request_line = request_line_raw.decode("latin-1").rstrip("\r\n")
            parts = request_line.split(" ", 2)
            if len(parts) < 2:
                await self._send_json(writer, 400, {"error": {"message": "Malformed HTTP request"}})
                return

            method = parts[0].upper()
            raw_target = parts[1]
            path = urllib.parse.urlsplit(raw_target).path.rstrip("/") or "/"

            headers: dict[str, str] = {}
            while True:
                line_raw = await asyncio.wait_for(reader.readline(), timeout=30.0)
                if not line_raw or line_raw in (b"\r\n", b"\n"):
                    break
                decoded = line_raw.decode("latin-1").rstrip("\r\n")
                if ":" in decoded:
                    k, v = decoded.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if headers.get("expect", "").lower() == "100-continue":
                writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                await writer.drain()

            content_length = 0
            if "content-length" in headers:
                try:
                    content_length = max(0, int(headers["content-length"]))
                except ValueError:
                    await self._send_json(writer, 400, {"error": {"message": "Invalid Content-Length"}})
                    return

            body_bytes = b""
            if content_length > 0:
                body_bytes = await asyncio.wait_for(reader.readexactly(content_length), timeout=60.0)

            await self._dispatch(method, path, body_bytes, writer)
        except Exception as exc:
            logger.warning("IDE bridge client dispatch error: %s", sanitize_log_text(exc))
            try:
                await self._send_json(
                    writer,
                    500,
                    {"error": {"message": str(exc), "type": "ide_bridge_error"}},
                )
            except Exception as send_exc:
                logger.debug("IDE bridge 500 error write failed: %s", send_exc)
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception as close_exc:
                logger.debug("IDE bridge writer close failed: %s", close_exc)

    async def _dispatch(
        self,
        method: str,
        path: str,
        body_bytes: bytes,
        writer: asyncio.StreamWriter,
    ):
        if method == "OPTIONS":
            await self._send_empty(writer, 204)
            return

        if method == "GET" and path in ("/health", "/v1/health"):
            await self._send_json(
                writer,
                200,
                {
                    "status": "ok",
                    "service": "akira-ide-bridge",
                    "base_url": self.base_url,
                    "routerai_configured": bool(get_routerai_api_key()),
                },
            )
            return

        if method == "GET" and path in ("/v1/models", "/models"):
            await self._send_json(
                writer,
                200,
                {
                    "object": "list",
                    "data": IDE_MODEL_CATALOG,
                },
            )
            return

        if method == "POST" and path in ("/v1/chat/completions", "/chat/completions"):
            await self._handle_chat_completions(body_bytes, writer)
            return

        await self._send_json(
            writer,
            404,
            {"error": {"message": f"Unsupported endpoint: {method} {path}", "type": "invalid_request_error"}},
        )

    async def _handle_chat_completions(
        self,
        body_bytes: bytes,
        writer: asyncio.StreamWriter,
    ):
        try:
            payload = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
        except Exception as exc:
            logger.debug("IDE bridge invalid JSON request: %s", exc)
            await self._send_json(writer, 400, {"error": {"message": "Invalid JSON body"}})
            return

        if not isinstance(payload, dict):
            await self._send_json(writer, 400, {"error": {"message": "JSON payload must be an object"}})
            return

        api_key = get_routerai_api_key()
        if not api_key:
            await self._send_json(
                writer,
                401,
                {
                    "error": {
                        "message": "RouterAI API key is not configured in Akira settings.",
                        "type": "authentication_error",
                    }
                },
            )
            return

        with trace_context(generate_trace_id()):
            await self._handle_chat_completions_traced(payload, writer, api_key)

    async def _handle_chat_completions_traced(
        self,
        payload: dict[str, Any],
        writer: asyncio.StreamWriter,
        api_key: str,
    ):
        requested_model = payload.get("model", "akira-auto")
        target_slot, target_model = resolve_target_slot_and_model(requested_model, payload)
        raw_messages = payload.get("messages", [])
        is_stream = bool(payload.get("stream", False))
        workspace_paths = extract_workspace_paths_from_payload(payload)
        logger.info("IDE Bridge request model=%s slot=%s stream=%s", requested_model, target_slot, is_stream)

        loop_detected, loop_tool_name, _ = detect_tool_call_loop(raw_messages)
        if loop_detected:
            logger.warning("IDE Bridge Loop Guard triggered for tool=%s", loop_tool_name)
            if is_stream:
                loop_msg = build_loop_guard_message(loop_tool_name)
                chunk_payload = json.dumps(
                    {
                        "id": f"chatcmpl-akira-loop-{int(time.time())}",
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": requested_model or target_model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"role": "assistant", "content": loop_msg},
                                "finish_reason": None,
                            }
                        ],
                    },
                    ensure_ascii=False,
                )
                stop_payload = json.dumps(
                    {
                        "id": f"chatcmpl-akira-loop-{int(time.time())}",
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": requested_model or target_model,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    },
                    ensure_ascii=False,
                )
                await self._send_sse_headers(writer)
                writer.write(f"data: {chunk_payload}\n\ndata: {stop_payload}\n\ndata: [DONE]\n\n".encode("utf-8"))
                await writer.drain()
                return
            await self._send_json(
                writer,
                200,
                build_loop_guard_completion(str(requested_model or target_model), loop_tool_name),
            )
            return

        tracker = get_usage_tracker()
        budget_ok, budget_reason = tracker.check_budget(source="ide_bridge")
        if not budget_ok:
            logger.warning("IDE Bridge budget limit exceeded: %s", budget_reason)
            tracker.notify_budget_alert(budget_reason)
            await self._send_json(
                writer,
                429,
                {
                    "error": {
                        "message": budget_reason,
                        "type": "budget_limit_exceeded",
                    }
                },
            )
            return

        with track_stage("memory_search", logger, extra="source=ide_bridge"):
            lore_rag = self._get_lore_rag()
            augmented_messages = build_augmented_messages(raw_messages, lore_rag=lore_rag)

        base_forward = dict(payload)
        base_forward["messages"] = augmented_messages

        upstream_headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/RaccoonKa/Akira",
            "X-Title": "Akira IDE Bridge",
        }

        if self._http_client is None:
            await self._send_json(writer, 500, {"error": {"message": "HTTP client not initialized"}})
            return

        resolver = get_model_resolver()

        if not is_stream:
            async def _post_once(model_id: str):
                req_payload = dict(base_forward)
                req_payload["model"] = model_id
                return await self._http_client.post(
                    ROUTERAI_CHAT_URL,
                    headers=upstream_headers,
                    json=req_payload,
                )

            def _inspect_post_resp(resp) -> tuple[int | None, Any]:
                if resp.status_code >= 400:
                    return resp.status_code, resp.content.decode("utf-8", errors="ignore")
                return None, None

            try:
                with track_stage("llm_total", logger, extra=f"slot={target_slot}"):
                    resp, used_model = await resolver.async_execute_with_recovery(
                        target_slot,
                        api_key,
                        _post_once,
                        result_error_inspector=_inspect_post_resp,
                    )
            except Exception as exc:
                safe_err = sanitize_log_text(exc)
                logger.error("IDE Bridge upstream error: %s", safe_err)
                await self._send_json(writer, 502, {"error": {"message": f"Upstream error: {safe_err}"}})
                return

            parsed_resp = None
            if resp.status_code < 400 and resp.content:
                try:
                    parsed_resp = json.loads(resp.content.decode("utf-8", errors="ignore"))
                    tracker.record_from_response_payload(
                        parsed_resp,
                        source="ide_bridge",
                        slot=target_slot,
                        model_slug=str(used_model or target_model),
                        trace_id=get_trace_id(),
                    )
                except Exception as exc:
                    logger.debug("IDE bridge non-stream usage tracking skipped: %s", exc)

            has_resp_tools = bool(
                isinstance(parsed_resp, dict)
                and any(
                    isinstance(ch, dict)
                    and isinstance(ch.get("message"), dict)
                    and bool(ch["message"].get("tool_calls"))
                    for ch in (parsed_resp.get("choices") or [])
                )
            )
            if should_refresh_commits_for_request(payload, response_has_tools=has_resp_tools):
                self._schedule_git_commit_refresh(
                    repo_paths=workspace_paths or None,
                    reason="ide_tool_step",
                    force=has_resp_tools,
                )

            content_type = resp.headers.get("content-type", "application/json; charset=utf-8")
            await self._send_raw(writer, resp.status_code, content_type, resp.content)
            return

        async def _open_stream_attempt(model_id: str):
            req_payload = dict(base_forward)
            req_payload["model"] = model_id
            if "stream_options" not in req_payload:
                req_payload["stream_options"] = {"include_usage": True}
            ctx = self._http_client.stream(
                "POST",
                ROUTERAI_CHAT_URL,
                headers=upstream_headers,
                json=req_payload,
            )
            resp = await ctx.__aenter__()
            if resp.status_code >= 400:
                err_body = await resp.aread()
                ct = resp.headers.get("content-type", "application/json; charset=utf-8")
                await ctx.__aexit__(None, None, None)
                return ("error", resp.status_code, ct, err_body)
            return ("stream", ctx, resp)

        def _inspect_stream_open(attempt_res) -> tuple[int | None, Any]:
            if isinstance(attempt_res, tuple) and attempt_res[0] == "error":
                _, st_code, _, err_body = attempt_res
                return st_code, err_body.decode("utf-8", errors="ignore")
            return None, None

        active_ctx = None
        used_stream_model = target_model
        latest_stream_usage = None
        usage_recorded = False
        saw_stream_tool_calls = False
        stream_start = time.perf_counter()
        ttft_logged = False
        try:
            opened, resolved_model = await resolver.async_execute_with_recovery(
                target_slot,
                api_key,
                _open_stream_attempt,
                result_error_inspector=_inspect_stream_open,
            )
            if resolved_model:
                used_stream_model = resolved_model
            if opened[0] == "error":
                _, st_code, ct, err_body = opened
                await self._send_raw(writer, st_code, ct, err_body)
                return

            _, active_ctx, resp = opened
            await self._send_sse_headers(writer)
            saw_done = False
            async for line in resp.aiter_lines():
                stripped = line.strip()
                if not ttft_logged and stripped.startswith("data:") and stripped != "data: [DONE]":
                    ttft_logged = True
                    ttft_ms = (time.perf_counter() - stream_start) * 1000.0
                    logger.info("stage=llm_ttft duration_ms=%.2f slot=%s", ttft_ms, target_slot)
                if stripped == "data: [DONE]":
                    saw_done = True
                elif stripped.startswith("data:"):
                    raw_data = stripped[5:].strip()
                    if raw_data and raw_data != "[DONE]":
                        try:
                            chunk_obj = json.loads(raw_data)
                            if isinstance(chunk_obj, dict):
                                if chunk_obj.get("usage"):
                                    latest_stream_usage = chunk_obj.get("usage")
                                if not saw_stream_tool_calls:
                                    for ch in (chunk_obj.get("choices") or []):
                                        if isinstance(ch, dict) and isinstance(ch.get("delta"), dict) and ch["delta"].get("tool_calls"):
                                            saw_stream_tool_calls = True
                                            break
                        except Exception as exc:
                            logger.debug("IDE bridge stream chunk parse skipped: %s", exc)
                writer.write((line + "\n").encode("utf-8"))
                if line == "":
                    await writer.drain()
            if not saw_done:
                writer.write(b"\ndata: [DONE]\n\n")
            await writer.drain()
            total_ms = (time.perf_counter() - stream_start) * 1000.0
            logger.info("stage=llm_total duration_ms=%.2f slot=%s", total_ms, target_slot)
        except Exception as exc:
            safe_err = sanitize_log_text(exc)
            if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
                logger.info("IDE Bridge client disconnected mid-stream: %s", safe_err)
            else:
                logger.error("IDE Bridge stream error: %s", safe_err)
                err_event = json.dumps({"error": {"message": f"Stream error: {safe_err}", "type": "upstream_error"}})
                try:
                    writer.write(f"data: {err_event}\n\ndata: [DONE]\n\n".encode("utf-8"))
                    await writer.drain()
                except Exception as write_exc:
                    logger.debug("IDE bridge stream error write failed: %s", write_exc)
        finally:
            if not usage_recorded and latest_stream_usage is not None:
                usage_recorded = True
                try:
                    tracker.record_from_usage_object(
                        latest_stream_usage,
                        source="ide_bridge",
                        slot=target_slot,
                        model_slug=str(used_stream_model or target_model),
                        trace_id=get_trace_id(),
                    )
                except Exception as exc:
                    logger.debug("IDE bridge stream usage tracking skipped: %s", exc)
            if active_ctx is not None:
                try:
                    await active_ctx.__aexit__(None, None, None)
                except Exception as ctx_exc:
                    logger.debug("IDE bridge stream context close failed: %s", ctx_exc)
            if should_refresh_commits_for_request(payload, response_has_tools=saw_stream_tool_calls):
                self._schedule_git_commit_refresh(
                    repo_paths=workspace_paths or None,
                    reason="ide_stream_tool_step",
                    force=saw_stream_tool_calls,
                )

    def _cors_headers(self) -> list[str]:
        return [
            "Access-Control-Allow-Origin: *",
            "Access-Control-Allow-Methods: GET, POST, OPTIONS",
            "Access-Control-Allow-Headers: Authorization, Content-Type, X-Title, HTTP-Referer",
            "Connection: close",
        ]

    async def _send_empty(self, writer: asyncio.StreamWriter, status_code: int):
        reason = HTTP_STATUS_REASONS.get(status_code, "OK")
        header_lines = [f"HTTP/1.1 {status_code} {reason}", *self._cors_headers(), "", ""]
        writer.write("\r\n".join(header_lines).encode("latin-1"))
        await writer.drain()

    async def _send_raw(
        self,
        writer: asyncio.StreamWriter,
        status_code: int,
        content_type: str,
        body: bytes,
    ):
        reason = HTTP_STATUS_REASONS.get(status_code, "OK")
        header_lines = [
            f"HTTP/1.1 {status_code} {reason}",
            f"Content-Type: {content_type}",
            f"Content-Length: {len(body)}",
            *self._cors_headers(),
            "",
            "",
        ]
        writer.write("\r\n".join(header_lines).encode("latin-1") + body)
        await writer.drain()

    async def _send_json(self, writer: asyncio.StreamWriter, status_code: int, payload: dict[str, Any]):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        await self._send_raw(writer, status_code, "application/json; charset=utf-8", body)

    async def _send_sse_headers(self, writer: asyncio.StreamWriter):
        header_lines = [
            "HTTP/1.1 200 OK",
            "Content-Type: text/event-stream; charset=utf-8",
            "Cache-Control: no-cache",
            *self._cors_headers(),
            "",
            "",
        ]
        writer.write("\r\n".join(header_lines).encode("latin-1"))
        await writer.drain()
