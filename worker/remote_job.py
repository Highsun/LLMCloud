"""Single GPU subprocess. Only the parent Agent transfers bytes over HTTPS."""

import argparse
import os
from pathlib import Path
from threading import Event, Thread
from time import monotonic, time

from backend.app.core.worker_lock import WorkerInstanceLock
from trainer.artifacts import verify_training_artifacts
from trainer.contracts import TrainRequest, TrainingError
from trainer.dataset import scan_dataset
from trainer.train import train
from worker.remote_agent import read_json, save_json


def training_request(directory, assignment, cache):
    spec = assignment["snapshot"]
    dataset = directory / "dataset.jsonl"
    stats = scan_dataset(dataset)
    if (stats.sha256, stats.size_bytes, stats.row_count) != (
            spec["dataset_sha256"], spec["dataset_size_bytes"], spec["dataset_row_count"]):
        raise ValueError("Dataset snapshot differs")
    return TrainRequest(task_id=spec["task_id"], base_model=spec["base_model"],
        model_revision=spec["model_revision"], dataset_path=dataset,
        output_dir=directory / "outputs" / spec["task_id"], log_path=directory / f"{spec['task_id']}.log",
        cache_dir=cache, config=spec["config"], runtime=spec["runtime"])


def recovered_outcome(directory, assignment, cache):
    if assignment["kind"] == "training":
        spec = assignment["snapshot"]
        try:
            verify_training_artifacts(directory / "outputs" / spec["task_id"],
                expected_task_id=spec["task_id"], expected_revision=spec["model_revision"])
            return {"kind": "training"}
        except TrainingError:
            pass
    expired = time() >= read_json(directory / "assignment.json")["local_deadline"]
    return {"kind": "failure", "code": "REMOTE_TIMEOUT" if expired else "WORKER_INTERRUPTED"}


def watchdog(stop, directory, deadline):
    while not stop.wait(0.2):
        if monotonic() >= deadline or (directory / "cancel").exists():
            # Force process exit even if a CUDA operation is stuck in native code.
            os._exit(124)


def run(directory, cache, gpu_lock_dir):
    with WorkerInstanceLock(directory / "child"), WorkerInstanceLock(gpu_lock_dir):
        started = directory / "started.json"
        if started.exists():
            return
        assignment = read_json(directory / "assignment.json")
        save_json(started, {"started_at": time()})
        stop = Event()
        deadline = monotonic() + max(0, assignment["local_deadline"] - time())
        Thread(target=watchdog, args=(stop, directory, deadline), daemon=True).start()
        try:
            if assignment["kind"] == "training":
                try:
                    request = training_request(directory, assignment, cache)
                except (ValueError, OSError):
                    outcome = {"kind": "failure", "code": "INVALID_DATASET"}
                else:
                    train(request)
                    outcome = {"kind": "training"}
            else:
                from worker.remote_inference import run_inference
                outcome = run_inference(directory, assignment, cache)
        except TrainingError as error:
            code = error.failure.code
            if code == "INVALID_REQUEST":
                code = "VALIDATION_ERROR" if assignment["kind"] == "inference" else "TRAINING_FAILED"
            if code == "PROGRESS_CALLBACK_FAILED":
                code = "TRAINING_FAILED"
            outcome = {"kind": "failure", "code": code}
        except Exception:
            outcome = {"kind": "failure", "code": "INFERENCE_FAILED" if assignment["kind"] == "inference" else "TRAINING_FAILED"}
        save_json(directory / "result.json", outcome)
        stop.set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("gpu_lock_dir", type=Path)
    args = parser.parse_args()
    run(args.directory, args.cache, args.gpu_lock_dir)


if __name__ == "__main__":
    main()
