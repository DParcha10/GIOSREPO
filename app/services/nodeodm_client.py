"""Minimal HTTP client for a NodeODM processing node (https://github.com/OpenDroneMap/NodeODM).

NodeODM wraps the OpenDroneMap engine behind a small REST API. This client covers
the calls Tiepoint needs: check the node, create a task with a chunked upload
(init, one request per image, commit), poll it, cancel/restart/remove it, and
stream the finished ``all.zip`` to disk.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence

import httpx

# NodeODM task status codes (libs/statusCodes.js).
QUEUED = 10
RUNNING = 20
FAILED = 30
COMPLETED = 40
CANCELED = 50


class NodeODMError(RuntimeError):
    """Raised when the node is unreachable or answers with an error."""


@dataclass
class NodeODMTaskInfo:
    uuid: str
    name: str
    status_code: int
    progress: float
    processing_time_ms: int
    images_count: int
    error_message: Optional[str]
    raw: Dict[str, Any]

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> "NodeODMTaskInfo":
        status = data.get("status") or {}
        return cls(
            uuid=str(data.get("uuid", "")),
            name=str(data.get("name", "")),
            status_code=int(status.get("code", 0)),
            progress=float(data.get("progress", 0.0) or 0.0),
            processing_time_ms=int(data.get("processingTime", 0) or 0),
            images_count=int(data.get("imagesCount", 0) or 0),
            error_message=status.get("errorMessage"),
            raw=data,
        )


class NodeODMClient:
    def __init__(self, base_url: str, token: str = "", timeout: float = 60.0, transport: Optional[httpx.BaseTransport] = None):
        if not base_url:
            raise NodeODMError("No NodeODM URL configured (set GIOS_NODEODM_URL).")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._transport = transport

    # -- plumbing ---------------------------------------------------------
    def _client(self, timeout: Optional[float] = None) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url,
            timeout=timeout if timeout is not None else self.timeout,
            transport=self._transport,
            follow_redirects=False,
        )

    def _params(self, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        params: Dict[str, Any] = dict(extra or {})
        if self.token:
            params["token"] = self.token
        return params

    @staticmethod
    def _json(resp: httpx.Response) -> Any:
        try:
            data = resp.json()
        except ValueError as exc:
            raise NodeODMError(f"NodeODM answered HTTP {resp.status_code} with a non-JSON body.") from exc
        if resp.status_code >= 400:
            raise NodeODMError(f"NodeODM answered HTTP {resp.status_code}: {data}")
        if isinstance(data, dict) and data.get("error"):
            raise NodeODMError(str(data["error"]))
        return data

    def _get(self, path: str, **params: Any) -> Any:
        try:
            with self._client() as c:
                return self._json(c.get(path, params=self._params(params)))
        except httpx.HTTPError as exc:
            raise NodeODMError(f"Could not reach NodeODM at {self.base_url}: {exc}") from exc

    def _post(self, path: str, data: Optional[Dict[str, Any]] = None, files: Any = None, timeout: Optional[float] = None) -> Any:
        try:
            with self._client(timeout) as c:
                return self._json(c.post(path, params=self._params(), data=data, files=files))
        except httpx.HTTPError as exc:
            raise NodeODMError(f"Could not reach NodeODM at {self.base_url}: {exc}") from exc

    # -- node -------------------------------------------------------------
    def info(self) -> Dict[str, Any]:
        return self._get("/info")

    def options(self) -> List[Dict[str, Any]]:
        return self._get("/options")

    # -- tasks ------------------------------------------------------------
    def create_task(
        self,
        image_paths: Sequence[str],
        name: str,
        options: Optional[List[Dict[str, Any]]] = None,
        gcp_path: Optional[str] = None,
        outputs: Optional[Iterable[str]] = None,
        upload_timeout: float = 600.0,
    ) -> str:
        """Create a task with a chunked upload and return its NodeODM UUID.

        The GCP file, if given, is uploaded as ``gcp_list.txt``: NodeODM moves any
        ``.txt`` upload into the task's GCP folder and ODM looks for that name.
        """
        if not image_paths:
            raise NodeODMError("At least one image is required.")
        form: Dict[str, Any] = {"name": name, "options": json.dumps(options or [])}
        if outputs:
            form["outputs"] = json.dumps(list(outputs))
        # NodeODM parses /task/new/init with multer, which reads multipart bodies only:
        # a urlencoded form is silently ignored, so the name and options would be lost.
        init = self._post("/task/new/init", files=[(k, (None, v)) for k, v in form.items()])
        uuid = init.get("uuid") if isinstance(init, dict) else None
        if not uuid:
            raise NodeODMError(f"NodeODM did not return a task UUID: {init}")

        uploads = [(p, os.path.basename(p)) for p in image_paths]
        if gcp_path:
            uploads.append((gcp_path, "gcp_list.txt"))
        for path, filename in uploads:
            with open(path, "rb") as fh:
                self._post(
                    f"/task/new/upload/{uuid}",
                    files=[("images", (filename, fh, "application/octet-stream"))],
                    timeout=upload_timeout,
                )
        self._post(f"/task/new/commit/{uuid}")
        return uuid

    def task_info(self, uuid: str) -> NodeODMTaskInfo:
        return NodeODMTaskInfo.from_json(self._get(f"/task/{uuid}/info"))

    def task_output(self, uuid: str, line: int = -50) -> List[str]:
        """Last console lines of the ODM run, useful when a task fails."""
        out = self._get(f"/task/{uuid}/output", line=line)
        return out if isinstance(out, list) else []

    def cancel(self, uuid: str) -> None:
        self._post("/task/cancel", data={"uuid": uuid})

    def restart(self, uuid: str, options: Optional[List[Dict[str, Any]]] = None) -> None:
        data = {"uuid": uuid}
        if options is not None:
            data["options"] = json.dumps(options)
        self._post("/task/restart", data=data)

    def remove(self, uuid: str) -> None:
        self._post("/task/remove", data={"uuid": uuid})

    def download_all(self, uuid: str, dest_path: str, timeout: float = 1800.0) -> str:
        """Stream ``all.zip`` for a completed task to ``dest_path``."""
        tmp = dest_path + ".part"
        try:
            with self._client(timeout) as c:
                with c.stream("GET", f"/task/{uuid}/download/all.zip", params=self._params()) as resp:
                    ctype = resp.headers.get("content-type", "")
                    if resp.status_code != 200 or "json" in ctype:
                        resp.read()
                        self._json(resp)  # raises with NodeODM's error text
                        raise NodeODMError(f"NodeODM did not send a zip (HTTP {resp.status_code}).")
                    with open(tmp, "wb") as fh:
                        for chunk in resp.iter_bytes(1024 * 1024):
                            fh.write(chunk)
        except httpx.HTTPError as exc:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise NodeODMError(f"Download from NodeODM failed: {exc}") from exc
        os.replace(tmp, dest_path)
        return dest_path
