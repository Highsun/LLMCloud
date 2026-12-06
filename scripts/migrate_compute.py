"""Plan or explicitly apply the backed-up AutoDL SQLite migration."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core.compute_migration import migrate_compute
from backend.app.core.config import Settings
from backend.app.core.database import create_database_engine
from backend.app.core.worker_lock import WorkerInstanceLock


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--services-stopped", action="store_true")
    args = parser.parse_args()
    if args.apply and not args.services_stopped:
        parser.error("Stop API, all agents and workers, then pass --services-stopped")
    settings = Settings()
    engine = create_database_engine(settings.resolved_database_url)
    try:
        if args.apply:
            with WorkerInstanceLock(settings.log_dir):
                result = migrate_compute(engine, settings.data_dir, apply=True, services_stopped=True)
        else:
            result = migrate_compute(engine, settings.data_dir)
        print(json.dumps(result, ensure_ascii=False))
        return 2 if result["state"] == "unsupported" else 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
