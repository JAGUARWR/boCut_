"""Асинхронный клиент локального API boCut Studio для Telegram-бота.

Работает через httpx в отдельном потоке (asyncio.to_thread), без новых
тяжёлых зависимостей. Все запросы к Studio идут с заголовком X-API-Token.
"""
from __future__ import annotations

import asyncio
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from utils.diagnostics import sanitize_diagnostic_text

STUDIO_UNAVAILABLE_MESSAGE = (
    "Studio API недоступен — убедитесь, что boCut Studio запущена на ПК."
)


class StudioApiError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class StudioApiUnavailable(StudioApiError):
    """Локальный сервер Studio не настроен, не запущен или не отвечает."""


class EnvelopeList(list):
    """Список элементов ответа API, у которого доступны и ключи envelope.

    Это позволяет удобно работать и как со списком (`client[0]`), и как с
    исходным ответом API (`client["projects"]`, `client.get("queue_total")`).
    """

    def __init__(self, items: list[Any], payload: Mapping[str, Any] | None = None) -> None:
        super().__init__(items)
        self.payload: dict[str, Any] = dict(payload or {})

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, str):
            return self.payload[key]
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        return self.payload.get(key, default)

    def keys(self):
        return self.payload.keys()

    def items(self):
        return self.payload.items()


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, EnvelopeList):
        return dict(value.payload)
    return dict(value) if isinstance(value, Mapping) else {}


def _detail_from_response(resp: httpx.Response) -> str:
    try:
        data = resp.json()
    except Exception:
        return (resp.text or "").strip()[:400]
    if isinstance(data, Mapping):
        return str(data.get("detail") or data.get("error") or data.get("message") or "")
    return str(data)[:400]


