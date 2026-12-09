import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from kagglesdk.kernels.types.kernels_api_service import (
    ApiGetKernelResponse,
    ApiKernelBlob,
    ApiKernelMetadata,
    ApiSaveKernelResponse,
    KernelExecutionType,
)

from kaggle_extend_api import KaggleAgent
from kaggle_extend_api.errors import SessionError
from helpers import fake_client
from test_agent import FakeClient, complete


def version(sources, *, number=1):
    response = ApiGetKernelResponse()
    response.metadata = ApiKernelMetadata()
    response.blob = ApiKernelBlob()
    response.metadata.id = 42
    response.metadata.ref = "owner/demo"
    response.metadata.current_version_number = number
    response.metadata.kernel_type = "notebook"
    response.metadata.language = "python"
    response.metadata.is_private = True
    response.metadata.enable_internet = False
    response.metadata.machine_shape = "NvidiaRtxPro6000"
    response.metadata.enable_gpu = True
    response.metadata.competition_data_sources = sources
    response.metadata.dataset_data_sources = ["owner/dataset"]
    response.metadata.kernel_data_sources = ["owner/input"]
    response.metadata.model_data_sources = ["owner/model/pytorch/default/1"]
    response.metadata.category_ids = ["example"]
    response.blob.source = json.dumps({"nbformat": 4, "cells": [
        {"cell_type": "code", "source": ["pass\n"], "execution_count": 1, "outputs": ["old"]}
    ]})
    return response


def config_client(*versions):
    client = fake_client()
    saved = ApiSaveKernelResponse()
    saved.ref = "/code/owner/demo"
    saved.version_number = 2
    get = Mock(side_effect=versions)
    save = Mock(return_value=saved)
    client._kernels = SimpleNamespace(get_kernel=get, save_kernel=save)
    client._auth_call = lambda function, *args: function(*args)
    return client, get, save


def test_attach_competition_preserves_other_inputs_and_checks_saved_version():
    client, get, save = config_client(version(["old"]), version(["old", "example"], number=2))
    result = client.notebook_config("update", "demo", competitions=["example", "example"])
    request = save.call_args.args[0]
    assert request.kernel_execution_type == KernelExecutionType.QUICK_SAVE
    assert request.competition_data_sources == ["old", "example"]
    assert request.dataset_data_sources == ["owner/dataset"]
    assert request.kernel_data_sources == ["owner/input"]
    assert request.model_data_sources == ["owner/model/pytorch/default/1"]
    assert request.category_ids == ["example"]
    assert request.machine_shape == "NvidiaRtxPro6000"
    assert request.is_private and not request.enable_internet
    assert json.loads(request.text)["cells"][0]["source"] == "pass\n"
    assert get.call_args.args[0].version_label == "v2"
    assert result["verified"] and result["version"] == 2


def test_create_handles_kaggle_403_for_missing_slug_and_cannot_update_by_id():
    missing = requests.Response()
    missing.status_code = 403
    client, _, save = config_client(requests.HTTPError(response=missing), version(["example"], number=2))
    result = client.notebook_config("create", "demo", competitions=["example"], accelerator="rtx-pro-6000")
    request = save.call_args.args[0]
    assert "id" not in request.to_dict() and "slug" not in request.to_dict()
    assert request.new_title == "demo"
    assert request.is_private and not request.enable_internet and request.enable_gpu
    assert result["slug"] == "owner/demo" and result["verified"]


def test_repeated_attachment_skips_save_and_mismatched_attachment_is_reported():
    client, _, save = config_client(version(["example"]))
    assert client.notebook_config("update", "demo", competitions=["example"])["changed"] is False
    save.assert_not_called()
    client, _, _ = config_client(version([]), version([], number=2))
    assert client.notebook_config("update", "demo", competitions=["example"])["verified"] is False


def test_kaggle_invalid_competition_response_is_actionable():
    client, _, save = config_client(version([]))
    save.return_value.invalid_competition_sources = ["example"]
    with pytest.raises(SessionError, match="Check membership and rules"):
        client.notebook_config("update", "demo", competitions=["example"])


@pytest.mark.parametrize("reuse", [False, True])
def test_strict_rtx_rejects_t4_fallback_and_only_stops_new_compute(reuse):
    client = FakeClient()
    if reuse:
        from kaggle_extend_api import KernelSession
        client.find_session.return_value = client.wait_session(KernelSession(400, "operation", "owner/demo"))
    client.tools.execute.return_value = {"status": "ok", "stdout": json.dumps({
        "gpus": ["Tesla T4", "Tesla T4"], "gpu_probe": True, "tpu_devices": False,
        "tpu_type": None, "missing_competitions": ["example"],
    })}
    agent = KaggleAgent(client)
    result = complete(agent, agent.open("demo", accelerator="rtx-pro-6000", strict_accelerator=True,
                                       require_competitions=["example"], wait=1))
    assert result["error"]["code"] == "runtime_requirements_unmet"
    assert result["error"]["runtime"]["accelerator_matches"] is False
    assert result["error"]["rules_urls"] == ["https://www.kaggle.com/competitions/example/rules"]
    assert result["error"]["new_session_stopped"] is not reuse
    assert client.stopped == ([] if reuse else [101])
