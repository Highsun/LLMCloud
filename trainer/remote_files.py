"""Fixed remote artifact names and bounded file integrity helpers."""

import os

from trainer.artifacts import ADAPTER_FILES, TOKENIZER_FILES, sha256

ARTIFACT_FILES = {
    "manifest": "manifest.json",
    "training_config": "training_config.json",
    "metrics": "metrics.jsonl",
    "adapter_weights": "adapter/adapter_model.safetensors",
    "adapter_config": "adapter/adapter_config.json",
    "adapter_readme": "adapter/README.md",
    **{f"tokenizer_{name.replace('.', '_')}": f"tokenizer/{name}" for name in sorted(TOKENIZER_FILES)},
}
assert {name for name in ARTIFACT_FILES.values() if name.startswith("adapter/")} == {
    f"adapter/{name}" for name in ADAPTER_FILES
}

BUFFER = 1024 * 1024


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def bytes_match(path, expected, *, prefix=False):
    from hashlib import sha256 as new_hash
    if not path.is_file():
        return False
    size = path.stat().st_size
    if size == expected.size_bytes:
        return sha256(path) == expected.sha256
    if not prefix or size < expected.size_bytes:
        return False
    digest = new_hash()
    with path.open("rb") as stream:
        remaining = expected.size_bytes
        while remaining:
            chunk = stream.read(min(remaining, BUFFER))
            if not chunk:
                return False
            digest.update(chunk)
            remaining -= len(chunk)
    return digest.hexdigest() == expected.sha256


def same_prefix(first, other, length):
    with first.open("rb") as source, other.open("rb") as target:
        while length:
            chunk = source.read(min(length, BUFFER))
            if not chunk or target.read(len(chunk)) != chunk:
                return False
            length -= len(chunk)
    return True
