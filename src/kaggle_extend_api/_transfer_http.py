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


class DownloadHTTPError(TransferFailure):
    def __init__(self, status):
        super().__init__(f"Download failed (HTTP {status})")
        self.status = status


class _UploadBody:
    def __init__(self, stream, size):
        self.stream = stream
        self.size = size
        self.sent = 0
        self.digest = hashlib.sha256()

    def __len__(self):
        return self.size

    def __iter__(self):
        while self.sent < self.size:
            chunk = self.stream.read(min(_CHUNK_SIZE, self.size - self.sent))
            if not chunk:
                raise TransferFailure("Source file changed during upload")
            self.digest.update(chunk)
            self.sent += len(chunk)
            yield chunk


def upload(url, source, timeout):
    with Path(source).open("rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise TransferFailure("Upload source must be a regular file")
        body = _UploadBody(stream, before.st_size)
        with requests.put(
            url, data=body if before.st_size else b"", headers={"Content-Length": str(before.st_size)},
            stream=True, timeout=(10, timeout), allow_redirects=False,
        ) as response:
            if response.status_code not in (200, 201, 204):
                raise TransferFailure(f"Upload failed (HTTP {response.status_code})")
        after = os.fstat(stream.fileno())
        if body.sent != before.st_size or (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise TransferFailure("Source file changed during upload")
    return {"bytes": body.sent, "sha256": body.digest.hexdigest()}


def download(url, destination, timeout, expected=None, *, get=requests.get):
    destination = Path(destination)
    temporary = None
    size = 0
    digest = hashlib.sha256()
    deadline = time.monotonic() + timeout
    try:
        with get(
            url, headers={"Accept-Encoding": "identity"},
            stream=True, timeout=(10, min(timeout, 60)), allow_redirects=False,
        ) as response:
            if response.status_code != 200:
                raise DownloadHTTPError(response.status_code)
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
