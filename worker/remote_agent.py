"""Outbound-only GPU agent. Credentials and execution journals live outside the image."""

import argparse
from contextlib import contextmanager
from getpass import getpass
from hashlib import sha256
from http.client import HTTPException
import json
import logging
import os
from pathlib import Path
import shutil
import stat
from subprocess import DEVNULL, Popen
import sys
from threading import Event, Thread
from time import monotonic, sleep, time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID, uuid4

from backend.app.core.worker_lock import WorkerInstanceLock, WorkerLockBusy
from backend.app.models.compute_schemas import (
    AgentAssignment, AgentCredential, BUNDLE_BYTES, CHUNK_BYTES, PROTOCOL_VERSION, STREAM_BYTES,
)
from trainer.artifacts import sha256 as file_hash
from trainer.contracts import TrainingError
from trainer.model_cache import resolve_model_paths, verify_model_cache
from trainer.remote_files import ARTIFACT_FILES, BUFFER, fsync_dir

logger = logging.getLogger("llmcloud.agent")
NETWORK_ERRORS = (OSError, HTTPException, URLError)


class ServerError(Exception):
    def __init__(self, status, code):
        super().__init__(status, code)
        self.status, self.code = status, code


class RedirectsDisabled(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class Transport:
    def __init__(self, server, credential=None, *, allow_local_http=False):
        url = urlsplit(server)
        local = allow_local_http and url.scheme == "http" and url.hostname in {"127.0.0.1", "::1", "localhost"}
        if ((url.scheme != "https" and not local) or not url.hostname or url.username or url.password
                or url.query or url.fragment or url.path not in ("", "/")):
            raise ValueError("Provide the HTTPS site origin")
        self.base = server.rstrip("/") + "/api/v1/agents"
        self.credential = credential
        self.opener = build_opener(ProxyHandler({}), RedirectsDisabled())

    @contextmanager
    def open(self, path, *, method="POST", body=None, headers=None, timeout=25):
        request = Request(self.base + path, method=method, data=body, headers=headers or {})
        if self.credential:
            request.add_header("Authorization", f"Bearer {self.credential.token}")
        try:
            with self.opener.open(request, timeout=timeout) as response:
                yield response
        except HTTPError as error:
            with error:
                try:
                    code = json.loads(error.read(8192))["error"]["code"]
                except (ValueError, KeyError, TypeError):
                    code = "HTTP_ERROR"
            raise ServerError(error.code, code) from None

    def json(self, path, body=None, *, method="POST"):
        raw = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        with self.open(path, method=method, body=raw, headers={"Content-Type": "application/json"}) as response:
            if response.status == 204:
                return None
            return json.loads(response.read(1024 * 1024))

    def download(self, path, destination, maximum, *, expected=None):
        if expected and destination.is_file() and destination.stat().st_size == expected[0] and file_hash(destination) == expected[1]:
            return
        temporary = destination.with_suffix(".partial")
        digest = sha256()
        count = 0
        with self.open(path, method="GET", timeout=60) as source, temporary.open("wb") as output:
            size = int(source.headers["Content-Length"])
            checksum = source.headers["X-Content-SHA256"]
            if not 0 < size <= maximum or (expected and (size, checksum) != expected):
                raise ValueError("Input snapshot mismatch")
            while chunk := source.read(BUFFER):
                count += len(chunk)
                if count > size:
                    raise ValueError("Input size mismatch")
                digest.update(chunk)
                output.write(chunk)
            if count != size or digest.hexdigest() != checksum:
                raise ValueError("Input digest mismatch")
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(destination)
        fsync_dir(destination.parent)

    def file(self, path, source):
        checksum = file_hash(source)
        size = source.stat().st_size
        headers = {"Content-Length": str(size), "X-Content-SHA256": checksum,
                   "Content-Type": "application/octet-stream"}
        with source.open("rb") as stream, self.open(path, method="PUT", body=stream, headers=headers, timeout=180) as response:
            returned = json.loads(response.read(8192))
        if returned["sha256"] != checksum or returned["size_bytes"] != size:
            raise ValueError("File receipt mismatch")

    def stream(self, path, source, offset):
        if not source.is_file():
            return offset
        size = source.stat().st_size
        if offset > size or size > STREAM_BYTES:
            raise ValueError("Local stream differs from confirmed bytes or exceeds cap")
        with source.open("rb") as stream:
            stream.seek(offset)
            while offset < size:
                chunk = stream.read(min(size - offset, CHUNK_BYTES))
                if not chunk:
                    raise ValueError("Local stream shortened")
                headers = {"X-Start-Offset": str(offset), "X-Content-SHA256": sha256(chunk).hexdigest(),
                           "Content-Type": "application/octet-stream"}
                with self.open(path, method="PUT", body=chunk, headers=headers) as response:
                    confirmed = json.loads(response.read(8192))["next_offset"]
                if not offset + len(chunk) <= confirmed <= size:
                    raise ValueError("Stream receipt mismatch")
                offset = confirmed
                stream.seek(offset)
        return offset


def save_json(path, payload):
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    fsync_dir(path.parent)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def private_credential(path):
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise ValueError("Credential file must belong to the Agent with permission 0600")
    return AgentCredential.model_validate(read_json(path))


def job_path(root, execution_id):
    canonical = UUID(execution_id)
    if canonical.version != 4 or str(canonical) != execution_id:
        raise ValueError("Invalid execution identifier")
    return root / "jobs" / execution_id


def inventory(cache_dir):
    import torch
    result = dict(protocol=PROTOCOL_VERSION, agent_version="0.1.0", memory_mib=0, gpu=None,
                  precisions=[], models=[])
    if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
        return result
    gpu = torch.cuda.get_device_properties(0)
    result.update(gpu=gpu.name[:80], memory_mib=gpu.total_memory // (1024**2),
                  precisions=["fp32"] + (["bf16"] if torch.cuda.is_bf16_supported() else []))
    for manifest in sorted((cache_dir / ".llmcloud").glob("models--Qwen--Qwen2.5-*-Instruct/*.json")):
        from trainer.model_cache import ModelCacheManifest
        try:
            if manifest.is_symlink() or manifest.stat().st_size > 128 * 1024:
                continue
            candidate = ModelCacheManifest.model_validate_json(manifest.read_bytes())
            cached = verify_model_cache(cache_dir, candidate.model_revision, model_id=candidate.base_model)
            result["models"].append(dict(model_id=cached.manifest.base_model, revision=cached.manifest.model_revision,
                                         template_sha256=cached.manifest.chat_template_sha256))
        except (TrainingError, ValueError, OSError):
            logger.warning("cache_inventory_check_failed")
    result["models"] = result["models"][:32]
    return result


class Agent:
    def __init__(self, transport, root, cache_dir, gpu_lock_dir, retention):
        self.transport, self.root, self.cache = transport, root, cache_dir
        self.gpu_lock_dir, self.retention = gpu_lock_dir, retention
        self.stop = Event()
        self.cancel = Event()
        self.state = (None, None)
        self.process = None
        self.inventory = {}

    def heartbeats(self):
        last = 0.0
        while not self.stop.is_set():
            try:
                if monotonic() - last >= 60:
                    self.inventory = inventory(self.cache)
                    last = monotonic()
                execution_id, phase = self.state
                response = self.transport.json("/heartbeat", {
                    **self.inventory, "execution_id": execution_id, "phase": phase})
                if execution_id is not None and response.get("execution_id") == execution_id and response.get("cancel"):
                    self.cancel.set()
            except (*NETWORK_ERRORS, ServerError, ValueError, RuntimeError) as error:
                logger.warning("heartbeat_unconfirmed reason=%s", type(error).__name__)
            self.stop.wait(8)

    def launch(self, current, directory):
        local_deadline = time() + current["remaining_seconds"]
        spec = current["snapshot"]
        route = f"/executions/{current['id']}/inputs"
        if current["kind"] == "training":
            self.transport.download(f"{route}/dataset", directory / "dataset.jsonl",
                50 * 1024 * 1024, expected=(spec["dataset_size_bytes"], spec["dataset_sha256"]))
        else:
            self.transport.download(f"{route}/adapter", directory / "adapter.zip", BUNDLE_BYTES + 1024**2)
        launch = dict(current, local_deadline=local_deadline)
        save_json(directory / "assignment.json", launch)
        self.process = Popen([sys.executable, "-m", "worker.remote_job", str(directory), str(self.cache),
                              str(self.gpu_lock_dir)], stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)

    def child_active(self, directory):
        if self.process is not None and self.process.poll() is None:
            return True
        lock = WorkerInstanceLock(directory / "child")
        try:
            with lock:
                return False
        except WorkerLockBusy:
            return True

    def upload_streams(self, directory, spec, route, offsets):
        output = directory / "outputs" / spec["task_id"]
        paths = {"metrics": output / "metrics.jsonl", "log": directory / f"{spec['task_id']}.log"}
        for kind, path in paths.items():
            offsets[kind] = self.transport.stream(f"{route}/streams/{kind}", path, offsets[kind])
        return paths

    def complete(self, current, directory, route, outcome):
        spec = current["snapshot"]
        if current["kind"] == "training":
            paths = self.upload_streams(directory, spec, route, current["offsets"])
            if outcome["kind"] == "training":
                sent_path = directory / "confirmed-files.json"
                sent = read_json(sent_path) if sent_path.is_file() else []
                output = directory / "outputs" / spec["task_id"]
                for name, member in ARTIFACT_FILES.items():
                    path = output / member
                    if path.is_file() and name not in sent:
                        self.transport.file(f"{route}/files/{name}", path)
                        sent.append(name)
                        save_json(sent_path, sent)
                outcome = {"kind": "training", "manifest_sha256": file_hash(output / "manifest.json"),
                           **{kind: {"size_bytes": path.stat().st_size, "sha256": file_hash(path)}
                              for kind, path in paths.items()}}
        # The replay journal exists before the first finish call.
        save_json(directory / "receipt-request.json", outcome)
        self.post_receipt(directory, route, outcome)

    def post_receipt(self, directory, route, outcome):
        try:
            self.transport.json(f"{route}/finish", {"outcome": outcome})
        except ServerError as error:
            if error.status != 409:
                raise
            state = self.transport.json(route, method="GET")["state"]
            if state == "running" and outcome["kind"] == "training":
                (directory / "confirmed-files.json").unlink(missing_ok=True)
                (directory / "receipt-request.json").unlink(missing_ok=True)
            elif state == "failed":
                (self.root / "current.json").unlink(missing_ok=True)
            raise
        save_json(directory / "ack.json", {"confirmed_at": time()})
        logger.info("execution_confirmed execution_id=%s kind=%s", directory.name, outcome["kind"])
        (self.root / "current.json").unlink(missing_ok=True)
        fsync_dir(self.root)

    def tick(self):
        journal = self.root / "current.json"
        if journal.is_file():
            previous_id = read_json(journal)["id"]
            previous = job_path(self.root, previous_id)
            route = f"/executions/{previous_id}"
            receipt_path = previous / "receipt-request.json"
            if receipt_path.is_file():
                self.post_receipt(previous, route, read_json(receipt_path))
                return
        current = self.transport.json("/claim")
        if current is None:
            self.state = (None, None)
            return
        current = AgentAssignment.model_validate(current).model_dump(mode="json")
        identifier = current["id"]
        directory = job_path(self.root, identifier)
        route = f"/executions/{identifier}"
        directory.mkdir(mode=0o700, exist_ok=True, parents=True)
        if self.state[0] != identifier:
            self.cancel.clear()
        self.state = (identifier, "assigned")
        save_json(journal, {"id": identifier})
        started = directory / "started.json"
        result = directory / "result.json"
        if current["cancelled"] or self.cancel.is_set():
            (directory / "cancel").touch()
            if not self.child_active(directory):
                self.complete(current, directory, route, {"kind": "failure", "code": "REMOTE_TIMEOUT"})
            return
        if self.child_active(directory):
            self.state = (identifier, "training")
            if current["kind"] == "training":
                self.upload_streams(directory, current["snapshot"], route, current["offsets"])
            return
        if not started.exists() and not result.exists():
            if current["remaining_seconds"] <= 0:
                self.complete(current, directory, route, {"kind": "failure", "code": "REMOTE_TIMEOUT"})
            else:
                try:
                    self.launch(current, directory)
                except ValueError:
                    code = "INVALID_DATASET" if current["kind"] == "training" else "INVALID_ARTIFACT"
                    self.complete(current, directory, route, {"kind": "failure", "code": code})
            return
        self.state = (identifier, "uploading")
        if result.is_file():
            outcome = read_json(result)
        else:
            from worker.remote_job import recovered_outcome
            outcome = recovered_outcome(directory, current, self.cache)
        self.complete(current, directory, route, outcome)

    def run(self):
        thread = Thread(target=self.heartbeats, daemon=True)
        thread.start()
        last_prune = 0.0
        try:
            while True:
                try:
                    if monotonic() - last_prune >= 300:
                        self.prune()
                        last_prune = monotonic()
                    self.tick()
                except ServerError as error:
                    logger.warning("agent_request_unconfirmed status=%s code=%s", error.status, error.code)
                    if error.status == 401:
                        return 2
                except (*NETWORK_ERRORS, ValueError, KeyError) as error:
                    logger.warning("agent_request_unconfirmed reason=%s", type(error).__name__)
                sleep(1)
        finally:
            self.stop.set()
            thread.join(timeout=2)

    def prune(self):
        for ack in (self.root / "jobs").glob("*/ack.json"):
            if ack.stat().st_mtime < time() - self.retention:
                shutil.rmtree(ack.parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--gpu-lock-dir", type=Path, required=True, help="Use the same directory as any local GPU worker")
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--retention-hours", type=int, default=24)
    parser.add_argument("--allow-local-http", action="store_true", help="Allow isolated loopback HTTP for local tests")
    parser.add_argument("command", choices=("enroll", "run"))
    args = parser.parse_args()
    if args.retention_hours < 1:
        parser.error("retention must be at least one hour")
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    root = args.state_dir.resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid():
        parser.error("Agent state directory must be owned by the Agent with permission 0700")
    credential = root / "credentials.json"
    try:
        with WorkerInstanceLock(root):
            transport = Transport(args.server, allow_local_http=args.allow_local_http)
            if args.command == "enroll":
                if credential.exists():
                    parser.error("Existing credentials require a new state directory or deliberate replacement")
                result = AgentCredential.model_validate(transport.json("/enroll", {"code": getpass("Binding code: ")}))
                save_json(credential, result.model_dump(mode="json"))
                print(f"Node {result.node_id} is bound")
                return 0
            transport.credential = private_credential(credential)
            cache = resolve_model_paths(cache_dir=args.cache_dir).cache_dir
            return Agent(transport, root, cache, args.gpu_lock_dir.resolve(), args.retention_hours * 3600).run()
    except KeyboardInterrupt:
        return 0
    except (OSError, ServerError, ValueError, WorkerLockBusy) as error:
        logger.error("agent_start_failed reason=%s", type(error).__name__)
        return 2


if __name__ == "__main__":
    sys.exit(main())
