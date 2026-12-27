"""Backend entry point; the supported desktop UI is Flutter."""
from __future__ import annotations

import sys


def main() -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if "--reminder" in sys.argv:
        sys.argv.remove("--reminder")
        from youth_research.reminder_service.__main__ import main as run
    else:
        from youth_research.flutter_bridge import main as run
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
