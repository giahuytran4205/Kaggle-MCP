"""Accelerator alias -> Kaggle machine shape mapping.

Kaggle's CreateKernelSession takes a ``machine_shape`` enum name such as
``NvidiaTeslaT4``. These helpers accept friendly aliases on top of the raw
names.
"""

# Canonical Kaggle machine shapes accepted by CreateKernelSession.
MACHINE_SHAPES = {
    "nvidiateslat4",
    "nvidiateslap100",
    "nvidiateslat4highmem",
    "nvidial4",
    "nvidial4x1",
    "nvidiateslaa100",
    "nvidiah100",
    "nvidiartxpro6000",
    "tpu1vmv38",
    "tpuv5e8",
    "tpuv6e8",
}

ALIASES = {
    None: None,
    "": None,
    "none": None,
    "cpu": None,
    "t4": "NvidiaTeslaT4",
    "p100": "NvidiaTeslaP100",
    "t4-highmem": "NvidiaTeslaT4Highmem",
    "t4highmem": "NvidiaTeslaT4Highmem",
    "l4": "NvidiaL4",
    "l4x1": "NvidiaL4X1",
    "a100": "NvidiaTeslaA100",
    "h100": "NvidiaH100",
    "rtxpro6000": "NvidiaRtxPro6000",
    "rtx-pro-6000": "NvidiaRtxPro6000",
    "tpu": "Tpu1VmV38",
    "tpu1vmv38": "Tpu1VmV38",
    "tpu-v3-8": "Tpu1VmV38",
    "tpu-v5e-8": "TpuV5E8",
    "tpu-v6e-8": "TpuV6E8",
}


def normalize_accelerator(value):
    """Map an alias or raw machine-shape name to the canonical Kaggle name.

    ``None``/""/"none"/"cpu" map to ``None`` (plain CPU session). Raises
    ``ValueError`` for unknown values.
    """
    if value is None:
        return None
    key = str(value).strip().lower()
    if key in ALIASES:
        return ALIASES[key]
    if key in MACHINE_SHAPES:  # already a canonical name (case-insensitive)
        canonical = key[0].upper() + key[1:]
        # Preserve inner capitals of known names, e.g. "tpu1vmv38" -> "Tpu1VmV38".
        for shape in (
            "NvidiaTeslaT4", "NvidiaTeslaP100", "NvidiaTeslaT4Highmem",
            "NvidiaL4", "NvidiaL4X1", "NvidiaTeslaA100", "NvidiaH100",
            "NvidiaRtxPro6000", "Tpu1VmV38", "TpuV5E8", "TpuV6E8",
        ):
            if shape.lower() == key:
                return shape
        return canonical
    valid = ", ".join(sorted({k for k in ALIASES if k and k not in ("none", "cpu")}))
    raise ValueError(f"Unknown accelerator {value!r}. Valid aliases: {valid}")


def canonical_machine_shape(accelerator=None, machine_shape=None):
    """Resolve ``accelerator`` alias and explicit ``machine_shape`` (mutually exclusive)."""
    if accelerator is not None and machine_shape is not None:
        raise ValueError("Pass either accelerator= or machine_shape=, not both.")
    if machine_shape is not None:
        return normalize_accelerator(machine_shape)
    return normalize_accelerator(accelerator)
