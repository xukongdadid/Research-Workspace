"""Offline verification of a sealed submission directory."""

import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath

from .task_calendar_service import ValidationError

MAX_ENTRIES = 1000
MAX_METADATA = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 1024 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")


def checksum(path, *, max_bytes):
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while block := stream.read(CHUNK_BYTES):
            size += len(block)
            if size > max_bytes:
                raise ValidationError("Archive size limit exceeded")
            digest.update(block)
    return digest.hexdigest(), size


def archive_item_path(value):
    if not isinstance(value, str) or len(value) > 512 or not value.startswith("files/"):
        raise ValidationError("Invalid archive item path")
    parts = value.split("/")
    for part in parts:
        if (not part or part in {".", ".."} or part != part.strip() or part.endswith(".")
                or PureWindowsPath(part).is_reserved() or re.search(r'[<>:"\\|?*\x00-\x1f\x7f]', part)):
            raise ValidationError("Invalid archive item path")
    return PurePosixPath(*parts)


def _archive_file(root, relative):
    path = root / relative
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValidationError("Invalid archive file")
    return path


def _metadata(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_METADATA + 1)
    if not data or len(data) > MAX_METADATA:
        raise ValidationError("Invalid archive metadata size")
    return data


def verify_standalone(archive_dir):
    """Check the README, manifest and listed files without opening a database."""
    try:
        root = Path(archive_dir).resolve(strict=True)
        if not root.is_dir():
            raise ValidationError("Invalid archive directory")
        metadata = {
            name: _metadata(_archive_file(root, name))
            for name in ("README.md", "manifest.json", "SHA256SUMS.txt")
        }
        manifest = json.loads(metadata["manifest.json"])
        items = manifest.get("items") if isinstance(manifest, dict) else None
        if not isinstance(items, list) or not 0 < len(items) <= MAX_ENTRIES:
            raise ValidationError("Invalid archive manifest")
        expected = {
            name: hashlib.sha256(metadata[name]).hexdigest() for name in ("README.md", "manifest.json")
        }
        paths = {name.casefold() for name in expected}
        total = 0
        for item in items:
            if not isinstance(item, dict):
                raise ValidationError("Invalid archive manifest item")
            relative = archive_item_path(item.get("relative_path"))
            name = relative.as_posix()
            digest, size = item.get("sha256"), item.get("size_bytes")
            if (name.casefold() in paths or not isinstance(digest, str) or not SHA256_PATTERN.fullmatch(digest)
                    or type(size) is not int or not 0 <= size <= MAX_TOTAL_BYTES - total):
                raise ValidationError("Invalid archive manifest item")
            expected[name] = digest
            paths.add(name.casefold())
            total += size
            if checksum(_archive_file(root, relative), max_bytes=size) != (digest, size):
                raise ValidationError("Archive checksum mismatch")
        actual_paths = set()
        count = 0
        for directory, subdirs, filenames in os.walk(root, followlinks=False):
            count += len(subdirs) + len(filenames)
            if count > MAX_ENTRIES * 4 + 3:
                raise ValidationError("Archive entry limit exceeded")
            for child in (*subdirs, *filenames):
                path = Path(directory) / child
                if path.resolve(strict=True) != path:
                    raise ValidationError("Invalid archive entry")
            actual_paths.update((Path(directory) / name).relative_to(root).as_posix() for name in filenames)
        if actual_paths != expected.keys() | {"SHA256SUMS.txt"}:
            raise ValidationError("Archive contains unlisted or missing files")
        sums = [f"{digest}  {name}" for name, digest in expected.items()]
        if sorted(metadata["SHA256SUMS.txt"].decode("utf-8").splitlines()) != sorted(sums):
            raise ValidationError("Archive checksum list mismatch")
        return {"ok": True, "manifest_sha256": expected["manifest.json"]}
    except (OSError, UnicodeError, ValueError, RecursionError) as error:
        if isinstance(error, ValidationError):
            raise
        raise ValidationError("Invalid archive directory or metadata") from None

def main():
    import argparse

    parser = argparse.ArgumentParser(description="Verify a DWS archive offline")
    parser.add_argument("archive_dir", type=Path)
    args = parser.parse_args()
    try:
        result = verify_standalone(args.archive_dir)
    except ValidationError as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
