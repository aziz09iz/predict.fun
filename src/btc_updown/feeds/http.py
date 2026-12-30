"""HTTP helper kecil di atas satu ``httpx.Client`` bersama.

Satu client dipakai ulang untuk semua request, jadi koneksi TCP/TLS tidak
dibuka ulang tiap panggilan. Request GET di-retry otomatis dengan exponential
backoff untuk error jaringan sementara dan status 429/5xx (menghormati header
Retry-After).
"""

import json
import threading
import time

import httpx

DEFAULT_HEADERS = {
    "User-Agent": "btc-updown-paper/1.0",
    "Accept": "application/json",
}

RETRY_STATUS = {429, 500, 502, 503, 504}
DEFAULT_TIMEOUT = 20.0

_lock = threading.Lock()
_client_instance: httpx.Client | None = None


class HttpError(RuntimeError):
    def __init__(self, status: int, url: str, body: str = ""):
        self.status = status
        self.url = url
        self.body = body
        super().__init__(f"HTTP {status} untuk {url}")


def _client() -> httpx.Client:
    """Client bersama (lazy, thread-safe)."""
    global _client_instance
    with _lock:
        if _client_instance is None or _client_instance.is_closed:
            _client_instance = httpx.Client(
                timeout=DEFAULT_TIMEOUT,
                headers=DEFAULT_HEADERS,
                follow_redirects=True,
            )
        return _client_instance


def close_client() -> None:
    """Tutup client bersama (dipakai saat shutdown/test)."""
    global _client_instance
    with _lock:
        if _client_instance is not None:
            _client_instance.close()
            _client_instance = None


def _retry_after(resp) -> float | None:
    try:
        value = resp.headers.get("Retry-After")
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _request(
    method: str,
    url: str,
    *,
    params: dict | None = None,
    json_body: dict | None = None,
    data: dict | None = None,
    headers: dict | None = None,
    timeout: float | None = None,
    retries: int = 3,
) -> str:
    if params:
        params = {k: v for k, v in params.items() if v is not None}
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = _client().request(
                method,
                url,
                params=params,
                json=json_body,
                data=data,
                headers=headers,
                timeout=timeout or DEFAULT_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(min(2**attempt, 8))
                continue
            raise
        if resp.status_code in RETRY_STATUS and attempt < retries:
            time.sleep(_retry_after(resp) or min(2**attempt, 8))
            continue
        if resp.status_code >= 400:
            raise HttpError(resp.status_code, url, (resp.text or "")[:500])
        return resp.text
    assert last_error is not None  # pragma: no cover - loop selalu return/raise
    raise last_error


def get_json(url: str, params: dict | None = None, headers: dict | None = None,
             timeout: float = 20, retries: int = 3):
    return json.loads(
        _request("GET", url, params=params, headers=headers, timeout=timeout, retries=retries)
    )


def post_json(url: str, payload: dict, headers: dict | None = None,
              timeout: float = 20, retries: int = 1):
    return json.loads(
        _request(
            "POST", url, json_body=payload,
            headers={"Content-Type": "application/json", **(headers or {})},
            timeout=timeout, retries=retries,
        )
    )


def request_json(method: str, url: str, payload: dict | None = None,
                 params: dict | None = None, headers: dict | None = None,
                 timeout: float = 20, retries: int = 1):
    """Request JSON generik (GET/POST/DELETE) untuk API yang butuh header auth."""
    return json.loads(
        _request(
            method, url,
            params=params,
            json_body=payload,
            headers={"Content-Type": "application/json", **(headers or {})} if payload is not None else headers,
            timeout=timeout, retries=retries,
        )
    )


def post_form(url: str, fields: dict, timeout: float = 20, retries: int = 1):
    return json.loads(
        _request(
            "POST", url, data=fields,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=timeout, retries=retries,
        )
    )


def post_multipart(
    url: str,
    fields: dict,
    files: dict,
    timeout: float = 20,
    retries: int = 1,
):
    """POST multipart/form-data (mis. Telegram sendDocument).

    ``files``: ``{field: (filename, content_bytes, content_type)}``.
    """
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = _client().post(url, data=fields, files=files, timeout=timeout)
        except httpx.HTTPError as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(min(2**attempt, 8))
                continue
            raise
        if resp.status_code in RETRY_STATUS and attempt < retries:
            time.sleep(_retry_after(resp) or min(2**attempt, 8))
            continue
        if resp.status_code >= 400:
            raise HttpError(resp.status_code, url, (resp.text or "")[:500])
        return json.loads(resp.text)
    assert last_error is not None  # pragma: no cover - loop selalu return/raise
    raise last_error
