"""Offline tests: accelerator aliases, URL parsing, operation parsing."""

import pytest

from kaggle_extend_api.accelerators import normalize_accelerator, canonical_machine_shape
from kaggle_extend_api.errors import SessionError, ToolError
from kaggle_extend_api.session import operation_result, parse_operation
from kaggle_extend_api.tools import parse_channels_url
from kaggle_extend_api.tools import JupyterTools
from kaggle_extend_api.client import _find_request_class


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, None),
        ("", None),
        ("cpu", None),
        ("none", None),
        ("t4", "NvidiaTeslaT4"),
        ("T4", "NvidiaTeslaT4"),
        ("p100", "NvidiaTeslaP100"),
        ("t4-highmem", "NvidiaTeslaT4Highmem"),
        ("l4", "NvidiaL4"),
        ("a100", "NvidiaTeslaA100"),
        ("h100", "NvidiaH100"),
        ("tpu", "Tpu1VmV38"),
        ("nvidiateslat4", "NvidiaTeslaT4"),
        ("tpu1vmv38", "Tpu1VmV38"),
        ("NvidiaTeslaT4", "NvidiaTeslaT4"),
    ],
)
def test_normalize_accelerator(raw, expected):
    assert normalize_accelerator(raw) == expected


def test_normalize_accelerator_rejects_unknown():
    with pytest.raises(ValueError, match="Unknown accelerator"):
        normalize_accelerator("v100")


def test_machine_shape_and_accelerator_mutually_exclusive():
    with pytest.raises(ValueError, match="not both"):
        canonical_machine_shape(accelerator="t4", machine_shape="NvidiaTeslaP100")
    assert canonical_machine_shape(machine_shape="nvidiateslap100") == "NvidiaTeslaP100"


def test_parse_operation_extracts_session_id():
    session_id, name = parse_operation(
        {"name": "operations/create-kernel-session/123", "metadata": {"kernelSessionId": 123}}
    )
    assert session_id == 123
    assert name == "operations/create-kernel-session/123"


def test_parse_operation_requires_session_id():
    with pytest.raises(SessionError, match="kernelSessionId"):
        parse_operation({"name": "operations/create-kernel-session/123", "metadata": {}})


def test_operation_result_urls():
    url, tokenized = operation_result(
        {"done": True, "response": {"jupyterUrl": "https://h/proxy", "tokenizedJupyterUrl": "https://h?token=x"}}
    )
    assert url == "https://h/proxy"
    assert tokenized == "https://h?token=x"


def test_operation_result_raises_on_error():
    with pytest.raises(SessionError, match="quota"):
        operation_result({"done": True, "error": {"code": 400, "message": "quota exceeded"}})


def test_operation_result_requires_url():
    with pytest.raises(SessionError, match="jupyterUrl"):
        operation_result({"done": True, "response": {}})


def test_parse_channels_url():
    base, kernel = parse_channels_url(
        "wss://kkb-production.jupyter-proxy.kaggle.net/k/1/jwt/proxy"
        "/api/kernels/11e073f0-e82d-4029-be8d-3918f7ed1a9e/channels?session_id=s"
    )
    assert base == "https://kkb-production.jupyter-proxy.kaggle.net/k/1/jwt/proxy"
    assert kernel == "11e073f0-e82d-4029-be8d-3918f7ed1a9e"


def test_parse_channels_url_rejects_foreign():
    with pytest.raises(ToolError):
        parse_channels_url("wss://example.com/api/kernels/x/channels")


def test_new_code_cell_shape():
    cell = JupyterTools.new_code_cell("print(1)")
    assert cell["cell_type"] == "code"
    assert cell["source"] == "print(1)"
    assert cell["outputs"] == []
    assert cell["execution_count"] is None


def test_new_markdown_cell_shape():
    cell = JupyterTools.new_markdown_cell("# hi")
    assert cell["cell_type"] == "markdown"
    assert cell["source"] == "# hi"


def test_list_cells_handles_str_and_list_sources():
    tools = JupyterTools.__new__(JupyterTools)  # no network needed for static helpers
    nb = {"cells": [
        {"cell_type": "code", "source": "print(1)"},
        {"cell_type": "markdown", "source": ["# a\n", "b"]},
    ]}
    # list_cells/get_cell hit the network; emulate via the same normalization
    from kaggle_extend_api.tools import _cell_source
    assert _cell_source(nb["cells"][0]) == "print(1)"
    assert _cell_source(nb["cells"][1]) == "# a\nb"


def test_find_request_class_known_methods():
    assert _find_request_class("list_kernels").__name__ == "ApiListKernelsRequest"
    assert _find_request_class("create_kernel_session").__name__ == "ApiCreateKernelSessionRequest"
    assert _find_request_class("get_operation").__name__ == "GetOperationRequest"
    assert _find_request_class("definitely_not_a_real_method_xyz") is None
