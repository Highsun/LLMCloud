"""Verify a downloaded central Adapter and generate on the fixed offline model."""

from pathlib import PurePosixPath
import shutil
from zipfile import ZipFile

from backend.app.models.compute_schemas import BUNDLE_BYTES
from backend.app.models.inference_schemas import InferenceRequest, InferenceResponse
from trainer.artifacts import sha256, verify_training_artifacts
from trainer.model_cache import verify_model_cache
from trainer.reload import generate_verified_adapter
from trainer.remote_files import ARTIFACT_FILES

ALLOWED = frozenset(ARTIFACT_FILES.values())


def extract_adapter(archive, task_id, root):
    seen = set()
    with ZipFile(archive) as bundle:
        members = bundle.infolist()
        if not members or len(members) > len(ALLOWED) or sum(item.file_size for item in members) > BUNDLE_BYTES:
            raise ValueError("Adapter ZIP exceeds the verified bundle limits")
        for item in members:
            path = PurePosixPath(item.filename)
            relative = "/".join(path.parts[1:])
            if (not path.parts or path.parts[0] != task_id or relative not in ALLOWED
                    or relative in seen or item.is_dir() or item.file_size <= 0):
                raise ValueError("Unexpected Adapter ZIP entry")
            seen.add(relative)
            destination = root / relative
            destination.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
            with bundle.open(item) as source, destination.open("xb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)


def run_inference(directory, assignment, cache):
    spec = assignment["snapshot"]
    task_id = spec["task_id"]
    root = directory / "inputs" / task_id
    try:
        extract_adapter(directory / "adapter.zip", task_id, root)
        if sha256(root / "manifest.json") != assignment["manifest_sha256"]:
            raise ValueError("Manifest differs from central archive")
    except (OSError, ValueError):
        return {"kind": "failure", "code": "INVALID_ARTIFACT"}
    verified = verify_training_artifacts(root, expected_task_id=task_id, expected_revision=spec["model_revision"])
    manifest = verified.manifest
    if manifest.base_model != spec["base_model"]:
        return {"kind": "failure", "code": "INVALID_ARTIFACT"}
    body = InferenceRequest.model_validate(assignment["request"])
    cached = verify_model_cache(cache, manifest.model_revision, model_id=manifest.base_model)
    result = generate_verified_adapter(verified, cached, prompt=body.prompt, max_new_tokens=body.max_new_tokens,
                                       compare=body.mode == "compare", checkpoint=lambda: None)
    return {"kind": "inference", "result": InferenceResponse.model_validate(result).model_dump(mode="json")}
