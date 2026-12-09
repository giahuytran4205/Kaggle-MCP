"""Inspect the hardware and input mounts visible to an interactive notebook."""

import json

_PROBE = """
import json
import os
from pathlib import Path
import shutil
import subprocess

gpus = []
gpu_probe = False
try:
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        result = subprocess.run(
            [nvidia_smi, "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=8,
        )
        gpu_probe = result.returncode == 0
        if gpu_probe:
            gpus = result.stdout.splitlines()
    if not Path("/dev/nvidia0").exists() and not Path("/dev/nvidiactl").exists():
        gpu_probe = True
except (OSError, subprocess.TimeoutExpired):
    pass

root = Path("/kaggle/input")
tpu_devices = bool(list(Path("/dev").glob("accel*")) or Path("/dev/vfio/vfio").exists())
tpu_type = os.environ.get("TPU_ACCELERATOR_TYPE") or os.environ.get("ACCELERATOR_TYPE")
print(json.dumps({
    "gpus": gpus,
    "gpu_probe": gpu_probe,
    "tpu_devices": tpu_devices,
    "tpu_type": tpu_type,
    "missing_competitions": [
        slug for slug in competitions
        if not any((parent / slug).is_dir() for parent in (root, root / "competitions"))
    ],
}))
"""

_GPU_MATCHES = {
    "NvidiaTeslaT4": ("t4", 2),
    "NvidiaTeslaT4Highmem": ("t4", 2),
    "NvidiaTeslaP100": ("p100", 1),
    "NvidiaL4": ("l4", 4),
    "NvidiaL4X1": ("l4", 1),
    "NvidiaTeslaA100": ("a100", 1),
    "NvidiaH100": ("h100", 1),
    "NvidiaRtxPro6000": ("rtx pro 6000", 1),
}
_TPU_MATCHES = {"Tpu1VmV38": "v3-8", "TpuV5E8": "v5e-8", "TpuV6E8": "v6e-8"}


def _matches(shape, report):
    if shape in _TPU_MATCHES:
        if not report["tpu_devices"]:
            return False
        if not report["tpu_type"]:
            return None
        return report["tpu_type"].lower() == _TPU_MATCHES[shape]
    if not report["gpu_probe"]:
        return None
    if shape is None:
        return not report["gpus"] and not report["tpu_devices"]
    name, count = _GPU_MATCHES[shape]
    return len(report["gpus"]) == count and all(name in gpu.lower() for gpu in report["gpus"])


def inspect_runtime(tools, shape, competitions):
    """Return None for an unverified accelerator, False for a detected mismatch."""
    code = f"exec({_PROBE!r}, {{'competitions': {competitions!r}}})"
    reply = tools.execute(code, timeout=30, store_history=False)
    if reply["status"] != "ok":
        return {"accelerator_matches": None, "missing_competitions": None}
    report = json.loads(reply["stdout"].splitlines()[-1])
    return {
        "accelerator_matches": _matches(shape, report),
        "gpus": report["gpus"],
        "tpu_type": report["tpu_type"],
        "missing_competitions": report["missing_competitions"],
    }
