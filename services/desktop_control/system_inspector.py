import os
import shutil
import subprocess
import time
from typing import Any, Callable

from core.logger import get_logger
from core.utils.platform_utils import subprocess_no_window_kwargs
from services.agent_adapters.platform_helpers import detect_os_platform
from services.desktop_control.models import (
    ConfirmationPlan,
    DesktopActionResult,
    RiskLevel,
    new_plan_id,
)
from services.desktop_control.safety import is_protected_process

logger = get_logger("desktop_control.system_inspector")

_SKIP_FS_TYPES = frozenset({
    "squashfs",
    "tmpfs",
    "devtmpfs",
    "overlay",
    "ramfs",
    "proc",
    "sysfs",
    "cgroup",
    "cgroup2",
    "tracefs",
    "debugfs",
    "fuse.snapfuse",
})

_CPU_PRIME_CACHE: dict[int, Any] = {}
_CPU_LAST_PRIMED_TS: float = 0.0


def _import_psutil(psutil_mod: Any = None) -> Any:
    if psutil_mod is not None:
        return psutil_mod
    try:
        import psutil
        return psutil
    except Exception:
        return None


def _fmt_bytes_mb(num_bytes: int | float) -> float:
    return round(float(num_bytes) / (1024.0 * 1024.0), 1)


def _fmt_bytes_gb(num_bytes: int | float) -> float:
    return round(float(num_bytes) / (1024.0 * 1024.0 * 1024.0), 1)


def get_top_processes(
    sort_by: str = "ram",
    limit: int = 8,
    psutil_mod: Any = None,
    os_platform: str | None = None,
    sample_delay: float = 0.12,
) -> DesktopActionResult:
    global _CPU_LAST_PRIMED_TS
    plat = detect_os_platform(os_platform)
    ps = _import_psutil(psutil_mod)
    mode = "cpu" if str(sort_by or "").strip().lower() == "cpu" else "ram"
    action = f"top_processes_{mode}"
    if ps is None:
        return DesktopActionResult(
            ok=False,
            action=action,
            risk_level=RiskLevel.GREEN,
            summary="Модуль psutil недоступен — не могу прочитать список процессов.",
            os_platform=plat,
            status="unavailable",
            speak_text="Модуль psutil недоступен.",
        )

    rows: list[dict[str, Any]] = []
    procs_for_cpu: list[Any] = []
    now = time.monotonic()

    if mode == "cpu":
        need_sample = (now - _CPU_LAST_PRIMED_TS) > 10.0 or not _CPU_PRIME_CACHE
        for proc in ps.process_iter(["pid", "name", "memory_info"]):
            try:
                pid = int(proc.info.get("pid") or proc.pid)
                cached = _CPU_PRIME_CACHE.get(pid)
                target_proc = cached if cached is not None else proc
                if need_sample or cached is None:
                    target_proc.cpu_percent(None)
                    _CPU_PRIME_CACHE[pid] = target_proc
                procs_for_cpu.append(target_proc)
            except (ps.NoSuchProcess, ps.AccessDenied, ps.ZombieProcess):
                continue
            except Exception:
                continue

        if need_sample and sample_delay > 0.0:
            time.sleep(min(0.25, float(sample_delay)))
        _CPU_LAST_PRIMED_TS = time.monotonic()

        alive_pids: set[int] = set()
        for proc in procs_for_cpu:
            try:
                pid = int(proc.pid)
                alive_pids.add(pid)
                name = str(proc.name() or f"pid-{pid}")
                cpu = float(proc.cpu_percent(None) or 0.0)
                mem = proc.memory_info()
                rss = int(getattr(mem, "rss", 0) or 0)
                rows.append({"pid": pid, "name": name, "cpu_percent": round(cpu, 1), "ram_mb": _fmt_bytes_mb(rss)})
            except (ps.NoSuchProcess, ps.AccessDenied, ps.ZombieProcess):
                continue
            except Exception:
                continue
        stale = [p for p in _CPU_PRIME_CACHE if p not in alive_pids]
        for p in stale:
            _CPU_PRIME_CACHE.pop(p, None)
    else:
        for proc in ps.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
            try:
                info = proc.info
                pid = int(info.get("pid") or proc.pid)
                name = str(info.get("name") or f"pid-{pid}")
                mem = info.get("memory_info")
                rss = int(getattr(mem, "rss", 0) or 0)
                cpu = float(info.get("cpu_percent") or 0.0)
                rows.append({"pid": pid, "name": name, "cpu_percent": round(cpu, 1), "ram_mb": _fmt_bytes_mb(rss)})
            except (ps.NoSuchProcess, ps.AccessDenied, ps.ZombieProcess):
                continue
            except Exception:
                continue

    if mode == "cpu":
        rows.sort(key=lambda r: (r["cpu_percent"], r["ram_mb"]), reverse=True)
    else:
        rows.sort(key=lambda r: (r["ram_mb"], r["cpu_percent"]), reverse=True)

    top = rows[: max(1, int(limit))]
    header = "Топ процессов по CPU:" if mode == "cpu" else "Топ процессов по RAM:"
    lines = [header]
    for idx, item in enumerate(top, start=1):
        lines.append(
            f"{idx}. {item['name']} (PID {item['pid']}) — RAM {item['ram_mb']:.1f} МБ | CPU {item['cpu_percent']:.1f}%"
        )

    if top:
        lead = top[0]
        if mode == "cpu":
            speak = f"Больше всего процессор сейчас грузит {lead['name']} — {lead['cpu_percent']:.0f} процентов. Полный список в чате."
        else:
            speak = f"Больше всего памяти сейчас занимает {lead['name']} — {lead['ram_mb']:.0f} мегабайт. Полный список в чате."
    else:
        speak = "Не удалось получить список активных процессов."

    return DesktopActionResult(
        ok=True,
        action=action,
        risk_level=RiskLevel.GREEN,
        summary="\n".join(lines),
        details={"processes": top, "sort_by": mode},
        os_platform=plat,
        status="done",
        speak_text=speak,
    )


