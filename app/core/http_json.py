import asyncio
import json
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


@dataclass(frozen=True)
class JsonHttpResponse:
    status_code: int
    body: Any


class JsonHttpError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AsyncJsonHttpClient:
    """Small dependency-free JSON client for trusted service endpoints."""

    async def request(
        self,
        *,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        json_body: Any | None = None,
        timeout_seconds: float,
    ) -> JsonHttpResponse:
        return await asyncio.to_thread(
            self._request,
            method=method,
            url=url,
            headers=headers or {},
            json_body=json_body,
            timeout_seconds=timeout_seconds,
        )

    @staticmethod
    def _request(
        *,
        method: str,
        url: str,
        headers: dict[str, str],
        json_body: Any | None,
        timeout_seconds: float,
    ) -> JsonHttpResponse:
        request_headers = {"Accept": "application/json", **headers}
        data = None
        if json_body is not None:
            data = json.dumps(
                json_body,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        request = Request(
            url,
            data=data,
            headers=request_headers,
            method=method.upper(),
        )
        try:
            with urlopen(request, timeout=timeout_seconds) as response:
                status_code = response.status
                content = response.read()
        except HTTPError as exc:
            content = exc.read()
            detail = AsyncJsonHttpClient._error_detail(content)
            raise JsonHttpError(
                f"HTTP service returned {exc.code}{detail}",
                status_code=exc.code,
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise JsonHttpError("HTTP service is unavailable") from exc

        if not content:
            body: Any = None
        else:
            try:
                body = json.loads(content)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise JsonHttpError(
                    "HTTP service returned an invalid JSON response",
                    status_code=status_code,
                ) from exc
        return JsonHttpResponse(status_code=status_code, body=body)

    @staticmethod
    def _error_detail(content: bytes) -> str:
        if not content:
            return ""
        try:
            payload = json.loads(content)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return ""
        if isinstance(payload, dict):
            value = payload.get("status") or payload.get("error") or payload.get("detail")
            if isinstance(value, str):
                return f": {value[:300]}"
            if isinstance(value, dict):
                message = value.get("message") or value.get("error")
                if isinstance(message, str):
                    return f": {message[:300]}"
        return ""
