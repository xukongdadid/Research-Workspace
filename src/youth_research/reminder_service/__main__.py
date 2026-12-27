from __future__ import annotations

import argparse
import time
from pathlib import Path

from youth_research.infrastructure.database.connection import ConnectionManager
from youth_research.reminder_service.service import ReminderService
from youth_research.reminder_service.service import ReminderSupervisor
from youth_research.reminder_service.runtime import worker_lock, require_formal_notifications, is_selected_formal_archive


def main() -> int:
    parser = argparse.ArgumentParser(description="YouthResearch independent reminder service")
    parser.add_argument("--database", required=True, help="Path to the YouthResearch SQLite database")
    parser.add_argument("--poll-seconds", type=float, default=60.0)
    args = parser.parse_args()
    database = Path(args.database)
    require_formal_notifications(database)
    if not is_selected_formal_archive(database):
        return 0
    with worker_lock(database) as acquired:
        if not acquired:
            return 0
        manager = ConnectionManager(database)
        service = ReminderService(manager)
        # A stable Windows toast tag makes retries replace the same notification.
        with manager.transaction() as conn:
            conn.execute("UPDATE reminder_logs SET status='failed', error_message='worker restarted' WHERE status='pending'")
        supervisor = ReminderSupervisor(service)
        stop = database.with_suffix('.reminder.stop')
        try:
            while not stop.exists():
                if not is_selected_formal_archive(database):
                    return 0
                if supervisor.scan_with_single_restart() is None:
                    return 1
                for _ in range(max(1, int(args.poll_seconds * 5))):
                    if stop.exists():
                        break
                    time.sleep(.2)
        finally:
            service.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
