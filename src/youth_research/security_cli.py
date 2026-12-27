"""Offline archive security maintenance."""

import argparse
from pathlib import Path

from youth_research.application.auth_security_service import AuthSecurityService
from youth_research.application.task_calendar_service import ValidationError
from youth_research.config.paths import AppPaths
from youth_research.infrastructure.database.connection import ConnectionManager


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    recover = commands.add_parser("recover-admin-mfa")
    recover.add_argument("--user-id", required=True)
    recover.add_argument("--reason", required=True)
    recover.add_argument("--data-dir", type=Path)
    args = parser.parse_args(argv)
    database = AppPaths.from_environment(args.data_dir).database_path
    if not database.is_file():
        parser.error("Archive database does not exist")
    try:
        AuthSecurityService(ConnectionManager(database)).recover_admin_mfa(args.user_id, reason=args.reason)
    except ValidationError as exc:
        parser.error(str(exc))
    print("Administrator MFA reset. Enrollment is required at the next login.")


if __name__ == "__main__":
    main()
