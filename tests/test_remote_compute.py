"""Remote HTTP, SQLite and archive faults with explicit CPU test fixtures."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep, time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from backend.app.core.compute_migration import migrate_compute
from backend.app.core.config import Settings
from backend.app.core.database import create_database_engine
from backend.app.core.task_contract import DEFAULT_MODEL_REVISION, PublishOutcome
from backend.app.main import create_app
from backend.app.models.compute_entities import ComputeAdminInvite, ComputeNode
from backend.app.models.compute_schemas import STREAM_BYTES
from backend.app.services.remote_inference import RemoteInference
from backend.app.services.auth import AuthService
from backend.app.models.inference_schemas import InferenceRequest
from trainer.artifacts import sha256 as digest_file
from trainer.contracts import TrainRequest
from trainer.model_cache import MODEL_ID, SECOND_MODEL_ID
from trainer.remote_files import ARTIFACT_FILES
from worker_support import RAW, synthetic_train

API = "/api/v1"
DATA = RAW * 2
VIRTUAL_GPU = {"protocol": 1, "agent_version": "cpu-fixture", "gpu": "Synthetic GPU",
    "memory_mib": 16384, "precisions": ["bf16"],
    "models": [{"model_id": MODEL_ID, "revision": DEFAULT_MODEL_REVISION}]}


class Publisher:
    def __init__(self):
        self.calls = 0

    def publish(self, *_args):
        self.calls += 1
        return PublishOutcome.ACCEPTED


@unittest.skipUnless(os.name == "posix", "Remote file locking and auditing use Linux")
class RemoteComputeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.settings = Settings(_env_file=None, auth_enabled=True, compute_enabled=True,
            data_dir=self.root / "data", log_dir=self.root / "logs", compute_min_free_bytes=0,
            training_max_steps=2, compute_account_queue_limit=2)
        self.publisher = Publisher()
        self.app = create_app(self.settings, task_publisher=self.publisher)
        self.owner = self.enterContext(TestClient(self.app))
        self.other = TestClient(self.app)
        self.addCleanup(self.other.close)
        self.gpu = TestClient(self.app)
        self.addCleanup(self.gpu.close)
        self.remote = self.app.state.remote_compute
        self.admin = self.account(self.owner, "owner")
        self.stranger = self.account(self.other, "stranger")
        self.settings.compute_admin_ids.append(self.admin)
        self.dataset_id = self.dataset(self.owner)

    def checked(self, response, status):
        self.assertEqual(response.status_code, status, response.text[:600])
        return response.json() if response.content and response.headers.get("Content-Type", "").startswith("application/json") else response

    def account(self, client, name):
        credentials = {"username": name, "password": "cpu-fixture-password-2026"}
        user = self.checked(client.post(API + "/auth/register", json=credentials), 201)
        self.checked(client.post(API + "/auth/login", json=credentials), 200)
        return user["id"]

    def dataset(self, client):
        return self.checked(client.post(API + "/datasets", files={"file": ("training.jsonl", DATA)}), 201)["id"]

    def bind(self, client=None, kind="platform", *, heartbeat=True):
        client = client or self.owner
        enrollment = self.checked(client.post(API + "/compute/enrollments",
            json={"kind": kind, "name": "Test node"}), 201)
        credential = self.checked(self.gpu.post(API + "/agents/enroll", json={"code": enrollment["code"]}), 201)
        headers = {"Authorization": "Bearer " + credential["token"]}
        node_id = credential["node_id"]
        self.checked(client.patch(f"{API}/compute/nodes/{node_id}", json={"accepting": True}), 200)
        if heartbeat:
            self.heartbeat(headers)
        return node_id, headers

    def heartbeat(self, headers, **inventory):
        return self.checked(self.gpu.post(API + "/agents/heartbeat",
            json={**VIRTUAL_GPU, **inventory}, headers=headers), 200)

    def submit(self, client=None, **body):
        client = client or self.owner
        data = {"dataset_id": self.dataset_id, "config": {"lora_r": 1, "target_modules": ["q_proj"],
                "gradient_accumulation_steps": 1}, **body}
        return client.post(API + "/tasks", json=data)

    def claim(self, headers):
        return self.gpu.post(API + "/agents/claim", headers=headers)

    def test_admin_invite_grants_platform_access_once(self):
        self.settings.compute_admin_invite = SecretStr("a" * 32 + ":012345")
        self.assertTrue(self.owner.get(API + "/auth/config").json()["admin_registration_enabled"])
        credentials = {"username": "invited-admin", "password": "fixture-invited-password"}
        bad = self.gpu.post(API + "/auth/register", json={**credentials, "admin_code": "bad-123456"})
        self.checked(bad, 422)
        self.assertNotIn("bad-123456", bad.text)
        self.checked(self.gpu.post(API + "/auth/register", json={**credentials, "username": "owner",
            "admin_code": "012345"}), 409)
        created = self.checked(self.gpu.post(API + "/auth/register", json={**credentials, "admin_code": "012345"}), 201)
        self.assertNotIn("admin_code", created)
        self.checked(self.gpu.post(API + "/auth/register", json={**credentials, "username": "second-admin",
            "admin_code": "012345"}), 403)
        self.assertEqual(self.owner.get(API + "/auth/config").json(), {"enabled": True})
        self.settings.compute_admin_invite = None
        self.checked(self.gpu.post(API + "/auth/login", json=credentials), 200)
        status = self.checked(self.gpu.get(API + "/compute/nodes"), 200)
        self.assertTrue(status["admin"])
        self.assertTrue(status["platform_allowed"])
        enrollment = self.checked(self.gpu.post(API + "/compute/enrollments", json={"kind": "platform", "name": "Invited GPU"}), 201)
        self.checked(self.owner.post(API + "/agents/enroll", json={"code": enrollment["code"]}), 201)
        self.checked(self.other.post(API + "/compute/enrollments", json={"kind": "platform", "name": "Denied GPU"}), 403)

    def test_admin_invite_failure_limit_survives_service_recreation(self):
        self.settings.compute_admin_invite = SecretStr("b" * 32 + ":012345")
        credentials = {"username": "candidate", "password": "fixture-invited-password"}
        for _ in range(5):
            self.checked(self.gpu.post(API + "/auth/register", json={**credentials, "admin_code": "222222"}), 401)
        current = self.app.state.auth_service
        self.app.state.auth_service = AuthService(current.sessions, self.settings)
        self.assertEqual(self.owner.get(API + "/auth/config").json(), {"enabled": True})
        self.checked(self.gpu.post(API + "/auth/register", json={**credentials, "admin_code": "012345"}), 429)
        self.checked(self.gpu.post(API + "/auth/register", json=credentials), 201)

    def test_concurrent_admin_registration_redeems_only_once(self):
        self.settings.compute_admin_invite = SecretStr("c" * 32 + ":012345")

        def register(username):
            return self.gpu.post(API + "/auth/register", json={"username": username,
                "password": "fixture-invited-password", "admin_code": "012345"}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(register, ("admin-one", "admin-two")), (201, 403))
        with self.remote.transaction(write=False) as session:
            grant = session.get(ComputeAdminInvite, "c" * 32)
            self.assertIsNotNone(grant.redeemed_by)
            self.assertIsNotNone(grant.redeemed_at)

    def detail(self, task_id):
        return self.checked(self.owner.get(f"{API}/tasks/{task_id}"), 200)

    def stream(self, execution, headers, kind, data, offset=0):
        return self.gpu.put(f"{API}/agents/executions/{execution}/streams/{kind}", content=data,
            headers={**headers, "X-Content-SHA256": sha256(data).hexdigest(), "X-Start-Offset": str(offset)})

    def upload(self, execution, headers, name, data):
        return self.gpu.put(f"{API}/agents/executions/{execution}/files/{name}",
            content=data, headers={**headers, "X-Content-SHA256": sha256(data).hexdigest()})

    def finish(self, execution, headers, outcome):
        return self.gpu.post(f"{API}/agents/executions/{execution}/finish", headers=headers, json={"outcome": outcome})

    def stage(self, assigned, headers):
        spec = assigned["snapshot"]
        response = self.gpu.get(f"{API}/agents/executions/{assigned['id']}/inputs/dataset", headers=headers)
        self.assertEqual(response.content, DATA)
        dataset = self.root / "fixture.jsonl"
        dataset.write_bytes(response.content)
        task = spec["task_id"]
        parent = self.root / assigned["id"]
        output = parent / "outputs" / task
        log = parent / f"{task}.log"
        request = TrainRequest(task_id=task, base_model=spec["base_model"], model_revision=spec["model_revision"],
            dataset_path=dataset, output_dir=output, log_path=log, cache_dir=self.root / "fake-cache",
            config=spec["config"], runtime=spec["runtime"])
        synthetic_train(request)
        log.write_bytes(b'{"recorded_at":"2026-12-06T03:10:00Z","stage":"model_loading"}\n')
        chunks = {"metrics": output / "metrics.jsonl", "log": log}
        execution = assigned["id"]
        for kind, path in chunks.items():
            data = path.read_bytes()
            split = len(data) // 2
            first = self.checked(self.stream(execution, headers, kind, data[:split]), 200)
            self.assertEqual(first["next_offset"], split)
            self.checked(self.stream(execution, headers, kind, data[-1:], len(data)), 409)
            self.checked(self.stream(execution, headers, kind, b"X", 0), 409)
            self.assertEqual(self.checked(self.stream(execution, headers, kind, data[:split]), 200), first)
            self.checked(self.stream(execution, headers, kind, data[split:], split), 200)
        for name, member in ARTIFACT_FILES.items():
            path = output / member
            if path.exists():
                self.checked(self.upload(execution, headers, name, path.read_bytes()), 200)
        return {"kind": "training", "manifest_sha256": digest_file(output / "manifest.json"),
            **{kind: {"size_bytes": path.stat().st_size, "sha256": digest_file(path)} for kind, path in chunks.items()}}

    def test_personal_ownership_platform_permissions_and_cancel(self):
        self.checked(self.other.post(API + "/compute/enrollments", json={"kind": "platform", "name": "denied"}), 403)
        self.settings.compute_platform_default_allowed = False
        self.checked(self.submit(self.other, dataset_id=self.dataset(self.other)), 403)
        node, headers = self.bind(self.other, "personal")
        visible = self.checked(self.owner.get(API + "/compute/nodes"), 200)
        self.assertNotIn(node, [item["id"] for item in visible["nodes"]])
        self.checked(self.owner.patch(f"{API}/compute/nodes/{node}", json={"accepting": False}), 404)
        target = {"kind": "personal", "node_id": node}
        self.checked(self.submit(compute_target=target), 404)
        self.checked(self.submit(self.other, compute_target=target), 404)
        dataset = self.dataset(self.other)
        queued = self.checked(self.submit(self.other, dataset_id=dataset, compute_target=target), 202)
        path = f"{API}/tasks/{queued['id']}/cancel"
        self.checked(self.owner.post(path), 404)
        self.checked(self.other.post(path), 204)
        self.checked(self.other.post(path), 204)
        self.checked(self.claim(headers), 204)
        self.assertEqual(self.checked(self.other.get(f"{API}/tasks/{queued['id']}"), 200)["error_code"], "TASK_CANCELLED")
        self.assertEqual(self.publisher.calls, 0)

    def test_platform_access_defaults_to_open_and_admin_can_pause_queued_work(self):
        _, headers = self.bind()
        users = API + "/compute/platform-users"
        access = f"{users}/{self.stranger}"
        self.checked(self.gpu.get(users), 401)
        self.checked(self.other.get(users), 403)
        self.checked(self.other.patch(access, json={"allowed": False}), 403)
        self.checked(self.owner.patch(f"{users}/{self.admin}", json={"allowed": False}), 404)
        listed = self.checked(self.owner.get(users, params={"username": "STR"}), 200)
        self.assertEqual(listed, {"users": [{"id": self.stranger, "username": "stranger",
                                           "display_name": None, "allowed": True}], "has_more": False})
        self.assertTrue(self.checked(self.other.get(API + "/compute/nodes"), 200)["platform_allowed"])

        dataset = self.dataset(self.other)
        job = self.checked(self.submit(self.other, dataset_id=dataset), 202)
        self.assertFalse(self.checked(self.owner.patch(access, json={"allowed": False}), 200)["allowed"])
        self.assertFalse(self.checked(self.owner.get(users), 200)["users"][0]["allowed"])
        self.assertFalse(self.checked(self.other.get(API + "/compute/nodes"), 200)["platform_allowed"])
        self.checked(self.submit(self.other, dataset_id=dataset), 403)
        self.checked(self.claim(headers), 204)
        detail = self.checked(self.other.get(f"{API}/tasks/{job['id']}"), 200)
        self.assertEqual(detail["status"], "QUEUED")
        self.assertIn("暂停", detail["execution"]["diagnostic"])

        self.assertTrue(self.checked(self.owner.patch(access, json={"allowed": True}), 200)["allowed"])
        assignment = self.checked(self.claim(headers), 200)
        self.assertEqual(assignment["snapshot"]["task_id"], job["id"])
        self.checked(self.owner.patch(access, json={"allowed": False}), 200)
        self.assertEqual(self.checked(self.claim(headers), 200)["id"], assignment["id"])

    def test_platform_access_keeps_configured_legacy_members_until_explicitly_changed(self):
        self.settings.compute_platform_user_ids.append(self.stranger)
        third = TestClient(self.app)
        self.addCleanup(third.close)
        third_id = self.account(third, "another-user")
        nodes = API + "/compute/nodes"
        self.assertFalse(self.checked(third.get(nodes), 200)["platform_allowed"])
        self.assertTrue(self.checked(self.other.get(nodes), 200)["platform_allowed"])
        self.settings.compute_platform_default_allowed = True
        self.assertTrue(self.checked(third.get(nodes), 200)["platform_allowed"])
        self.settings.compute_platform_default_allowed = False
        path = API + "/compute/platform-users"
        self.checked(self.owner.patch(f"{path}/{third_id}", json={"allowed": True}), 200)
        self.checked(self.owner.patch(f"{path}/{self.stranger}", json={"allowed": False}), 200)
        self.assertTrue(self.checked(third.get(nodes), 200)["platform_allowed"])
        self.assertFalse(self.checked(self.other.get(nodes), 200)["platform_allowed"])

    def test_admin_can_reconcile_stopped_personal_execution_without_reading_its_task(self):
        node, token = self.bind(self.other, "personal")
        task = self.checked(self.submit(self.other, dataset_id=self.dataset(self.other),
            compute_target={"kind": "personal", "node_id": node}), 202)
        job = self.checked(self.claim(token), 200)
        body = {"node_id": node, "execution_id": job["id"], "confirmed_stopped": True}
        path = API + "/compute/reconcile"
        self.checked(self.other.post(path, json=body), 403)
        self.checked(self.owner.post(path, json=body), 409)
        self.checked(self.other.patch(f"{API}/compute/nodes/{node}", json={"accepting": False}), 200)
        with self.remote.transaction() as session:
            session.get(ComputeNode, node).last_seen = 0
        self.checked(self.owner.post(path, json=body), 204)
        self.checked(self.owner.get(f"{API}/tasks/{task['id']}"), 404)
        self.assertEqual(self.checked(self.other.get(f"{API}/tasks/{task['id']}"), 200)["error_code"],
                         "WORKER_INTERRUPTED")

    def test_concurrent_claim_quota_and_offline_slot_preservation(self):
        _, first = self.bind()
        _, second = self.bind()
        task = self.checked(self.submit(), 202)
        pending = self.checked(self.submit(), 202)
        self.checked(self.submit(), 429)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.claim, (first, second)))
        self.assertEqual(sorted(response.status_code for response in results), [200, 204])
        index = next(i for i, value in enumerate(results) if value.status_code == 200)
        winner, loser = (first, second) if index == 0 else (second, first)
        assignment = results[index].json()
        self.assertEqual(task["id"], assignment["snapshot"]["task_id"])
        self.assertEqual(self.checked(self.claim(winner), 200)["id"], assignment["id"])
        self.checked(self.gpu.get(f"{API}/agents/executions/{assignment['id']}/inputs/dataset", headers=loser), 404)
        self.checked(self.owner.post(f"{API}/tasks/{task['id']}/cancel"), 409)
        self.checked(self.claim(loser), 204)
        with self.remote.transaction() as session:
            for gpu in session.scalars(select(ComputeNode)):
                gpu.last_seen = 0
        self.assertEqual(self.detail(task["id"])["execution"]["phase"], "disconnected")
        self.assertEqual(self.detail(pending["id"])["status"], "QUEUED")
        self.assertEqual(self.checked(self.claim(winner), 200)["id"], assignment["id"])
        fresh = self.checked(self.owner.get(API + "/compute/nodes"), 200)
        holder = next(item for item in fresh["nodes"] if item["active_execution_id"])
        stopped = self.checked(self.owner.patch(f"{API}/compute/nodes/{holder['id']}", json={"accepting": False}), 200)
        self.assertFalse(stopped["can_release"])
        self.checked(self.owner.patch(f"{API}/compute/nodes/{holder['id']}", json={"revoke": True}), 409)
        reconciled = self.checked(self.owner.patch(f"{API}/compute/nodes/{holder['id']}",
            json={"stopped_execution_id": assignment["id"]}), 200)
        self.assertTrue(reconciled["can_release"])

    def test_cancel_and_claim_race_has_one_winner(self):
        _, headers = self.bind()
        task = self.checked(self.submit(), 202)
        with ThreadPoolExecutor(max_workers=2) as pool:
            taking = pool.submit(self.claim, headers)
            cancelling = pool.submit(self.owner.post, f"{API}/tasks/{task['id']}/cancel")
            results = taking.result().status_code, cancelling.result().status_code
        self.assertIn(results, [(200, 409), (204, 204)])

    def test_model_compatibility_and_queue_expiry(self):
        _, headers = self.bind(heartbeat=False)
        self.heartbeat(headers, memory_mib=1024)
        self.checked(self.submit(), 422)
        self.heartbeat(headers, models=[{"model_id": MODEL_ID, "revision": "a" * 40}])
        queued = self.checked(self.submit(), 202)
        self.assertEqual(queued["execution"]["phase"], "waiting_model")
        self.checked(self.claim(headers), 204)
        self.checked(self.submit(base_model=SECOND_MODEL_ID), 422)
        with self.remote.transaction() as session:
            row = self.remote.training(session, queued["id"])
            row.deadline = time() - 1
        self.checked(self.claim(headers), 204)
        self.assertEqual(self.detail(queued["id"])["error_code"], "QUEUE_EXPIRED")

    def test_archive_failures_disk_limit_and_replay(self):
        _, headers = self.bind()
        task = self.checked(self.submit(), 202)
        assignment = self.checked(self.claim(headers), 200)
        execution = assignment["id"]
        self.checked(self.stream(execution, headers, "log", b"x", STREAM_BYTES), 413)
        with patch.object(self.remote.storage, "free", return_value=0):
            self.checked(self.stream(execution, headers, "log", b"retry"), 503)
            self.checked(self.upload(execution, headers, "manifest", b"retry"), 503)
        outcome = self.stage(assignment, headers)
        staged = self.checked(self.owner.get(f"{API}/tasks/{task['id']}/metrics"), 200)
        self.assertEqual(len(staged["items"]), 2)
        self.checked(self.finish(execution, headers, dict(outcome, manifest_sha256="a" * 64)), 409)
        self.assertEqual(self.detail(task["id"])["status"], "RUNNING")
        self.checked(self.owner.get(f"{API}/tasks/{task['id']}/adapter"), 409)
        rename = Path.rename
        storage = self.remote.storage
        stage_dir = storage.bundle(execution, task["id"])
        stage_log = storage.stream(execution, "log")

        def before_first_rename(source, destination):
            if source == stage_dir:
                raise OSError("crash after committing archive intent")
            return rename(source, destination)

        def before_log_rename(source, destination):
            if source == stage_log:
                raise OSError("crash after publishing only bundle")
            return rename(source, destination)

        with patch.object(Path, "rename", before_first_rename):
            self.checked(self.finish(execution, headers, outcome), 503)
        self.assertEqual(self.detail(task["id"])["execution"]["phase"], "archiving")
        with patch.object(Path, "rename", before_log_rename):
            self.checked(self.finish(execution, headers, outcome), 503)
        with patch.object(storage, "commit_archive", side_effect=OSError("crash before SQL commit")):
            self.checked(self.finish(execution, headers, outcome), 503)
        self.assertEqual(self.detail(task["id"])["status"], "RUNNING")
        # A wall-clock step during recovery must not strand a valid archive.
        from datetime import datetime, timezone
        with patch("backend.app.services.remote_artifacts.utcnow", return_value=datetime(2000, 1, 1, tzinfo=timezone.utc)):
            storage.maintenance()
        final_task = self.detail(task["id"])
        self.assertEqual(final_task["status"], "COMPLETED")
        self.assertGreaterEqual(final_task["finished_at"], final_task["started_at"])
        renamed = self.checked(self.owner.patch(f"{API}/tasks/{task['id']}", json={"name": "归档实验"}), 200)
        self.assertEqual(renamed, {**final_task, "name": "归档实验"})
        final = self.owner.get(f"{API}/tasks/{task['id']}/adapter")
        self.assertEqual(final.status_code, 200)
        self.checked(self.finish(execution, headers, outcome), 200)
        self.checked(self.finish(execution, headers, dict(outcome, manifest_sha256="a" * 64)), 409)
        self.checked(self.owner.get(f"{API}/tasks/{task['id']}/metrics",
            params={"source_id": staged["source_id"], "cursor": staged["next_cursor"]}), 409)

    def test_remote_inference_reserves_same_slot_and_keeps_it_until_cleanup(self):
        _, headers = self.bind()
        task = self.checked(self.submit(), 202)
        assignment = self.checked(self.claim(headers), 200)
        outcome = self.stage(assignment, headers)
        for _ in range(3):
            response = self.finish(assignment["id"], headers, outcome)
            if response.status_code != 503:
                break
            sleep(0.1)
        self.checked(response, 200)
        self.heartbeat(headers, models=[{"model_id": MODEL_ID, "revision": DEFAULT_MODEL_REVISION,
            "template_sha256": sha256(b"synthetic test template\n").hexdigest()}])
        request = InferenceRequest(task_id=task["id"], prompt="synthetic", mode="compare")
        repository = RemoteInference(self.remote, self.admin)
        job = uuid4()
        self.assertIsNone(repository.reserve(job, request, time() + 10, time() + 90))
        self.assertEqual(repository.reserve(uuid4(), request, time() + 10, time() + 90), "GPU_BUSY")
        pending = self.checked(self.submit(), 202)
        result = self.checked(self.claim(headers), 200)
        self.assertEqual(result["kind"], "inference")
        self.assertEqual(result["snapshot"]["model_revision"], DEFAULT_MODEL_REVISION)
        self.checked(self.gpu.get(f"{API}/agents/executions/{job}/inputs/dataset", headers=headers), 404)
        repository.cancel_inference(job)
        self.assertTrue(self.checked(self.claim(headers), 200)["cancelled"])
        self.assertEqual(self.detail(pending["id"])["status"], "QUEUED")
        self.checked(self.finish(str(job), headers, {"kind": "failure", "code": "REMOTE_TIMEOUT"}), 200)
        self.assertEqual(repository.get_inference(job)[:2], ("FINISHED", "INFERENCE_TIMEOUT"))
        self.assertEqual(self.checked(self.claim(headers), 200)["snapshot"]["task_id"], pending["id"])

    def test_idempotency_same_key_is_per_account_and_freezes_old_route(self):
        self.settings.compute_platform_user_ids.append(self.stranger)
        other_data = self.dataset(self.other)
        key = {"Idempotency-Key": str(uuid4())}
        body = {"dataset_id": self.dataset_id}
        original = self.checked(self.owner.post(API + "/tasks", json=body, headers=key), 202)
        second = self.checked(self.other.post(API + "/tasks", json={"dataset_id": other_data}, headers=key), 202)
        self.assertNotEqual(original["id"], second["id"])
        self.settings.default_model_revision = "f" * 40
        replay = self.checked(self.owner.post(API + "/tasks", json=body, headers=key), 200)
        self.assertEqual(replay["model_revision"], DEFAULT_MODEL_REVISION)
        self.checked(self.owner.post(API + "/tasks", json={**body, "compute_target": {
            "kind": "personal", "node_id": str(uuid4())}}, headers=key), 409)
        self.settings.compute_enabled = False
        replay = self.checked(self.owner.post(API + "/tasks", json=body, headers=key), 200)
        self.assertEqual(replay["id"], original["id"])


class MigrationTests(unittest.TestCase):
    def test_upgrade_existing_compute_database_for_admin_invites(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(_env_file=None, auth_enabled=True, compute_enabled=True,
                data_dir=root / "data", log_dir=root / "logs")
            credentials = {"username": "existing-user", "password": "local-fixture-migration-password"}
            with TestClient(create_app(settings)) as client:
                user = client.post(API + "/auth/register", json=credentials).json()
            engine = create_database_engine(settings.resolved_database_url)
            self.addCleanup(engine.dispose)
            with engine.begin() as connection:
                connection.exec_driver_sql("DROP TABLE compute_platform_access")
                connection.exec_driver_sql("DROP TABLE compute_admin_invites")
            self.assertEqual(migrate_compute(engine, settings.data_dir)["state"], "ready")
            completed = subprocess.run(
                [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts/migrate_compute.py"),
                 "--apply", "--services-stopped"],
                env={**os.environ, "DATA_DIR": str(settings.data_dir), "LOG_DIR": str(settings.log_dir),
                     "DATABASE_URL": settings.resolved_database_url},
                capture_output=True, text=True, check=True,
            )
            result = json.loads(completed.stdout)
            self.assertEqual(result["state"], "applied")
            self.assertEqual(migrate_compute(engine, settings.data_dir)["state"], "current")
            backup = create_database_engine(f"sqlite:///{result['backup']}")
            self.addCleanup(backup.dispose)
            self.assertEqual(migrate_compute(backup, settings.data_dir)["state"], "ready")
            with TestClient(create_app(settings)) as client:
                response = client.post(API + "/auth/login", json=credentials)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["id"], user["id"])

    def test_upgrade_with_an_existing_registered_admin_preserves_its_account(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(_env_file=None, auth_enabled=True, compute_enabled=True,
                data_dir=root / "data", log_dir=root / "logs",
                compute_admin_invite=SecretStr("d" * 32 + ":012345"))
            credentials = {"username": "invited-admin", "password": "fixture-migration-password"}
            with TestClient(create_app(settings)) as client:
                self.assertEqual(client.post(API + "/auth/register",
                    json={**credentials, "admin_code": "012345"}).status_code, 201)
            engine = create_database_engine(settings.resolved_database_url)
            self.addCleanup(engine.dispose)
            with engine.begin() as connection:
                connection.exec_driver_sql("DROP TABLE compute_platform_access")
            self.assertEqual(migrate_compute(engine, settings.data_dir)["state"], "ready")
            result = migrate_compute(engine, settings.data_dir, apply=True, services_stopped=True)
            self.assertTrue(Path(result["backup"]).is_file())
            self.assertEqual(migrate_compute(engine, settings.data_dir)["state"], "current")
            with TestClient(create_app(settings)) as client:
                self.assertEqual(client.post(API + "/auth/login", json=credentials).status_code, 200)
                self.assertTrue(client.get(API + "/compute/nodes").json()["admin"])

    def test_old_database_backup_and_explicit_migration_keep_original_task(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = Settings(_env_file=None, auth_enabled=True, data_dir=root / "data", log_dir=root / "logs")
            publisher = Publisher()
            credentials = {"username": "migration-user", "password": "local-fixture-migration-password"}
            headers = {"Idempotency-Key": str(uuid4())}
            with TestClient(create_app(settings, task_publisher=publisher)) as client:
                self.assertEqual(client.post(API + "/auth/register", json=credentials).status_code, 201)
                self.assertEqual(client.post(API + "/auth/login", json=credentials).status_code, 200)
                dataset = client.post(API + "/datasets", files={"file": ("data.jsonl", DATA)}).json()
                body = {"dataset_id": dataset["id"]}
                task = client.post(API + "/tasks", json=body, headers=headers).json()
            engine = create_database_engine(settings.resolved_database_url)
            try:
                self.assertEqual(migrate_compute(engine, settings.data_dir)["state"], "ready")
                with self.assertRaises(ValueError):
                    migrate_compute(engine, settings.data_dir, apply=True)
                result = migrate_compute(engine, settings.data_dir, apply=True, services_stopped=True)
                self.assertEqual(result["state"], "applied")
                self.assertEqual(migrate_compute(engine, settings.data_dir)["state"], "current")
                backup = create_database_engine(f"sqlite:///{result['backup']}")
                try:
                    self.assertEqual(migrate_compute(backup, settings.data_dir)["state"], "ready")
                    with backup.connect() as connection:
                        self.assertEqual(connection.exec_driver_sql("SELECT id FROM training_tasks").scalar_one(), task["id"])
                finally:
                    backup.dispose()
            finally:
                engine.dispose()
            settings.compute_enabled = True
            with TestClient(create_app(settings, task_publisher=publisher)) as client:
                client.post(API + "/auth/login", json=credentials)
                replay = client.post(API + "/tasks", json=body, headers=headers)
                self.assertEqual(replay.status_code, 200)
                self.assertEqual(replay.json(), task)
                self.assertEqual(publisher.calls, 1)