class StudioClient:
    """Тонкая обёртка над REST API Studio (только stdlib + httpx)."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        timeout: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        raw_url = base_url if base_url is not None else os.environ.get("BOCUT_STUDIO_URL", "")
        raw_token = token if token is not None else os.environ.get("BOCUT_STUDIO_TOKEN", "")
        self.base_url = str(raw_url or "").strip().rstrip("/")
        self.token = str(raw_token or "").strip()
        self.timeout = float(timeout)
        self.transport = transport

    @classmethod
    def from_env(cls, **kwargs: Any) -> StudioClient:
        return cls(**kwargs)

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.token)

    def _headers(self) -> dict[str, str]:
        return {
            "X-API-Token": self.token,
            "Accept": "application/json",
            "User-Agent": "boCut-Telegram-Bot/1.7",
        }

    def _client_kwargs(self, timeout: float | None = None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "timeout": self.timeout if timeout is None else float(timeout),
            "trust_env": False,
            "follow_redirects": False,
        }
        if self.transport is not None:
            kwargs["transport"] = self.transport
        return kwargs

    def _sync_request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        if not self.configured:
            raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)
        url = f"{self.base_url}{path}"
        try:
            with httpx.Client(**self._client_kwargs(timeout=timeout)) as client:
                resp = client.request(
                    method,
                    url,
                    headers=self._headers(),
                    json=json_body,
                    params=dict(params) if params else None,
                )
        except (httpx.RequestError, OSError, TimeoutError) as exc:
            raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE) from exc
        if not resp.is_success:
            detail = sanitize_diagnostic_text(_detail_from_response(resp).replace(self.token, "***"))[:400]
            if resp.status_code in (502, 503, 504):
                raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)
            message = f"Studio API {resp.status_code}"
            if detail:
                message = f"{message}: {detail}"
            raise StudioApiError(message, status_code=resp.status_code)
        try:
            return resp.json()
        except ValueError as exc:
            if resp.status_code == 204:
                return {}
            raise StudioApiError("Studio вернула некорректный ответ. Проверьте подключение к приложению.") from exc

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        return await asyncio.to_thread(
            self._sync_request,
            method,
            path,
            json_body=json_body,
            params=params,
            timeout=timeout,
        )

    # ------------------------------------------------------------ health/status
    async def health(self) -> dict[str, Any]:
        return _as_dict(await self._request("GET", "/api/health"))

    async def get_health(self) -> dict[str, Any]:
        return await self.health()

    async def get_status(self) -> dict[str, Any]:
        return await self.health()

    async def status(self) -> dict[str, Any]:
        return await self.health()

    # ----------------------------------------------------------------- projects
    async def get_projects_state(self) -> dict[str, Any]:
        return _as_dict(await self._request("GET", "/api/projects"))

    async def list_projects(self) -> EnvelopeList:
        payload = await self.get_projects_state()
        items = payload.get("projects") or payload.get("jobs") or []
        return EnvelopeList(list(items) if isinstance(items, list) else [], payload)

    async def projects(self) -> EnvelopeList:
        return await self.list_projects()

    async def get_projects(self) -> EnvelopeList:
        return await self.list_projects()

    async def get_project(self, project_id: str) -> dict[str, Any]:
        pid = quote(str(project_id), safe="")
        return _as_dict(await self._request("GET", f"/api/projects/{pid}"))

    async def create_project(
        self,
        source: str | Mapping[str, Any],
        config: Mapping[str, Any] | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        if isinstance(source, Mapping):
            payload = dict(source)
            if config:
                payload.setdefault("config", dict(config))
            if title:
                payload.setdefault("title", title)
        else:
            payload = {"source": str(source), "config": dict(config or {})}
            if title:
                payload["title"] = str(title)
        return _as_dict(await self._request("POST", "/api/projects", json_body=payload))

    async def cancel_project(self, project_id: str) -> dict[str, Any]:
        pid = quote(str(project_id), safe="")
        return _as_dict(await self._request("POST", f"/api/projects/{pid}/cancel"))

    async def delete_project(self, project_id: str) -> dict[str, Any]:
        pid = quote(str(project_id), safe="")
        return _as_dict(await self._request("DELETE", f"/api/projects/{pid}"))

    async def randomize_styles(self, project_id: str, rerender: bool = True) -> dict[str, Any]:
        pid = quote(str(project_id), safe="")
        return _as_dict(
            await self._request(
                "POST",
                f"/api/projects/{pid}/randomize-styles",
                json_body={"rerender": bool(rerender)},
            )
        )

    async def rerender_all(
        self,
        project_id: str,
        clip_ids: list[str] | None = None,
        overrides: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        pid = quote(str(project_id), safe="")
        return _as_dict(
            await self._request(
                "POST",
                f"/api/projects/{pid}/rerender-all",
                json_body={
                    "clip_ids": clip_ids or None,
                    "overrides": dict(overrides or {}),
                },
            )
        )

    async def get_batch_rerender_status(self, project_id: str) -> dict[str, Any]:
        pid = quote(str(project_id), safe="")
        return _as_dict(
            await self._request("GET", f"/api/projects/{pid}/rerender-all/status")
        )

    async def cancel_batch_rerender(self, project_id: str) -> dict[str, Any]:
        pid = quote(str(project_id), safe="")
        return _as_dict(
            await self._request("POST", f"/api/projects/{pid}/rerender-all/cancel")
        )

    async def clear_queue(self) -> dict[str, Any]:
        return _as_dict(await self._request("POST", "/api/projects/clear-queue"))

    # ------------------------------------------------------------ presets/assets
    async def list_presets(self, *, timeout: float | None = None) -> EnvelopeList:
        payload = _as_dict(await self._request("GET", "/api/presets", timeout=timeout))
        items = payload.get("presets") or []
        return EnvelopeList(list(items) if isinstance(items, list) else [], payload)

    async def presets(self, *, timeout: float | None = None) -> EnvelopeList:
        return await self.list_presets(timeout=timeout)

    async def get_presets(self, *, timeout: float | None = None) -> EnvelopeList:
        return await self.list_presets(timeout=timeout)

    async def list_assets(self, *, timeout: float | None = None) -> dict[str, Any]:
        return _as_dict(await self._request("GET", "/api/assets", timeout=timeout))

    # ---------------------------------------------------- залипалки и сервис
    async def list_retentions(self, *, timeout: float | None = None) -> EnvelopeList:
        payload = _as_dict(await self._request("GET", "/api/retentions", timeout=timeout))
        items = payload.get("retentions") or []
        return EnvelopeList(list(items) if isinstance(items, list) else [], payload)

    async def retentions(self, *, timeout: float | None = None) -> EnvelopeList:
        return await self.list_retentions(timeout=timeout)

    async def get_retentions(self, *, timeout: float | None = None) -> EnvelopeList:
        return await self.list_retentions(timeout=timeout)

    async def list_retention_presets(self, *, timeout: float | None = None) -> EnvelopeList:
        payload = _as_dict(await self._request("GET", "/api/retention/presets", timeout=timeout))
        items = payload.get("presets") or []
        return EnvelopeList(list(items) if isinstance(items, list) else [], payload)

    async def retention_presets(self, *, timeout: float | None = None) -> EnvelopeList:
        return await self.list_retention_presets(timeout=timeout)

    async def get_retention_presets(self, *, timeout: float | None = None) -> EnvelopeList:
        return await self.list_retention_presets(timeout=timeout)

    # ------------------------------------------------------- streamers / live
    async def list_streamers(self, *, timeout: float | None = None) -> EnvelopeList:
        payload = _as_dict(await self._request("GET", "/api/streamers", timeout=timeout))
        items = payload.get("streamers") or []
        return EnvelopeList(list(items) if isinstance(items, list) else [], payload)

    async def streamers(self, *, timeout: float | None = None) -> EnvelopeList:
        return await self.list_streamers(timeout=timeout)

    async def list_live_captures(self, *, timeout: float | None = None) -> EnvelopeList:
        payload = _as_dict(await self._request("GET", "/api/live-capture", timeout=timeout))
        items = payload.get("captures") or []
        return EnvelopeList(list(items) if isinstance(items, list) else [], payload)

    async def start_live_capture(
        self,
        streamer_id: str,
        duration_minutes: int | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        sid = quote(str(streamer_id), safe="")
        body: dict[str, Any] = {}
        if duration_minutes is not None:
            body["duration_minutes"] = int(duration_minutes)
        return _as_dict(
            await self._request(
                "POST",
                f"/api/streamers/{sid}/live-capture/start",
                json_body=body,
                timeout=timeout,
            )
        )

    async def stop_live_capture(self, capture_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        cid = quote(str(capture_id), safe="")
        return _as_dict(
            await self._request("POST", f"/api/live-capture/{cid}/stop", timeout=timeout)
        )

    async def cancel_live_capture(self, capture_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        cid = quote(str(capture_id), safe="")
        return _as_dict(
            await self._request("POST", f"/api/live-capture/{cid}/cancel", timeout=timeout)
        )

    # ---------------------------------------------- починка с ИИ и обслуживание
    async def start_ai_repair(
        self,
        project_id: str | None = None,
        error: str | None = None,
        logs: list[str] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if project_id:
            payload["project_id"] = str(project_id)
        if error:
            payload["error"] = str(error)
        if logs:
            payload["logs"] = [str(x) for x in logs]
        return _as_dict(
            await self._request("POST", "/api/ai/repair/start", json_body=payload)
        )

    async def ai_repair_start(
        self,
        project_id: str | None = None,
        error: str | None = None,
        logs: list[str] | None = None,
    ) -> dict[str, Any]:
        return await self.start_ai_repair(project_id=project_id, error=error, logs=logs)

    async def get_ai_repair_status(self, job_id: str) -> dict[str, Any]:
        jid = quote(str(job_id), safe="")
        return _as_dict(await self._request("GET", f"/api/ai/repair/status/{jid}"))

    async def ai_repair_status(self, job_id: str) -> dict[str, Any]:
        return await self.get_ai_repair_status(job_id)

    async def apply_ai_action(
        self, action_id: str, job_id: str | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"action_id": str(action_id)}
        if job_id:
            payload["job_id"] = str(job_id)
        return _as_dict(
            await self._request("POST", "/api/ai/action", json_body=payload)
        )

    async def ai_action(self, action_id: str, job_id: str | None = None) -> dict[str, Any]:
        return await self.apply_ai_action(action_id, job_id)

    async def update_ytdlp(self) -> dict[str, Any]:
        return _as_dict(
            await self._request(
                "POST",
                "/api/ytdlp/update",
                timeout=max(float(self.timeout), 180.0),
            )
        )

    async def clean_temp_files(self) -> dict[str, Any]:
        return _as_dict(await self._request("POST", "/api/system/clean-temp"))

    async def clean_temp(self) -> dict[str, Any]:
        return await self.clean_temp_files()

    async def clear_temp_files(self) -> dict[str, Any]:
        return await self.clean_temp_files()

    async def resume_project(self, project_id: str, restart: bool = False) -> dict[str, Any]:
        pid = quote(str(project_id), safe="")
        return _as_dict(
            await self._request(
                "POST",
                f"/api/projects/{pid}/resume",
                json_body={"restart": bool(restart)},
            )
        )

    async def restart_project(self, project_id: str, restart: bool = False) -> dict[str, Any]:
        return await self.resume_project(project_id, restart=restart)

    async def get_pc_diagnostics(self) -> dict[str, Any]:
        result: dict[str, Any] = {"health": await self.health()}
        try:
            projects_state = await self.get_projects_state()
            result["projects"] = projects_state.get("projects") or projects_state.get("jobs") or []
            result["queue_total"] = projects_state.get("queue_total")
        except Exception:
            result["projects"] = []
        return result

    # ----------------------------------------------------------------- clips
    async def get_clip_editor(self, clip_id: str) -> dict[str, Any]:
        cid = quote(str(clip_id), safe="")
        return _as_dict(await self._request("GET", f"/api/clips/{cid}/editor-data"))

    def _download_clip_sync(self, clip_id: str, dest: Path) -> Path:
        if not self.configured:
            raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE)
        cid = quote(str(clip_id), safe="")
        url = f"{self.base_url}/api/media/clip/{cid}"
        partial = None
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            with httpx.Client(**self._client_kwargs()) as client:
                with client.stream("GET", url, headers=self._headers()) as resp:
                    if not resp.is_success:
                        raise StudioApiError(
                            f"Studio API {resp.status_code}",
                            status_code=resp.status_code,
                        )
                    with tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".part", delete=False) as fh:
                        partial = Path(fh.name)
                        for chunk in resp.iter_bytes(1024 * 1024):
                            if chunk:
                                fh.write(chunk)
                        if not fh.tell():
                            raise StudioApiError("Studio вернула пустой файл клипа")
            partial.replace(dest)
        except (httpx.RequestError, TimeoutError) as exc:
            raise StudioApiUnavailable(STUDIO_UNAVAILABLE_MESSAGE) from exc
        except OSError as exc:
            raise StudioApiError("Не удалось сохранить файл клипа на диск") from exc
        finally:
            if partial is not None:
                partial.unlink(missing_ok=True)
        return dest

    async def download_clip(self, clip_id: str, dest: Path) -> Path:
        return await asyncio.to_thread(self._download_clip_sync, clip_id, Path(dest))
