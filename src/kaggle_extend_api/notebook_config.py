"""Read and quick-save notebook versions with the Kaggle SDK."""

import json
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

import requests
from kagglesdk.kernels.types.kernels_api_service import (
    ApiGetKernelRequest,
    ApiSaveKernelRequest,
    KernelExecutionType,
)

from kaggle_extend_api.accelerators import normalize_accelerator
from kaggle_extend_api.errors import SessionError

_SLUG = re.compile(r"[a-z0-9][a-z0-9-]*")
_SOURCES = ("dataset_data_sources", "kernel_data_sources", "model_data_sources")
_EMPTY_NOTEBOOK = {"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}


def competition_slugs(values):
    if values is None:
        return []
    if not isinstance(values, (tuple, list)) or not all(
        isinstance(value, str) and _SLUG.fullmatch(value) for value in values
    ):
        raise ValueError("Use competition slugs such as 'example-competition'")
    return list(dict.fromkeys(values))


def rules_urls(competitions):
    return [f"https://www.kaggle.com/competitions/{slug}/rules" for slug in competitions]


def _notebook_ref(value):
    path = urlsplit(value).path.strip("/").removeprefix("code/")
    if len(path.split("/")) != 2 or not all(_SLUG.fullmatch(part) for part in path.split("/")):
        raise SessionError("Kaggle returned an invalid notebook reference")
    return path


def _http_status(exc):
    return exc.response.status_code if exc.response is not None else None


def _notebook_source(source):
    try:
        document = json.loads(source)
        if not isinstance(document["cells"], list) or document["nbformat"] != 4:
            raise ValueError
        for cell in document["cells"]:
            if isinstance(cell.get("source"), list):
                cell["source"] = "".join(cell["source"])
            if cell.get("cell_type") == "code":
                cell.update(outputs=[], execution_count=None)
    except (KeyError, ValueError, TypeError, AttributeError):
        raise ValueError("Notebook source must be a valid nbformat 4 JSON document") from None
    return json.dumps(document, ensure_ascii=False)


class NotebookConfigMixin:
    _save_notebook_lock = threading.RLock()

    def _get_notebook_version(self, ref, version=None):
        owner, slug = ref.split("/")
        request = ApiGetKernelRequest()
        request.user_name = owner
        request.kernel_slug = slug
        if version:
            request.version_label = f"v{version}"
        return self._auth_call(self._kernels.get_kernel, request)

    @staticmethod
    def _notebook_metadata(metadata):
        machine = metadata.machine_shape
        if machine.lower() in ("none", "cpu"):
            machine = ""
        return {
            "slug": _notebook_ref(metadata.ref),
            "title": metadata.title,
            "version": metadata.current_version_number,
            "competitions": list(metadata.competition_data_sources),
            "datasets": list(metadata.dataset_data_sources),
            "notebooks": list(metadata.kernel_data_sources),
            "models": list(metadata.model_data_sources),
            "private": metadata.is_private,
            "internet": metadata.enable_internet,
            "accelerator": machine or ("gpu" if metadata.enable_gpu else "tpu" if metadata.enable_tpu else "cpu"),
        }

    def notebook_config(self, action, slug, *, title=None, source_path=None, competitions=None,
                        accelerator=None, internet=None):
        """Inspect or quick-save a Python notebook. Updates add competition inputs."""
        if action not in ("get", "create", "update"):
            raise ValueError("action must be get/create/update")
        ref = self._normalize_slug(slug).lower()
        if not all(_SLUG.fullmatch(part) for part in ref.split("/")):
            raise ValueError("Use owner/notebook-slug or a bare notebook slug")
        if action == "get":
            if any(value is not None for value in (title, source_path, competitions, accelerator, internet)):
                raise ValueError("get accepts only slug and account")
            try:
                return self._notebook_metadata(self._get_notebook_version(ref).metadata)
            except requests.HTTPError as exc:
                raise SessionError(f"Cannot read notebook (HTTP {_http_status(exc)})") from None

        added = competition_slugs(competitions)
        shape = normalize_accelerator(accelerator)
        if action == "update" and title is not None:
            raise ValueError("title applies to creation")
        if action == "create":
            owner, requested_slug = ref.split("/")
            username = self.auth.username or self._username_from_token()
            if not username or owner != username.lower():
                raise ValueError("Create requires the signed-in Kaggle account's own notebook slug")
            title = (title or requested_slug.replace("-", " ")).strip()
            if re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") != requested_slug:
                raise ValueError("The title must produce the requested Kaggle slug")
        if action == "update" and not (added or accelerator is not None or internet is not None or source_path):
            raise ValueError("Specify at least one notebook update")
        source = _notebook_source(Path(source_path).read_text(encoding="utf-8-sig")) if source_path else None

        with self._save_notebook_lock:
            previous = None
            try:
                previous = self._get_notebook_version(ref)
            except requests.HTTPError as exc:
                if action != "create" or _http_status(exc) not in (403, 404):
                    raise SessionError(f"Cannot check notebook (HTTP {_http_status(exc)})") from None
            if action == "create" and previous is not None:
                raise ValueError("Notebook already exists. Use action='update' to change it.")
            metadata = previous.metadata if previous is not None else None
            if metadata is not None and (
                not metadata.id or _notebook_ref(metadata.ref) != ref or metadata.kernel_type.lower() != "notebook"
                or metadata.language.lower() != "python" or not previous.blob.source
            ):
                raise SessionError("Updates require a readable, saved Python notebook version")

            save = ApiSaveKernelRequest()
            if metadata is not None:
                save.id = metadata.id
                save.slug = ref
                for field in (*_SOURCES, "category_ids"):
                    setattr(save, field, list(getattr(metadata, field)))
                if accelerator is None and metadata.docker_image:
                    save.docker_image = metadata.docker_image
            else:
                save.new_title = title.strip()
            save.language = "python"
            save.kernel_type = "notebook"
            save.text = source or _notebook_source(previous.blob.source if previous else json.dumps(_EMPTY_NOTEBOOK))
            save.is_private = metadata.is_private if metadata is not None else True
            save.enable_internet = internet if internet is not None else bool(metadata and metadata.enable_internet)
            if accelerator is None and metadata is not None:
                save.enable_gpu = metadata.enable_gpu
                save.enable_tpu = metadata.enable_tpu
                if metadata.machine_shape:
                    save.machine_shape = metadata.machine_shape
            else:
                save.enable_tpu = bool(shape and shape.lower().startswith("tpu"))
                save.enable_gpu = bool(shape and not save.enable_tpu)
                if shape:
                    save.machine_shape = shape
            save.competition_data_sources = list(dict.fromkeys([
                *(metadata.competition_data_sources if metadata is not None else []), *added
            ]))
            if (
                metadata is not None and source is None and accelerator is None
                and save.competition_data_sources == metadata.competition_data_sources
                and save.enable_internet == metadata.enable_internet
            ):
                return {**self._notebook_metadata(metadata), "changed": False}
            save.kernel_execution_type = KernelExecutionType.QUICK_SAVE
            try:
                response = self._auth_call(self._kernels.save_kernel, save)
            except requests.HTTPError as exc:
                status = _http_status(exc)
                hint = " Check ownership and accept the competition rules on Kaggle." if status == 403 else ""
                raise SessionError(f"Quick Save failed (HTTP {status}).{hint}") from None
            invalid = list(response.invalid_competition_sources)
            if invalid:
                raise SessionError(f"Kaggle rejected competition inputs {invalid!r}. Check membership and rules.")
            if response.error or not response.ref or not response.version_number:
                raise SessionError("Kaggle did not confirm Quick Save. Inspect the notebook before retrying.")

            created_ref = _notebook_ref(response.ref)
            result = {"slug": created_ref, "version": response.version_number, "changed": True,
                      "verified": False, "rules_urls": rules_urls(added)}
            try:
                saved = self._notebook_metadata(self._get_notebook_version(created_ref, response.version_number).metadata)
            except (requests.RequestException, SessionError):
                return result
            result["verified"] = (saved["slug"] == ref and saved["private"] == save.is_private
                                  and saved["internet"] == save.enable_internet
                                  and set(saved["competitions"]) == set(save.competition_data_sources)
                                  and (accelerator is None or saved["accelerator"] == (shape or "cpu")))
            return {**saved, **result}
