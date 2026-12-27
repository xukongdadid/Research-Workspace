"""Launch the packaged backend module from a source checkout."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from youth_research.main import main
from youth_research.flutter_bridge import Bridge, _jsonable

if __name__ == "__main__":
    raise SystemExit(main())
