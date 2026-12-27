"""Independent, single-instance reminder worker lifecycle."""
from __future__ import annotations
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import time

@contextmanager
def worker_lock(database: Path):
    import msvcrt
    lock_path = database.with_suffix(".reminder.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    stream = lock_path.open("a+b")
    try:
        stream.seek(0)
        if stream.read(1) == b"":
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        stream.close()

def worker_is_running(database: Path) -> bool:
    if os.name != "nt":
        return False
    with worker_lock(database) as acquired:
        return not acquired

def start_reminder_worker(database: Path) -> int:
    require_formal_notifications(database)
    if os.name != "nt":
        raise RuntimeError("后台 Windows 提醒仅支持 Windows")
    stop_file = database.with_suffix(".reminder.stop")
    stop_file.unlink(missing_ok=True)
    executable = Path(sys.executable)
    if executable.name.lower() == "python.exe" and executable.with_name("pythonw.exe").exists():
        executable = executable.with_name("pythonw.exe")
    arguments = ([str(executable), "--reminder"] if getattr(sys, "frozen", False)
                 else [str(executable), "-m", "youth_research.reminder_service"])
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[2]) + os.pathsep + environment.get("PYTHONPATH", "")
    log_path = database.parent / "reminder-worker.log"
    with log_path.open("ab") as log:
        child = subprocess.Popen(arguments + ["--database", str(database), "--poll-seconds", "30"],
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=environment,
                                 creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS)
    return child.pid

def stop_reminder_worker(database: Path, timeout: float = 35) -> None:
    database.with_suffix(".reminder.stop").touch()
    if os.name != "nt":
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with worker_lock(database) as acquired:
            if acquired:
                return
        time.sleep(.1)
    raise RuntimeError("后台提醒尚未停止，请稍后重试")

def configure_startup(database: Path, enabled: bool) -> None:
    """A Unicode VBS launcher hides the worker and safely quotes filesystem paths."""
    require_formal_notifications(database)
    directory = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup"
    destination = directory / "YouthResearchReminder.vbs"
    if not enabled:
        destination.unlink(missing_ok=True)
        return
    executable = Path(sys.executable)
    if executable.name.lower() == "python.exe":
        executable = executable.with_name("pythonw.exe")
    args = ([str(executable), "--reminder"] if getattr(sys, "frozen", False)
            else [str(executable), "-m", "youth_research.reminder_service"])
    command = subprocess.list2cmdline(args + ["--database", str(database), "--poll-seconds", "30"])
    source = str(Path(__file__).resolve().parents[2])
    vbs = ('Set sh = CreateObject("WScript.Shell")\n'
           'sh.Environment("Process")("PYTHONPATH") = "' + source.replace('"', '""') + '"\n'
           'sh.Run "' + command.replace('"', '""') + '", 0, False\n')
    directory.mkdir(parents=True, exist_ok=True)
    destination.write_text(vbs, encoding="utf-16")


def require_formal_notifications(database: Path) -> None:
    from youth_research.config.storage_profiles import MANIFEST, read_profile
    root = database.resolve().parent.parent
    if (root / MANIFEST).exists() and read_profile(root).kind != "formal":
        raise ValueError("测试/演示存档不允许启动系统提醒或修改开机启动")


def is_selected_formal_archive(database: Path) -> bool:
    """Old startup shortcuts must not send reminders from a different archive."""
    import sqlite3
    from contextlib import closing
    from youth_research.config.storage_profiles import ProfileCatalog, formal_root
    catalog = ProfileCatalog.from_environment()
    path = catalog.root / "catalog.sqlite"
    if not path.exists():
        return True  # A legacy standalone worker, before archive registration.
    root = database.resolve().parent.parent
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        registered = conn.execute("SELECT id FROM profiles WHERE root=?", (str(root),)).fetchone()
        if not registered:
            return True
        selected = conn.execute("SELECT value FROM preferences WHERE key='active_formal'").fetchone()
    return registered[0] == selected[0] if selected else root == formal_root()
