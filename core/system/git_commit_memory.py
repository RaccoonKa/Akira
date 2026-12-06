import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from core.logger import get_logger
from core.utils.config import get_user_data_path
from core.utils.platform_utils import subprocess_no_window_kwargs

logger = get_logger("git_commit_memory")

MAX_TRACKED_COMMITS = 50
GIT_LOG_SCAN_DEPTH = 100
GIT_COMMAND_TIMEOUT_SECONDS = 3.0
DEFAULT_PROMPT_COMMITS_LIMIT = 12
AKIRA_AUTHOR_MARKERS = ("akira", "akira-mira")
REQUIRED_COMMIT_FIELDS = (
    "seq_num",
    "hash",
    "short_hash",
    "repo_name",
    "branch",
    "author_name",
    "subject",
    "files_changed",
    "committed_at",
)

_AKIRA_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_GIT_LOG_FORMAT = "--format=%x1e%H%x1f%an%x1f%ae%x1f%at%x1f%s%x1f%b%x1f"
_SHORTSTAT_FILES_RE = re.compile(r"(\d+)\s+files?\s+changed")


def _parse_shortstat_files_changed(stat_text: str) -> int:
    match = _SHORTSTAT_FILES_RE.search(stat_text or "")
    if not match:
        return 0
    try:
        return int(match.group(1))
    except (TypeError, ValueError):
        return 0


def _is_akira_commit(author_name: str, author_email: str, body: str) -> bool:
    author_low = f"{author_name or ''} {author_email or ''}".lower()
    if any(marker in author_low for marker in AKIRA_AUTHOR_MARKERS):
        return True
    for line in (body or "").splitlines():
        low_line = line.strip().lower()
        if low_line.startswith("co-authored-by:") and any(
            marker in low_line for marker in AKIRA_AUTHOR_MARKERS
        ):
            return True
    return False


def _has_git_marker_in_ancestors(candidate: Path) -> bool:
    current = candidate if candidate.is_dir() else candidate.parent
    for parent in (current, *current.parents):
        if (parent / ".git").exists():
            return True
    return False


def _run_git_command(
    repo_dir: Path,
    args: list[str],
    timeout: float = GIT_COMMAND_TIMEOUT_SECONDS,
) -> tuple[int, str, str]:
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    kwargs = subprocess_no_window_kwargs()
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=env,
            **kwargs,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        logger.debug("Git command timed out in %s: git %s", repo_dir, " ".join(args))
        return -1, "", "timeout"
    except FileNotFoundError:
        logger.debug("Git executable not available when scanning %s", repo_dir)
        return -1, "", "git_not_found"
    except OSError as exc:
        logger.debug("OS error launching git in %s: %s", repo_dir, exc)
        return -1, "", str(exc)
    except Exception as exc:
        logger.debug("Git command error in %s: %s", repo_dir, exc)
        return -1, "", str(exc)


