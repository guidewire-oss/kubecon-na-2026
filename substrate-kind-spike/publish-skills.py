#!/usr/bin/env python3
"""Push kagent skill folders to the kind cluster's local registry.

A skill is a folder with a SKILL.md (front matter `name` and `description`) and any
scripts or reference files beside it. Each folder becomes a one-layer OCI image with
SKILL.md at the root, built here without docker. Timestamps and owners are fixed, so
the same folder always gives the same digest.

    ./publish-skills.py <skill folder> [<skill folder> ...]
    ./publish-skills.py path/to/skills/*/

Prints, for each skill, the reference to pin and then the `skills:` block for a kagent
Agent (spec.template.inline.skills). The nodes pull localhost:5001 through the mirror
that create-kind-cluster1.12.sh sets up.

Env: MODULE_REGISTRY_HOST_PORT (5001), SKILL_REPOSITORY_PREFIX (skills).
Standard library only. Not tested from the dev container (no kind cluster there).
"""

import gzip
import hashlib
import io
import json
import os
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

PORT = os.environ.get("MODULE_REGISTRY_HOST_PORT", "5001")
PREFIX = os.environ.get("SKILL_REPOSITORY_PREFIX", "skills")
REGISTRY = f"http://localhost:{PORT}"
LAYER_TYPE = "application/vnd.oci.image.layer.v1.tar+gzip"
CONFIG_TYPE = "application/vnd.oci.image.config.v1+json"
MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def layer_tar(folder: Path) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            info = tarfile.TarInfo(path.relative_to(folder).as_posix())
            data = path.read_bytes()
            info.size = len(data)
            info.mode = 0o755 if path.stat().st_mode & 0o100 else 0o644
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def build(folder: Path) -> tuple[bytes, bytes, bytes]:
    raw = layer_tar(folder)
    layer = gzip.compress(raw, mtime=0)
    config = json.dumps(
        {"architecture": "amd64", "os": "linux", "config": {}, "rootfs": {"type": "layers", "diff_ids": [sha256(raw)]}},
        sort_keys=True,
    ).encode()
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": MANIFEST_TYPE,
            "config": {"mediaType": CONFIG_TYPE, "digest": sha256(config), "size": len(config)},
            "layers": [{"mediaType": LAYER_TYPE, "digest": sha256(layer), "size": len(layer)}],
        },
        sort_keys=True,
    ).encode()
    return layer, config, manifest


def call(method: str, url: str, data: bytes | None = None, content_type: str | None = None):
    request = urllib.request.Request(url, data=data, method=method)
    if content_type:
        request.add_header("Content-Type", content_type)
    return urllib.request.urlopen(request, timeout=60)


def push_blob(repository: str, blob: bytes) -> None:
    digest = sha256(blob)
    try:
        call("HEAD", f"{REGISTRY}/v2/{repository}/blobs/{digest}")
        return
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
    location = call("POST", f"{REGISTRY}/v2/{repository}/blobs/uploads/").headers["Location"]
    if location.startswith("/"):
        location = REGISTRY + location
    separator = "&" if "?" in location else "?"
    call("PUT", f"{location}{separator}digest={digest}", blob, "application/octet-stream")


def push(folder: Path) -> tuple[str, str]:
    name = folder.name
    repository = f"{PREFIX}/{name}"
    layer, config, manifest = build(folder)
    digest = sha256(manifest)
    push_blob(repository, layer)
    push_blob(repository, config)
    call("PUT", f"{REGISTRY}/v2/{repository}/manifests/{digest}", manifest, MANIFEST_TYPE)
    return name, f"localhost:{PORT}/{repository}@{digest}"


def main() -> None:
    folders = [Path(arg).resolve() for arg in sys.argv[1:]]
    if not folders:
        sys.exit(__doc__)
    for folder in folders:
        if not (folder / "SKILL.md").is_file():
            sys.exit(f"{folder} has no SKILL.md")
    try:
        pushed = [push(folder) for folder in folders]
    except urllib.error.URLError as error:
        sys.exit(f"cannot reach the registry at {REGISTRY}: {error}. Run ./create-kind-cluster1.12.sh first.")
    for name, ref in pushed:
        print(f"{name}  {ref}")
    print("\nskills:")
    for name, ref in pushed:
        print(f"  - name: {name}\n    source:\n      oci: {ref}")


if __name__ == "__main__":
    main()
