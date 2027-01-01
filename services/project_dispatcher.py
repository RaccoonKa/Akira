import re
from pathlib import Path
from typing import Any

from core.logger import get_logger
from services.agent_adapters.antigravity_adapter import AntigravityAdapter
from services.agent_adapters.base import (
    POINTER_PROMPT,
    BaseAgentAdapter,
    DispatchResult,
    load_dispatch_config,
)
from services.agent_adapters.codex_adapter import CodexAdapter
from services.agent_adapters.platform_helpers import (
    detect_os_platform,
    inspect_vscode_workspace_trust,
)
from services.project_brief_generator import (
    DEFAULT_BRIEF_MAX_TOKENS,
    ProjectBriefGenerator,
)
from services.project_paths import (
    ProjectConflictError,
    ProjectPathError,
    derive_slug_from_idea,
    ensure_clean_project_target,
    normalize_projects_root,
)

logger = get_logger("project_dispatcher")

_AGENT_TARGET_RE = re.compile(
    r"\b(?:антигравит\w*|antigravity|кодекс\w*|codex|task\.md|вс\s*код\w*|vs\s*code)\b",
    re.IGNORECASE,
)
_DISPATCH_VERB_RE = re.compile(
    r"\b(?:созда\w*|сдела\w*|подготов\w*|переда\w*|отправ\w*|запуст\w*|откро\w*|накида\w*|сформиру\w*|разверн\w*|инициализиру\w*|dispatch|create|launch)\b",
    re.IGNORECASE,
)
_PROJECT_NOUN_RE = re.compile(
    r"\b(?:проект\w*|папк\w*\s+проект\w*|task\.md|тз|техническ\w+\s+задани\w*|репозитори\w*|приложени\w*|бот\w*|сервис\w*|скрипт\w*|утилит\w*|сайт\w*)\b",
    re.IGNORECASE,
)
_IMMEDIATE_RE = re.compile(
    r"(?:сразу\s+(?:созда\w*|сдела\w*|запуст\w*|откро\w*|переда\w*)|сразу\s+и\s+переда\w*|без\s+подтверждени\w*|сразу\s+в\s+(?:антигравит\w*|antigravity|кодекс\w*|codex))",
    re.IGNORECASE,
)
_CODEX_MENTION_RE = re.compile(r"\b(?:codex|кодекс\w*)\b", re.IGNORECASE)
_QUESTION_ONLY_RE = re.compile(
    r"^\s*(?:как|почему|зачем|что\s+такое|можно\s+ли|расскажи|объясни|подскажи|стоит\s+ли)\b",
    re.IGNORECASE,
)


def build_default_adapter_registry(os_platform: str | None = None) -> dict[str, BaseAgentAdapter]:
    return {
        "antigravity": AntigravityAdapter(os_platform=os_platform),
        "codex": CodexAdapter(os_platform=os_platform),
    }


def detect_project_dispatch_intent(text: str) -> dict[str, Any] | None:
    cleaned = str(text or "").strip()
    if len(cleaned) < 10:
        return None
    if _QUESTION_ONLY_RE.search(cleaned) and not _IMMEDIATE_RE.search(cleaned):
        return None

    has_agent = bool(_AGENT_TARGET_RE.search(cleaned))
    has_verb = bool(_DISPATCH_VERB_RE.search(cleaned))
    has_project = bool(_PROJECT_NOUN_RE.search(cleaned))
    if not (has_agent and has_verb and has_project):
        return None

    agent = "codex" if _CODEX_MENTION_RE.search(cleaned) else "antigravity"
    immediate = bool(_IMMEDIATE_RE.search(cleaned))

    idea = cleaned
    split_match = re.search(r"[:—–-]\s*(.{6,})$", cleaned)
    if split_match:
        candidate = split_match.group(1).strip()
        if len(candidate) >= 6:
            idea = candidate

    return {
        "idea": idea,
        "notes": "" if idea == cleaned else cleaned,
        "agent": agent,
        "immediate": immediate,
    }


def preview_project_dispatch(
    idea: str,
    notes: str = "",
    agent: str | None = None,
    slug_override: str | None = None,
    config_path: str | Path | None = None,
    os_platform: str | None = None,
) -> dict[str, Any]:
    config = load_dispatch_config(config_path=config_path)
    plat = detect_os_platform(os_platform)
    projects_root = normalize_projects_root(config.get("projects_root", "~/Projects/akira-auto"))
    target_agent = str(agent or config.get("default_agent") or "antigravity").strip().lower()
    raw_slug = slug_override if slug_override is not None else derive_slug_from_idea(idea)
    strict_slug = slug_override is not None

    project_dir = ensure_clean_project_target(
        projects_root,
        raw_slug,
        allow_overwrite=False,
        allow_suffix_on_conflict=False,
        strict_slug=strict_slug,
    )
    trust_status = inspect_vscode_workspace_trust(projects_root, os_platform=plat)

    summary_lines = [
        f"Идея: {str(idea or '').strip()[:120]}",
        "Создастся только папка проекта и один файл TASK.md (без кода, git init и venv).",
        f"Агент: {target_agent}, дирижёр: uchuu -> kaiho -> kasumi.",
    ]
    if trust_status.get("needs_manual_parent_trust"):
        summary_lines.append("Workspace Trust: при первом запуске подтверди доверие к родительской папке.")

    return {
        "slug": project_dir.name,
        "project_dir": str(project_dir),
        "task_file": str(project_dir / "TASK.md"),
        "agent": target_agent,
        "preferred_conductor": "uchuu (фолбэк: kaiho -> kasumi)",
        "os_platform": plat,
        "summary_lines": summary_lines[:4],
        "trust_status": trust_status,
        "prompt": POINTER_PROMPT,
    }