def _normalize_commit_record(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    full_hash = str(raw.get("hash", "") or "").strip()
    if not full_hash:
        return None
    try:
        committed_at = int(raw.get("committed_at", 0) or 0)
    except (TypeError, ValueError):
        committed_at = 0
    try:
        files_changed = max(0, int(raw.get("files_changed", 0) or 0))
    except (TypeError, ValueError):
        files_changed = 0
    item = {
        "seq_num": int(raw.get("seq_num", 0) or 0),
        "hash": full_hash,
        "short_hash": str(raw.get("short_hash", "") or full_hash[:7])[:7],
        "repo_name": str(raw.get("repo_name", "") or "").strip() or "repo",
        "branch": str(raw.get("branch", "") or "").strip() or "HEAD",
        "author_name": str(raw.get("author_name", "") or "").strip(),
        "subject": str(raw.get("subject", "") or "").strip(),
        "files_changed": files_changed,
        "committed_at": committed_at,
    }
    repo_path = str(raw.get("repo_path", "") or "").strip()
    if repo_path:
        item["repo_path"] = repo_path
    return item


class GitCommitMemory:
    """Thread-safe circular buffer of up to 50 recent Akira git commits."""

    def __init__(self, storage_path: str | Path | None = None, max_commits: int = MAX_TRACKED_COMMITS):
        self._lock = threading.RLock()
        self._explicit_storage_path = Path(storage_path) if storage_path is not None else None
        self._max_commits = max(1, int(max_commits))
        self._known_repo_paths: list[str] = []

    def get_storage_path(self) -> Path:
        if self._explicit_storage_path is not None:
            return self._explicit_storage_path
        target_path = Path(get_user_data_path("memory", "git_commits.json"))
        legacy_path = Path(get_user_data_path("git_commits.json"))
        if legacy_path != target_path and not target_path.exists() and legacy_path.exists():
            try:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(legacy_path, target_path)
            except Exception as exc:
                logger.warning("Failed to migrate legacy git_commits.json: %s", exc)
                return legacy_path
        return target_path

    def register_repo_path(self, repo_path: str | Path) -> None:
        raw_str = str(repo_path or "").strip()
        if not raw_str:
            return
        with self._lock:
            resolved = str(Path(raw_str).resolve()) if os.path.exists(raw_str) else raw_str
            if resolved not in self._known_repo_paths:
                self._known_repo_paths.append(resolved)
                if len(self._known_repo_paths) > 16:
                    self._known_repo_paths = self._known_repo_paths[-16:]

    def _read_state_locked(self) -> tuple[list[dict[str, Any]], list[str]]:
        path = self.get_storage_path()
        if not path.exists():
            return [], []
        try:
            raw_text = path.read_text(encoding="utf-8")
            parsed = json.loads(raw_text)
        except Exception as exc:
            logger.warning("Failed to read git commits storage %s: %s", path, exc)
            return [], []

        raw_commits: list[Any] = []
        known_repos: list[str] = []
        if isinstance(parsed, dict):
            raw_commits = parsed.get("commits") or []
            raw_known = parsed.get("known_repos") or []
            if isinstance(raw_known, list):
                known_repos = [str(p).strip() for p in raw_known if str(p or "").strip()]
        elif isinstance(parsed, list):
            raw_commits = parsed

        commits: list[dict[str, Any]] = []
        for idx, entry in enumerate(raw_commits, start=1):
            norm = _normalize_commit_record(entry)
            if norm is not None:
                if norm["seq_num"] <= 0:
                    norm["seq_num"] = idx
                commits.append(norm)
        return commits, known_repos

    def _write_state_locked(self, commits: list[dict[str, Any]], known_repos: list[str]) -> None:
        path = self.get_storage_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 1,
                "updated_at": int(time.time()),
                "known_repos": known_repos[-16:],
                "commits": commits,
            }
            tmp_path = path.with_suffix(".json.tmp")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_path, path)
        except Exception as exc:
            logger.warning("Failed to save git commits storage %s: %s", path, exc)

    def get_commits(self, limit: int = MAX_TRACKED_COMMITS) -> list[dict[str, Any]]:
        safe_limit = max(0, int(limit))
        if safe_limit == 0:
            return []
        with self._lock:
            commits, _ = self._read_state_locked()
            trimmed = commits[:safe_limit]
            result = []
            for idx, item in enumerate(trimmed, start=1):
                copy_item = dict(item)
                copy_item["seq_num"] = idx
                result.append(copy_item)
            return result

    def _collect_candidate_repos_locked(self, repo_paths: list[str | Path] | None, persisted_repos: list[str]) -> list[Path]:
        raw_candidates: list[Path] = []
        if repo_paths is not None:
            for entry in repo_paths:
                if entry is not None and str(entry).strip():
                    raw_candidates.append(Path(entry))
        else:
            raw_candidates.append(_AKIRA_REPO_ROOT)
            try:
                cwd_path = Path.cwd()
                if cwd_path != _AKIRA_REPO_ROOT:
                    raw_candidates.append(cwd_path)
            except OSError:
                pass
            for known in self._known_repo_paths:
                raw_candidates.append(Path(known))
            for persisted in persisted_repos:
                raw_candidates.append(Path(persisted))

        deduped: list[Path] = []
        seen_resolved: set[str] = set()
        for cand in raw_candidates:
            try:
                resolved = cand.resolve()
            except OSError:
                continue
            if not resolved.exists():
                continue
            probe_dir = resolved if resolved.is_dir() else resolved.parent
            if not _has_git_marker_in_ancestors(probe_dir):
                continue
            key = str(probe_dir)
            if key not in seen_resolved:
                seen_resolved.add(key)
                deduped.append(probe_dir)
        return deduped

    def _scan_single_repo(self, candidate_dir: Path) -> tuple[str, list[dict[str, Any]], int | None, int] | None:
        rc, root_out, _ = _run_git_command(candidate_dir, ["rev-parse", "--show-toplevel"])
        if rc != 0 or not root_out.strip():
            return None
        repo_root = Path(root_out.strip()).resolve()

        b_rc, branch_out, _ = _run_git_command(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])
        branch = branch_out.strip() if b_rc == 0 and branch_out.strip() else "HEAD"

        l_rc, log_out, _ = _run_git_command(
            repo_root,
            ["log", "-n", str(GIT_LOG_SCAN_DEPTH), "--root", "--shortstat", _GIT_LOG_FORMAT],
        )
        if l_rc != 0:
            return str(repo_root), [], None, 0

        records = [rec for rec in log_out.split("\x1e") if rec.strip()]
        raw_total = len(records)
        min_raw_ts: int | None = None
        akira_commits: list[dict[str, Any]] = []
        repo_name = repo_root.name or "repo"
        repo_root_str = str(repo_root)

        for order_idx, rec in enumerate(records):
            parts = rec.split("\x1f", 6)
            if len(parts) < 6:
                continue
            full_hash = parts[0].strip()
            if not full_hash:
                continue
            author_name = parts[1].strip()
            author_email = parts[2].strip()
            try:
                committed_at = int(parts[3].strip())
            except (TypeError, ValueError):
                committed_at = 0
            if min_raw_ts is None or committed_at < min_raw_ts:
                min_raw_ts = committed_at

            subject = parts[4].strip()
            body = parts[5]
            stat_tail = parts[6] if len(parts) > 6 else ""

            if not _is_akira_commit(author_name, author_email, body):
                continue

            files_changed = _parse_shortstat_files_changed(stat_tail)
            akira_commits.append(
                {
                    "hash": full_hash,
                    "short_hash": full_hash[:7],
                    "repo_name": repo_name,
                    "repo_path": repo_root_str,
                    "branch": branch,
                    "author_name": author_name,
                    "subject": subject,
                    "files_changed": files_changed,
                    "committed_at": committed_at,
                    "_order": order_idx,
                }
            )

        return repo_root_str, akira_commits, min_raw_ts, raw_total

    def scan_with_diff(
        self,
        repo_paths: list[str | Path] | None = None,
        limit: int = MAX_TRACKED_COMMITS,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
        with self._lock:
            existing_commits, persisted_repos = self._read_state_locked()
            candidate_dirs = self._collect_candidate_repos_locked(repo_paths, persisted_repos)

        scanned_repos: dict[str, tuple[list[dict[str, Any]], int | None, int]] = {}
        for cand_dir in candidate_dirs:
            scanned = self._scan_single_repo(cand_dir)
            if scanned is not None:
                root_str, repo_commits, min_raw_ts, raw_total = scanned
                scanned_repos[root_str] = (repo_commits, min_raw_ts, raw_total)

        with self._lock:
            existing_commits, persisted_repos = self._read_state_locked()
            previous_hashes = {item["hash"] for item in existing_commits}

            merged_known_repos = list(persisted_repos)
            for known in [*self._known_repo_paths, *scanned_repos.keys()]:
                if known and known not in merged_known_repos and os.path.isdir(known):
                    merged_known_repos.append(known)
            self._known_repo_paths = merged_known_repos[-16:]

            if not scanned_repos:
                safe_limit = max(1, min(int(limit), self._max_commits))
                current = existing_commits[:safe_limit]
                for idx, item in enumerate(current, start=1):
                    item["seq_num"] = idx
                return current, [], False

            combined: list[dict[str, Any]] = []
            seen_hashes: set[str] = set()

            for root_str, (repo_commits, _, _) in scanned_repos.items():
                for item in repo_commits:
                    h = item["hash"]
                    if h not in seen_hashes:
                        seen_hashes.add(h)
                        combined.append(dict(item))

            for old_item in existing_commits:
                h = old_item["hash"]
                if h in seen_hashes:
                    continue
                old_repo_path = str(old_item.get("repo_path", "") or "")
                if old_repo_path and old_repo_path in scanned_repos:
                    _, min_raw_ts, raw_total = scanned_repos[old_repo_path]
                    if raw_total < GIT_LOG_SCAN_DEPTH:
                        continue
                    if min_raw_ts is not None and int(old_item.get("committed_at", 0) or 0) >= min_raw_ts:
                        continue
                seen_hashes.add(h)
                old_copy = dict(old_item)
                old_copy["_order"] = 10000 + int(old_item.get("seq_num", 0) or 0)
                combined.append(old_copy)

            combined.sort(
                key=lambda item: (
                    -int(item.get("committed_at", 0) or 0),
                    int(item.get("_order", 0) or 0),
                    str(item.get("hash", "")),
                )
            )

            safe_limit = max(1, min(int(limit), self._max_commits))
            trimmed = combined[:safe_limit]

            final_commits: list[dict[str, Any]] = []
            for idx, item in enumerate(trimmed, start=1):
                clean_item = {
                    "seq_num": idx,
                    "hash": str(item["hash"]),
                    "short_hash": str(item["short_hash"])[:7],
                    "repo_name": str(item["repo_name"]),
                    "branch": str(item["branch"]),
                    "author_name": str(item["author_name"]),
                    "subject": str(item["subject"]),
                    "files_changed": int(item["files_changed"]),
                    "committed_at": int(item["committed_at"]),
                }
                if item.get("repo_path"):
                    clean_item["repo_path"] = str(item["repo_path"])
                final_commits.append(clean_item)

            new_commits = [dict(c) for c in final_commits if c["hash"] not in previous_hashes]
            changed = final_commits != existing_commits

            if changed or not self.get_storage_path().exists():
                self._write_state_locked(final_commits, self._known_repo_paths)

            return final_commits, new_commits, changed

    def scan_commits(
        self,
        repo_paths: list[str | Path] | None = None,
        limit: int = MAX_TRACKED_COMMITS,
    ) -> list[dict[str, Any]]:
        commits, _, _ = self.scan_with_diff(repo_paths=repo_paths, limit=limit)
        return commits

    def build_prompt_block(self, limit: int = DEFAULT_PROMPT_COMMITS_LIMIT) -> str:
        commits = self.get_commits(limit=limit)
        return format_commits_prompt_block(commits, limit=limit)


def format_commits_prompt_block(
    commits: list[dict[str, Any]],
    limit: int = DEFAULT_PROMPT_COMMITS_LIMIT,
) -> str:
    safe_limit = max(0, int(limit))
    if not commits or safe_limit == 0:
        return ""
    subset = list(commits)[:safe_limit]
    lines = [f"--- СВЕЖИЕ GIT-КОММИТЫ АКИРЫ (последние {len(subset)}) ---"]
    for idx, commit in enumerate(subset, start=1):
        seq = int(commit.get("seq_num", idx) or idx)
        short_hash = str(commit.get("short_hash") or str(commit.get("hash", ""))[:7])
        repo_name = str(commit.get("repo_name", "repo") or "repo")
        branch = str(commit.get("branch", "HEAD") or "HEAD")
        files_changed = int(commit.get("files_changed", 0) or 0)
        ts = int(commit.get("committed_at", 0) or 0)
        date_str = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts > 0 else "unknown"
        subject = str(commit.get("subject", "") or "").strip()
        if len(subject) > 100:
            subject = f"{subject[:97]}..."
        lines.append(
            f"#{seq} [{short_hash}] {repo_name}/{branch} ({date_str}, {files_changed} files): {subject}"
        )
    lines.append("--------------------------------------------------")
    return "\n".join(lines)


git_commit_memory = GitCommitMemory()


def scan_git_commits(
    repo_paths: list[str | Path] | None = None,
    limit: int = MAX_TRACKED_COMMITS,
    storage_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    manager = (
        GitCommitMemory(storage_path=storage_path, max_commits=MAX_TRACKED_COMMITS)
        if storage_path is not None
        else git_commit_memory
    )
    return manager.scan_commits(repo_paths=repo_paths, limit=limit)


def scan_git_commits_with_diff(
    repo_paths: list[str | Path] | None = None,
    limit: int = MAX_TRACKED_COMMITS,
    storage_path: str | Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    manager = (
        GitCommitMemory(storage_path=storage_path, max_commits=MAX_TRACKED_COMMITS)
        if storage_path is not None
        else git_commit_memory
    )
    return manager.scan_with_diff(repo_paths=repo_paths, limit=limit)


def load_git_commits(
    limit: int = MAX_TRACKED_COMMITS,
    storage_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    manager = (
        GitCommitMemory(storage_path=storage_path, max_commits=MAX_TRACKED_COMMITS)
        if storage_path is not None
        else git_commit_memory
    )
    return manager.get_commits(limit=limit)


def build_commits_prompt_block(
    limit: int = DEFAULT_PROMPT_COMMITS_LIMIT,
    storage_path: str | Path | None = None,
) -> str:
    manager = (
        GitCommitMemory(storage_path=storage_path, max_commits=MAX_TRACKED_COMMITS)
        if storage_path is not None
        else git_commit_memory
    )
    return manager.build_prompt_block(limit=limit)