def get_disk_usage(
    psutil_mod: Any = None,
    os_platform: str | None = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    ps = _import_psutil(psutil_mod)
    if ps is None:
        return DesktopActionResult(
            ok=False,
            action="disk_usage",
            risk_level=RiskLevel.GREEN,
            summary="Модуль psutil недоступен — не могу проверить диски.",
            os_platform=plat,
            status="unavailable",
            speak_text="Модуль psutil недоступен.",
        )

    disks: list[dict[str, Any]] = []
    seen_mounts: set[str] = set()
    try:
        parts = ps.disk_partitions(all=False)
    except Exception as exc:
        return DesktopActionResult(
            ok=False,
            action="disk_usage",
            risk_level=RiskLevel.GREEN,
            summary=f"Не удалось прочитать разделы дисков: {exc}",
            os_platform=plat,
            status="error",
            speak_text="Не удалось получить данные о дисках.",
        )

    for part in parts:
        fstype = str(getattr(part, "fstype", "") or "").strip().lower()
        mount = str(getattr(part, "mountpoint", "") or "").strip()
        device = str(getattr(part, "device", "") or "").strip()
        if not mount or mount in seen_mounts:
            continue
        if fstype in _SKIP_FS_TYPES or mount.startswith("/snap/"):
            continue
        try:
            usage = ps.disk_usage(mount)
        except Exception:
            continue
        if getattr(usage, "total", 0) <= 0:
            continue
        seen_mounts.add(mount)
        disks.append(
            {
                "device": device,
                "mountpoint": mount,
                "fstype": fstype,
                "total_gb": _fmt_bytes_gb(usage.total),
                "used_gb": _fmt_bytes_gb(usage.used),
                "free_gb": _fmt_bytes_gb(usage.free),
                "percent": round(float(usage.percent), 1),
            }
        )

    if not disks:
        return DesktopActionResult(
            ok=False,
            action="disk_usage",
            risk_level=RiskLevel.GREEN,
            summary="Не найдено доступных разделов диска.",
            os_platform=plat,
            status="unavailable",
            speak_text="Не нашла доступных разделов диска.",
        )

    lines = ["Место на дисках:"]
    for d in disks:
        lines.append(
            f"• {d['mountpoint']} — свободно {d['free_gb']:.1f} ГБ из {d['total_gb']:.1f} ГБ (занято {d['percent']:.0f}%)"
        )
    main_disk = disks[0]
    speak = (
        f"На разделе {main_disk['mountpoint']} свободно {main_disk['free_gb']:.0f} гигабайт "
        f"из {main_disk['total_gb']:.0f}. Подробности в чате."
    )
    return DesktopActionResult(
        ok=True,
        action="disk_usage",
        risk_level=RiskLevel.GREEN,
        summary="\n".join(lines),
        details={"disks": disks},
        os_platform=plat,
        status="done",
        speak_text=speak,
    )


def find_port_owner(
    port: int,
    psutil_mod: Any = None,
    os_platform: str | None = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    ps = _import_psutil(psutil_mod)
    try:
        port_num = int(port)
    except (TypeError, ValueError):
        return DesktopActionResult(
            ok=False,
            action="port_owner",
            risk_level=RiskLevel.GREEN,
            summary="Укажи корректный номер порта (от 1 до 65535).",
            os_platform=plat,
            status="error",
        )
    if port_num < 1 or port_num > 65535:
        return DesktopActionResult(
            ok=False,
            action="port_owner",
            risk_level=RiskLevel.GREEN,
            summary=f"Порт {port_num} вне допустимого диапазона 1..65535.",
            os_platform=plat,
            status="error",
        )
    if ps is None:
        return DesktopActionResult(
            ok=False,
            action="port_owner",
            risk_level=RiskLevel.GREEN,
            summary="Модуль psutil недоступен — не могу проверить порты.",
            os_platform=plat,
            status="unavailable",
        )

    try:
        conns = ps.net_connections(kind="inet")
    except ps.AccessDenied:
        return DesktopActionResult(
            ok=False,
            action="port_owner",
            risk_level=RiskLevel.GREEN,
            summary=(
                f"Недостаточно прав для просмотра всех сетевых сокетов (порт {port_num}). "
                "Процессы других пользователей или системные службы скрыты ОС."
            ),
            details={"port": port_num, "access_denied": True},
            os_platform=plat,
            status="unavailable",
            speak_text=f"Не хватает прав, чтобы посмотреть, кто занимает порт {port_num}.",
        )
    except Exception as exc:
        return DesktopActionResult(
            ok=False,
            action="port_owner",
            risk_level=RiskLevel.GREEN,
            summary=f"Ошибка проверки порта {port_num}: {exc}",
            os_platform=plat,
            status="error",
        )

    matches: list[dict[str, Any]] = []
    seen_keys: set[tuple[int | None, str, str]] = set()
    for conn in conns:
        laddr = getattr(conn, "laddr", None)
        lport = getattr(laddr, "port", None) if laddr is not None else None
        if lport != port_num:
            continue
        pid = getattr(conn, "pid", None)
        status = str(getattr(conn, "status", "") or "")
        ip = str(getattr(laddr, "ip", "") or "")
        key = (pid, ip, status)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        proc_name = "неизвестно (нет прав)"
        if pid is not None:
            try:
                proc_name = str(ps.Process(pid).name() or f"pid-{pid}")
            except (ps.NoSuchProcess, ps.AccessDenied):
                proc_name = f"PID {pid} (нет прав)"
        matches.append({"pid": pid, "name": proc_name, "ip": ip, "status": status})

    if not matches:
        return DesktopActionResult(
            ok=True,
            action="port_owner",
            risk_level=RiskLevel.GREEN,
            summary=f"Порт {port_num} сейчас свободен (активных локальных сокетов не найдено).",
            details={"port": port_num, "matches": []},
            os_platform=plat,
            status="done",
            speak_text=f"Порт {port_num} сейчас свободен.",
        )

    lines = [f"Порт {port_num} занят:"]
    for m in matches:
        pid_part = f"PID {m['pid']}" if m["pid"] is not None else "PID скрыт"
        lines.append(f"• {m['name']} ({pid_part}) — {m['ip']}:{port_num} [{m['status']}]")
    first = matches[0]
    return DesktopActionResult(
        ok=True,
        action="port_owner",
        risk_level=RiskLevel.GREEN,
        summary="\n".join(lines),
        details={"port": port_num, "matches": matches},
        os_platform=plat,
        status="done",
        speak_text=f"Порт {port_num} занимает {first['name']}.",
    )


def get_docker_status(
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., Any] = subprocess.run,
    timeout: float = 3.0,
    os_platform: str | None = None,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    docker_bin = which_fn("docker")
    if not docker_bin:
        return DesktopActionResult(
            ok=False,
            action="docker_status",
            risk_level=RiskLevel.GREEN,
            summary="Docker не установлен или не найден в PATH.",
            os_platform=plat,
            status="unavailable",
            speak_text="Docker не установлен в системе.",
        )

    cmd = [docker_bin, "ps", "--format", "{{.Names}}\t{{.Status}}\t{{.Image}}"]
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": float(timeout),
        "shell": False,
    }
    if plat == "win32":
        kwargs.update(subprocess_no_window_kwargs())

    try:
        proc = run_fn(cmd, **kwargs)
    except Exception as exc:
        return DesktopActionResult(
            ok=False,
            action="docker_status",
            risk_level=RiskLevel.GREEN,
            summary=f"Docker недоступен: {exc}",
            os_platform=plat,
            status="unavailable",
            speak_text="Docker сейчас недоступен.",
        )

    if getattr(proc, "returncode", 1) != 0:
        err = str(getattr(proc, "stderr", "") or "").strip()
        return DesktopActionResult(
            ok=False,
            action="docker_status",
            risk_level=RiskLevel.GREEN,
            summary=f"Не удалось опросить Docker (демон выключен или нет прав): {err or 'ошибка'}",
            os_platform=plat,
            status="unavailable",
            speak_text="Docker-демон не запущен или нет прав доступа.",
        )

    raw_out = str(getattr(proc, "stdout", "") or "").strip()
    if not raw_out:
        return DesktopActionResult(
            ok=True,
            action="docker_status",
            risk_level=RiskLevel.GREEN,
            summary="Запущенных Docker-контейнеров сейчас нет.",
            details={"containers": []},
            os_platform=plat,
            status="done",
            speak_text="Запущенных Docker-контейнеров сейчас нет.",
        )

    containers: list[dict[str, str]] = []
    lines = ["Запущенные Docker-контейнеры:"]
    for row in raw_out.splitlines():
        parts = row.split("\t")
        cname = parts[0].strip() if len(parts) > 0 else ""
        cstatus = parts[1].strip() if len(parts) > 1 else ""
        cimage = parts[2].strip() if len(parts) > 2 else ""
        if not cname:
            continue
        containers.append({"name": cname, "status": cstatus, "image": cimage})
        lines.append(f"• {cname} ({cimage}) — {cstatus}")

    return DesktopActionResult(
        ok=True,
        action="docker_status",
        risk_level=RiskLevel.GREEN,
        summary="\n".join(lines),
        details={"containers": containers},
        os_platform=plat,
        status="done",
        speak_text=f"Сейчас запущено Docker-контейнеров: {len(containers)}.",
    )


def prepare_kill_process(
    target: str | int,
    force: bool = False,
    psutil_mod: Any = None,
    ttl_sec: float = 300.0,
    os_platform: str | None = None,
    own_pid: int | None = None,
    parent_pid: int | None = None,
) -> ConfirmationPlan | DesktopActionResult:
    plat = detect_os_platform(os_platform)
    ps = _import_psutil(psutil_mod)
    if ps is None:
        return DesktopActionResult(
            ok=False,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary="Модуль psutil недоступен — не могу управлять процессами.",
            os_platform=plat,
            status="unavailable",
        )

    raw_target = str(target or "").strip()
    if not raw_target:
        return DesktopActionResult(
            ok=False,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary="Укажи имя процесса или его PID.",
            os_platform=plat,
            status="error",
        )

    candidates: list[dict[str, Any]] = []
    if raw_target.isdigit():
        pid_num = int(raw_target)
        try:
            proc = ps.Process(pid_num)
            name = str(proc.name() or f"pid-{pid_num}")
            mem = proc.memory_info()
            rss = int(getattr(mem, "rss", 0) or 0)
            cpu = float(proc.cpu_percent(None) or 0.0)
            candidates.append({"pid": pid_num, "name": name, "ram_mb": _fmt_bytes_mb(rss), "cpu_percent": round(cpu, 1)})
        except (ps.NoSuchProcess, ps.AccessDenied) as exc:
            return DesktopActionResult(
                ok=False,
                action="kill_process",
                risk_level=RiskLevel.RED,
                summary=f"Процесс с PID {pid_num} не найден или недоступен ({exc}).",
                os_platform=plat,
                status="error",
            )
    else:
        needle = raw_target.lower()
        for proc in ps.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
            try:
                info = proc.info
                pname = str(info.get("name") or "")
                if needle in pname.lower():
                    mem = info.get("memory_info")
                    rss = int(getattr(mem, "rss", 0) or 0)
                    cpu = float(info.get("cpu_percent") or 0.0)
                    candidates.append(
                        {
                            "pid": int(info.get("pid") or proc.pid),
                            "name": pname,
                            "ram_mb": _fmt_bytes_mb(rss),
                            "cpu_percent": round(cpu, 1),
                        }
                    )
            except (ps.NoSuchProcess, ps.AccessDenied, ps.ZombieProcess):
                continue
        candidates.sort(key=lambda item: item["ram_mb"], reverse=True)

    if not candidates:
        return DesktopActionResult(
            ok=False,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary=f"Процесс '{raw_target}' не найден.",
            os_platform=plat,
            status="error",
        )

    chosen = candidates[0]
    protected, reason = is_protected_process(
        chosen["pid"],
        chosen["name"],
        own_pid=own_pid if own_pid is not None else os.getpid(),
        parent_pid=parent_pid if parent_pid is not None else os.getppid(),
    )
    if protected:
        return DesktopActionResult(
            ok=False,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary=f"Заблокировано: {reason}",
            os_platform=plat,
            status="error",
            speak_text=reason,
        )

    preview_lines = [
        f"Процесс: {chosen['name']}",
        f"PID: {chosen['pid']}",
        f"RAM: {chosen['ram_mb']:.1f} МБ  |  CPU: {chosen['cpu_percent']:.1f}%",
        f"Режим: {'принудительный (SIGKILL/kill)' if force else 'мягкое завершение (terminate)'}",
    ]
    if len(candidates) > 1:
        preview_lines.append(f"Найдено ещё похожих процессов: {len(candidates) - 1} (выбран самый тяжёлый по RAM)")

    return ConfirmationPlan(
        plan_id=new_plan_id(),
        action="kill_process",
        risk_level=RiskLevel.RED,
        title=f"Завершить процесс {chosen['name']}?",
        preview_lines=preview_lines,
        payload={
            "pid": chosen["pid"],
            "expected_name": chosen["name"],
            "force": bool(force),
            "ram_mb": chosen["ram_mb"],
            "cpu_percent": chosen["cpu_percent"],
        },
        expires_at=time.time() + float(ttl_sec),
    )


def execute_kill_process(
    pid: int,
    expected_name: str,
    force: bool = False,
    psutil_mod: Any = None,
    os_platform: str | None = None,
    own_pid: int | None = None,
    parent_pid: int | None = None,
    wait_timeout: float = 3.0,
) -> DesktopActionResult:
    plat = detect_os_platform(os_platform)
    ps = _import_psutil(psutil_mod)
    if ps is None:
        return DesktopActionResult(
            ok=False,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary="Модуль psutil недоступен.",
            os_platform=plat,
            status="unavailable",
        )

    protected, reason = is_protected_process(
        pid,
        expected_name,
        own_pid=own_pid if own_pid is not None else os.getpid(),
        parent_pid=parent_pid if parent_pid is not None else os.getppid(),
    )
    if protected:
        return DesktopActionResult(
            ok=False,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary=f"Заблокировано: {reason}",
            os_platform=plat,
            status="error",
        )

    try:
        proc = ps.Process(int(pid))
        actual_name = str(proc.name() or "")
    except ps.NoSuchProcess:
        return DesktopActionResult(
            ok=False,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary=f"Процесс {expected_name} (PID {pid}) уже не существует.",
            os_platform=plat,
            status="error",
        )
    except ps.AccessDenied:
        return DesktopActionResult(
            ok=False,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary=f"Нет прав на доступ к процессу PID {pid}.",
            os_platform=plat,
            status="error",
        )

    if actual_name.strip().lower() != str(expected_name or "").strip().lower():
        return DesktopActionResult(
            ok=False,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary=(
                f"Операция отменена ради безопасности: PID {pid} теперь принадлежит процессу "
                f"'{actual_name}', а не '{expected_name}'."
            ),
            details={"pid": int(pid), "expected_name": expected_name, "actual_name": actual_name},
            os_platform=plat,
            status="error",
        )

    prot_actual, reason_actual = is_protected_process(
        pid,
        actual_name,
        own_pid=own_pid if own_pid is not None else os.getpid(),
        parent_pid=parent_pid if parent_pid is not None else os.getppid(),
    )
    if prot_actual:
        return DesktopActionResult(
            ok=False,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary=f"Заблокировано: {reason_actual}",
            os_platform=plat,
            status="error",
        )

    try:
        proc.terminate()
        try:
            proc.wait(timeout=float(wait_timeout))
            return DesktopActionResult(
                ok=True,
                action="kill_process",
                risk_level=RiskLevel.RED,
                summary=f"Процесс {actual_name} (PID {pid}) мягко завершён.",
                details={"pid": int(pid), "name": actual_name, "method": "terminate"},
                os_platform=plat,
                status="done",
                speak_text=f"Процесс {actual_name} завершён.",
            )
        except ps.TimeoutExpired:
            if not force:
                return DesktopActionResult(
                    ok=False,
                    action="kill_process",
                    risk_level=RiskLevel.RED,
                    summary=(
                        f"Процесс {actual_name} (PID {pid}) не ответил на мягкое завершение за {wait_timeout:.0f} с. "
                        "Для принудительного закрытия повтори команду с «принудительно»."
                    ),
                    details={"pid": int(pid), "name": actual_name, "timeout": True},
                    os_platform=plat,
                    status="error",
                )
            proc.kill()
            proc.wait(timeout=2.0)
            return DesktopActionResult(
                ok=True,
                action="kill_process",
                risk_level=RiskLevel.RED,
                summary=f"Процесс {actual_name} (PID {pid}) принудительно завершён.",
                details={"pid": int(pid), "name": actual_name, "method": "kill"},
                os_platform=plat,
                status="done",
                speak_text=f"Процесс {actual_name} принудительно завершён.",
            )
    except ps.NoSuchProcess:
        return DesktopActionResult(
            ok=True,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary=f"Процесс {actual_name} (PID {pid}) завершился.",
            os_platform=plat,
            status="done",
        )
    except ps.AccessDenied:
        return DesktopActionResult(
            ok=False,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary=f"Недостаточно прав для завершения процесса {actual_name} (PID {pid}).",
            os_platform=plat,
            status="error",
        )
    except Exception as exc:
        return DesktopActionResult(
            ok=False,
            action="kill_process",
            risk_level=RiskLevel.RED,
            summary=f"Ошибка завершения процесса {actual_name} (PID {pid}): {exc}",
            os_platform=plat,
            status="error",
        )
