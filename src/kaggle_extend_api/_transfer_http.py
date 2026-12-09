"""Streaming HTTP primitives shared by the MCP host and the Kaggle kernel.

This module is also executed standalone in the remote kernel.
"""

import hashlib
import os
import stat
import tempfile
import time
from pathlib import Path

import requests

_CHUNK_SIZE = 1024 * 1024


class TransferFailure(Exception):
    """A transfer error safe to report without disclosing request URLs."""


def upload(url, source, timeout):
    digest = hashlib.sha256()
    with Path(source).open("rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise TransferFailure("Upload source must be a regular file")
        for chunk in iter(lambda: stream.read(_CHUNK_SIZE), b""):
            digest.update(chunk)
        stream.seek(0)
        with requests.put(
            url, data=stream if info.st_size else b"", headers={"Content-Length": str(info.st_size)},
            stream=True, timeout=(10, timeout), allow_redirects=False,
        ) as response:
            if response.status_code not in (200, 201, 204):
                raise TransferFailure(f"Upload failed (HTTP {response.status_code})")
    return {"bytes": info.st_size, "sha256": digest.hexdigest()}


def download(url, destination, timeout, expected=None):
    destination = Path(destination)
    temporary = None
    size = 0
    digest = hashlib.sha256()
    deadline = time.monotonic() + timeout
    try:
        with requests.get(
            url, headers={"Accept-Encoding": "identity"},
            stream=True, timeout=(10, min(timeout, 60)), allow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise TransferFailure(f"Download failed (HTTP {response.status_code})")
            destination.parent.mkdir(parents=True, exist_ok=True)
            expected_size = expected["bytes"] if expected is not None else None
            declared = response.headers.get("Content-Length")
            if declared is not None and response.headers.get("Content-Encoding", "identity") == "identity":
                declared = int(declared)
                if expected_size is not None and declared != expected_size:
                    raise TransferFailure("Download size differs from the source")
                expected_size = declared
            with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".kaggle-transfer-",
                                             delete=False) as stream:
                temporary = Path(stream.name)
                for chunk in response.iter_content(_CHUNK_SIZE):
                    size += len(chunk)
                    if time.monotonic() > deadline:
                        raise TransferFailure("Download exceeded its deadline")
                    if expected_size is not None and size > expected_size:
                        raise TransferFailure("Download exceeded its expected size")
                    stream.write(chunk)
                    digest.update(chunk)
        result = {"bytes": size, "sha256": digest.hexdigest()}
        if (expected_size is not None and size != expected_size) or (expected is not None and result != expected):
            raise TransferFailure("Download size or SHA-256 differs from the source")
        os.replace(temporary, destination)
        return result
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