def dispatch_project_task(
    idea: str,
    notes: str = "",
    agent: str | None = None,
    auto_submit: bool | None = None,
    slug_override: str | None = None,
    dry_run: bool = False,
    allow_overwrite: bool = False,
    allow_suffix_on_conflict: bool = False,
    config_path: str | Path | None = None,
    brief_generator: ProjectBriefGenerator | None = None,
    adapter_registry: dict[str, BaseAgentAdapter] | None = None,
    os_platform: str | None = None,
) -> DispatchResult:
    config = load_dispatch_config(config_path=config_path)
    plat = detect_os_platform(os_platform)
    target_agent = str(agent or config.get("default_agent") or "antigravity").strip().lower()
    eff_auto_submit = bool(config.get("auto_submit", False)) if auto_submit is None else bool(auto_submit)
    brief_max_tokens = int(config.get("brief_max_tokens", DEFAULT_BRIEF_MAX_TOKENS) or DEFAULT_BRIEF_MAX_TOKENS)

    clean_idea = str(idea or "").strip()
    if not clean_idea:
        return DispatchResult(
            agent=target_agent,
            status="error",
            os_platform=plat,
            project_dir="",
            task_file="",
            prompt=POINTER_PROMPT,
            model_used="",
            fallback_reason="",
            detail="Не указана идея проекта.",
            dry_run=bool(dry_run),
        )

    projects_root = normalize_projects_root(config.get("projects_root", "~/Projects/akira-auto"))
    raw_slug = slug_override if slug_override is not None else derive_slug_from_idea(clean_idea)
    strict_slug = slug_override is not None

    try:
        project_dir = ensure_clean_project_target(
            projects_root,
            raw_slug,
            allow_overwrite=allow_overwrite,
            allow_suffix_on_conflict=allow_suffix_on_conflict,
            strict_slug=strict_slug,
        )
    except (ProjectPathError, ProjectConflictError) as exc:
        return DispatchResult(
            agent=target_agent,
            status="error",
            os_platform=plat,
            project_dir="",
            task_file="",
            prompt=POINTER_PROMPT,
            model_used="",
            fallback_reason="",
            detail=str(exc),
            dry_run=bool(dry_run),
        )

    task_file = project_dir / "TASK.md"
    registry = adapter_registry if adapter_registry is not None else build_default_adapter_registry(os_platform=plat)
    adapter = registry.get(target_agent)
    if adapter is None:
        return DispatchResult(
            agent=target_agent,
            status="unavailable",
            os_platform=plat,
            project_dir=str(project_dir),
            task_file=str(task_file),
            prompt=POINTER_PROMPT,
            model_used="",
            fallback_reason="",
            detail=f"Неизвестный агент: {target_agent!r}. Доступны: {', '.join(sorted(registry.keys()))}.",
            dry_run=bool(dry_run),
        )

    trust_status = inspect_vscode_workspace_trust(projects_root, os_platform=plat)
    generator = brief_generator if brief_generator is not None else ProjectBriefGenerator(max_tokens=brief_max_tokens)
    target_os_label = "Windows" if plat == "win32" else "Linux"
    brief = generator.generate(
        idea=clean_idea,
        notes=str(notes or ""),
        target_os=target_os_label,
        max_tokens=brief_max_tokens,
    )

    if dry_run:
        avail, avail_detail = adapter.is_available(config)
        return DispatchResult(
            agent=target_agent,
            status="clipboard_ready" if avail else "unavailable",
            os_platform=plat,
            project_dir=str(project_dir),
            task_file=str(task_file),
            prompt=POINTER_PROMPT,
            model_used=brief.model_used,
            fallback_reason=brief.fallback_reason,
            detail=f"dry_run: файлы не создавались, VS Code не запускался. {avail_detail}",
            dry_run=True,
            trust_status=trust_status,
            summary_lines=brief.summary_lines,
        )

    try:
        project_dir.mkdir(parents=True, exist_ok=True)
        task_file.write_text(brief.markdown, encoding="utf-8")
    except OSError as exc:
        return DispatchResult(
            agent=target_agent,
            status="error",
            os_platform=plat,
            project_dir=str(project_dir),
            task_file=str(task_file),
            prompt=POINTER_PROMPT,
            model_used=brief.model_used,
            fallback_reason=brief.fallback_reason,
            detail=f"Ошибка записи TASK.md: {exc}",
            dry_run=False,
            trust_status=trust_status,
            summary_lines=brief.summary_lines,
        )

    result = adapter.dispatch(
        project_dir=project_dir,
        task_file=task_file,
        prompt=POINTER_PROMPT,
        config=config,
        auto_submit=eff_auto_submit,
        model_used=brief.model_used,
        fallback_reason=brief.fallback_reason,
        trust_status=trust_status,
        summary_lines=brief.summary_lines,
    )
    logger.info(
        "Project dispatched agent=%s status=%s dir=%s model=%s fallback=%s",
        result.agent,
        result.status,
        result.project_dir,
        result.model_used,
        result.fallback_reason or "none",
    )
    return result
