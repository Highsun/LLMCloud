"""Rehearse archive backup and restore from a stopped check_autodl_gpu.py fixture."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
import tarfile
from tempfile import mkdtemp

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core.config import Settings
from backend.app.main import create_app
from trainer.artifacts import sha256 as file_hash, verify_training_artifacts


def snapshot(source, target):
    with closing(sqlite3.connect((source / "data/llmcloud.db").as_uri() + "?mode=ro", uri=True)) as db:
        active = db.execute("SELECT count(*) FROM remote_executions WHERE state IN ('reserved','running','archiving')").fetchone()[0]
        if active:
            raise RuntimeError("Stop ingress and drain the disposable fixture first")
        with closing(sqlite3.connect(target / "llmcloud.db")) as backup:
            db.backup(backup)
            assert backup.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    for archive, base, members in (("data.tar", "data", ("datasets", "outputs")),
                                    ("logs.tar", "logs", ("tasks",))):
        with tarfile.open(target / archive, "x") as bundle:
            for member in members:
                bundle.add(source / base / member, arcname=member)
    return {name: file_hash(target / name) for name in ("data.tar", "logs.tar", "llmcloud.db")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Stopped GPU fixture with a completed report")
    parser.add_argument("--run-root", required=True, type=Path)
    args = parser.parse_args()
    source = args.source.resolve()
    evidence = json.loads((source / "report.json").read_text(encoding="utf-8"))
    task_id = evidence["task_id"]
    os.umask(0o077)
    restored = Path(mkdtemp(prefix="autodl-restore-", dir=args.run_root))
    backup = restored / "backup"
    backup.mkdir()
    checksums = snapshot(source, backup)
    data, logs = restored / "data", restored / "logs"
    for archive, root in (("data.tar", data), ("logs.tar", logs)):
        assert file_hash(backup / archive) == checksums[archive]
        with tarfile.open(backup / archive) as bundle:
            bundle.extractall(root, filter="data")
    database = data / "llmcloud.db"
    database.write_bytes((backup / "llmcloud.db").read_bytes())
    assert file_hash(database) == checksums["llmcloud.db"]
    with closing(sqlite3.connect(database)) as db:
        with db:
            db.execute("UPDATE compute_nodes SET accepting=0, last_seen=NULL")
    settings = Settings(_env_file=None, auth_enabled=True, compute_enabled=True, data_dir=data, log_dir=logs)
    with TestClient(create_app(settings)) as client:
        credentials = {"username": "autodl-admin", "password": "autodl-fixture-pass-2026"}
        assert client.post("/api/v1/auth/login", json=credentials).status_code == 200
        route = f"/api/v1/tasks/{task_id}"
        assert client.get(route).json()["status"] == "COMPLETED"
        assert len(client.get(route + "/metrics").json()["items"]) == evidence["metrics"]
        assert len(client.get(route + "/logs").json()["lines"]) == evidence["logs"]
        response = client.get(route + "/adapter")
        assert response.status_code == 200 and sha256(response.content).hexdigest() == evidence["download_sha256"]
        stranger = {"username": "restore-other", "password": "autodl-other-fixture-pass"}
        assert client.post("/api/v1/auth/register", json=stranger).status_code == 201
        assert client.post("/api/v1/auth/login", json=stranger).status_code == 200
        assert client.get(route).status_code == 404 and client.get(route + "/adapter").status_code == 404
    verified = verify_training_artifacts(data / "outputs" / task_id, expected_revision=evidence["revision"])
    report = {"state": "restored", "task_id": task_id, "download_sha256": evidence["download_sha256"],
              "manifest_sha256": file_hash(verified.result.manifest_path), "ownership_preserved": True,
              "archival_audit": True, "snapshots": checksums}
    (restored / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
