"""Run an isolated, disposable API for browser tests (never the business store)."""

import argparse
from pathlib import Path
import sys
import tempfile

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core.config import Settings  # noqa: E402
from backend.app.main import create_app  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18000)
    parser.add_argument("--faults", action="store_true", help="Enable one-shot controls in this disposable server only")
    parser.add_argument("--compute", action="store_true", help="Enable accounts, AutoDL routes and disposable admin test control")
    parser.add_argument("--run-root", type=Path, help="Parent directory for the disposable SQLite and state")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="llmcloud-browser-", dir=args.run_root) as directory:
        root = Path(directory)
        settings = Settings(
            _env_file=None, data_dir=root / "data", log_dir=root / "logs",
            database_url="", api_prefix="/api/v1", auth_enabled=args.compute,
            compute_enabled=args.compute, compute_min_free_bytes=0,
        )
        app = create_app(settings)
        if args.compute:
            from backend.app.api.auth import require_user
            from fastapi import Depends

            @app.post("/__test__/autodl-admin")
            def become_admin(user=Depends(require_user)):
                settings.compute_admin_ids.append(user["id"])
                return {"ok": True}
        if args.faults:
            from scripts.browser_test_support import install_test_controls
            install_test_controls(app)
        if args.compute:
            from fastapi.staticfiles import StaticFiles
            app.mount("/", StaticFiles(directory=Path(__file__).resolve().parents[1] / "frontend/dist", html=True))
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
