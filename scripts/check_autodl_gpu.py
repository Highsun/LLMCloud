"""Isolated loopback integration using the real Agent, Trainer and CUDA (Linux)."""

import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
from subprocess import Popen
import sys
from tempfile import mkdtemp
from threading import Thread
from time import monotonic, sleep

import httpx
import uvicorn

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from backend.app.core.config import Settings
from backend.app.main import create_app
from trainer.model_cache import resolve_model_paths
from worker.remote_agent import save_json

DATASET = b'{"instruction":"Repeat Alpha","input":"","output":"Alpha"}\n' * 8


def check(response, status):
    if response.status_code != status:
        try:
            code = response.json()["error"]["code"]
        except (ValueError, KeyError):
            code = ""
        raise RuntimeError(f"{response.request.method} {response.request.url.path} {response.status_code} (wanted {status}) {code}")
    return response


def wait_until(probe, timeout=180):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        found = probe()
        if found is not None:
            return found
        sleep(0.35)
    raise TimeoutError("Probe timed out")


class Faults:
    def __init__(self, app):
        self.app = app
        self.drop = {"/streams/metrics", "/finish"}
        self.dropped = set()
        self.disconnected_until = 0.0

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if path.startswith("/api/v1/agents/") and monotonic() < self.disconnected_until:
            return  # Close transport during the injected outage.
        suffix = next((value for value in self.drop if path.endswith(value)), None)
        if suffix is None:
            return await self.app(scope, receive, send)

        async def fault_send(message):
            if message["type"] == "http.response.start" and message["status"] == 200:
                if suffix not in self.dropped:
                    self.dropped.add(suffix)
                    if suffix == "/streams/metrics":
                        self.disconnected_until = monotonic() + 12
                    raise ConnectionAbortedError("deliberate ACK loss after handler commit")
            await send(message)

        await self.app(scope, receive, fault_send)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--agent-model", default="Qwen/Qwen2.5-0.5B-Instruct")
    parser.add_argument("--second-revision")
    parser.add_argument("--second-template-hash")
    parser.add_argument("--inference", action="store_true")
    parser.add_argument("--fresh-inference-node", action="store_true", help="Use a newly bound personal Agent after the platform goes offline")
    args = parser.parse_args()
    args.run_root.mkdir(parents=True, exist_ok=True)
    run = Path(mkdtemp(prefix="autodl-", dir=args.run_root)).resolve()
    print(f"run={run}", flush=True)
    os.umask(0o077)
    settings = Settings(_env_file=None, data_dir=run / "data", log_dir=run / "logs",
        auth_enabled=True, compute_enabled=True, compute_min_free_bytes=0,
        compute_default_min_memory_mib=4000, compute_second_min_memory_mib=4000,
        compute_second_enabled=bool(args.second_revision), compute_second_revision=args.second_revision,
        compute_second_template_sha256=args.second_template_hash, training_max_steps=2,
        compute_heartbeat_timeout_seconds=10)
    app = create_app(settings)
    wrapped = Faults(app)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(wrapped, log_level="warning", access_log=False))
    server_thread = Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    server_thread.start()
    proc = None
    report = {}
    try:
        wait_until(lambda: True if server.started else None, 15)
        with ExitStack() as resources:
            client = resources.enter_context(httpx.Client(base_url=f"{origin}/api/v1", timeout=110, trust_env=False))
            account = {"username": "autodl-admin", "password": "autodl-fixture-pass-2026"}
            user = check(client.post("/auth/register", json=account), 201).json()
            settings.compute_admin_ids.append(user["id"])
            check(client.post("/auth/login", json=account), 200)
            queued_data = check(client.post("/datasets", files={"file": ("training.jsonl", DATASET)}), 201).json()
            grant = check(client.post("/compute/enrollments", json={"kind": "platform", "name": "Local 3060"}), 201).json()
            agent = resources.enter_context(httpx.Client(base_url=f"{origin}/api/v1/agents", trust_env=False))
            credential = check(agent.post("/enroll", json={"code": grant["code"]}), 201).json()
            check(agent.post("/enroll", json={"code": grant["code"]}), 401)
            node_id = credential["node_id"]
            check(client.patch(f"/compute/nodes/{node_id}", json={"accepting": True}), 200)
            key = {"Idempotency-Key": "c6ce3da1-a8fe-4d1b-8e77-74a97c727bc3"}
            submission = {"dataset_id": queued_data["id"], "base_model": args.agent_model,
                "compute_target": {"kind": "platform"}, "config": {"max_seq_length": 128, "gradient_accumulation_steps": 1}}
            task = check(client.post("/tasks", json=submission, headers=key), 202).json()
            task_id = task["id"]
            assert task["status"] == "QUEUED" and task["execution"]["phase"] == "waiting_gpu", task["status"]
            assert check(client.post("/tasks", json=submission, headers=key), 200).json()["id"] == task_id
            work = run / "agent"
            work.mkdir(mode=0o700)
            save_json(work / "credentials.json", credential)
            cache = resolve_model_paths(cache_dir=args.cache_dir).cache_dir
            with (run / "agent.log").open("wb") as log:
                proc = Popen([sys.executable, "-m", "worker.remote_agent", "--server", origin,
                    "--allow-local-http", "--state-dir", str(work), "--gpu-lock-dir", str(run / "gpu"),
                    "--cache-dir", str(cache), "run"], cwd=PROJECT, stdout=log, stderr=log)

            saw_disconnected = False

            def completed():
                nonlocal saw_disconnected
                if proc.poll() is not None:
                    raise RuntimeError(f"Agent exited with status {proc.returncode}")
                view = check(client.get(f"/tasks/{task_id}"), 200).json()
                saw_disconnected |= view["execution"]["phase"] == "disconnected"
                if view["status"] == "FAILED":
                    raise RuntimeError(f"Training failed: {view['error_code']}")
                return view if view["status"] == "COMPLETED" else None

            view = wait_until(completed, 240)
            assert view["current_step"] == 2 and saw_disconnected
            assert view["execution"]["phase"] == "archived"
            metrics = check(client.get(f"/tasks/{task_id}/metrics"), 200).json()
            assert [item["step"] for item in metrics["items"]] == [1, 2]
            logs = check(client.get(f"/tasks/{task_id}/logs"), 200).json()
            assert logs["lines"]
            online = check(client.get(f"/tasks/{task_id}/adapter"), 200).content
            assert online
            report.update(model=view["base_model"], revision=view["model_revision"], task_id=task_id,
                          metrics=len(metrics["items"]), logs=len(logs["lines"]),
                          download_sha256=sha256(online).hexdigest(), ack_loss=sorted(wrapped.dropped))
            if args.inference and not args.fresh_inference_node:
                result = check(client.post("/inference", json={"task_id": task_id, "prompt": "Repeat Alpha",
                    "mode": "compare", "max_new_tokens": 4, "compute_target": {"kind": "platform"}}), 200).json()
                assert result["model_revision"] == view["model_revision"] and result["base"] and result["adapter"]
                report["comparison_tokens"] = [result["base"]["generated_tokens"], result["adapter"]["generated_tokens"]]
            wait_until(lambda: True if list((work / "jobs").glob("*/ack.json")) else None, 30)
            node = check(client.patch(f"/compute/nodes/{node_id}", json={"accepting": False}), 200).json()
            assert node["can_release"]
            proc.terminate()
            proc.wait(10)
            wait_until(lambda: True if not check(client.get("/compute/nodes"), 200).json()["platform_online"] else None, 20)
            assert check(client.get(f"/tasks/{task_id}"), 200).json()["status"] == "COMPLETED"
            assert check(client.get(f"/tasks/{task_id}/metrics"), 200).json() == metrics
            assert check(client.get(f"/tasks/{task_id}/logs"), 200).json() == logs
            offline = check(client.get(f"/tasks/{task_id}/adapter"), 200).content
            assert online == offline
            assert wrapped.dropped == wrapped.drop
            report.update(offline_history=True, offline_download=True, ack_replay=True, saw_disconnected=saw_disconnected)
            if args.fresh_inference_node:
                fresh = check(client.post("/compute/enrollments", json={"kind": "personal", "name": "New Agent"}), 201).json()
                replacement = check(agent.post("/enroll", json={"code": fresh["code"]}), 201).json()
                next_work = run / "replacement"
                next_work.mkdir(mode=0o700)
                save_json(next_work / "credentials.json", replacement)
                with (run / "replacement.log").open("wb") as log:
                    proc = Popen([sys.executable, "-m", "worker.remote_agent", "--server", origin,
                        "--allow-local-http", "--state-dir", str(next_work), "--gpu-lock-dir", str(run / "gpu"),
                        "--cache-dir", str(cache), "run"], cwd=PROJECT, stdout=log, stderr=log)

                def replacement_ready():
                    overview = check(client.get("/compute/nodes"), 200).json()
                    return next((item for item in overview["nodes"] if item["id"] == replacement["node_id"]
                                 and item["online"] and item["inventory"]["models"]), None)

                wait_until(replacement_ready, 90)
                result = check(client.post("/inference", json={"task_id": task_id, "prompt": "Repeat Alpha",
                    "mode": "compare", "max_new_tokens": 4, "compute_target": {
                        "kind": "personal", "node_id": replacement["node_id"]}}), 200).json()
                assert result["model_revision"] == view["model_revision"] and result["base"] and result["adapter"]
                report["comparison_tokens"] = [result["base"]["generated_tokens"], result["adapter"]["generated_tokens"]]
                report["replacement_personal_node"] = True
        print(json.dumps(report, ensure_ascii=False, indent=2))
        (run / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            proc.wait(10)
        server.should_exit = True
        server_thread.join(5)


if __name__ == "__main__":
    sys.exit(main())
