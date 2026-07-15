"""
StudioCore Parallel - HTTP 工具函式
封裝 urllib 呼叫（無額外依賴），支援 JSON 請求、multipart 上傳與檔案下載。
內建 429 / 503 自動重試 + 指數退避機制，適合高並發場景。
"""

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

logger = logging.getLogger("StudioCoreParallel")

# 重試設定
MAX_RETRIES = 5              # 最多重試 5 次
INITIAL_BACKOFF = 10         # 第一次退避 10 秒
BACKOFF_MULTIPLIER = 2       # 每次退避倍增
RETRYABLE_CODES = {429, 503} # 可重試的 HTTP 狀態碼


def _should_retry(http_code: int) -> bool:
    return http_code in RETRYABLE_CODES


def _do_request(req, timeout: int) -> bytes:
    """
    執行 urllib request，遇到 429/503 時自動重試（指數退避）。
    成功時回傳 response body bytes。
    """
    backoff = INITIAL_BACKOFF

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()

        except urllib.error.HTTPError as e:
            body_txt = e.read().decode("utf-8", errors="replace") if e.fp else ""

            if _should_retry(e.code) and attempt < MAX_RETRIES:
                # 嘗試讀取 Retry-After header
                retry_after = e.headers.get("Retry-After") if e.headers else None
                wait = int(retry_after) if retry_after and retry_after.isdigit() else backoff

                logger.warning(
                    f"[HTTP] {e.code} on attempt {attempt}/{MAX_RETRIES}. "
                    f"Retrying in {wait}s... (URL: {req.full_url[:80]})"
                )
                time.sleep(wait)
                backoff *= BACKOFF_MULTIPLIER

                # urllib 會消耗掉 request body，需要重建 Request
                req = urllib.request.Request(
                    req.full_url,
                    data=req.data,
                    headers=dict(req.headers),
                    method=req.get_method(),
                )
                continue

            # 不可重試 或 已用完重試次數
            raise RuntimeError(
                f"HTTP {e.code} (after {attempt} attempt(s)): {body_txt}"
            ) from e

        except (TimeoutError, OSError) as e:
            # Socket timeout 也做重試
            if attempt < MAX_RETRIES:
                logger.warning(
                    f"[HTTP] Timeout/Connection error on attempt {attempt}/{MAX_RETRIES}. "
                    f"Retrying in {backoff}s..."
                )
                time.sleep(backoff)
                backoff *= BACKOFF_MULTIPLIER

                req = urllib.request.Request(
                    req.full_url,
                    data=req.data,
                    headers=dict(req.headers),
                    method=req.get_method(),
                )
                continue
            raise RuntimeError(
                f"Connection failed after {attempt} attempt(s): {e}"
            ) from e

    raise RuntimeError("Exhausted all retry attempts.")


def make_request(
    url: str,
    method: str = "POST",
    headers: dict = None,
    json_data: dict = None,
    data: bytes = None,
    timeout: int = 600,
) -> dict:
    if headers is None:
        headers = {}

    body = None
    if json_data is not None:
        body = json.dumps(json_data).encode("utf-8")
        headers.setdefault("Content-Type", "application/json")
    elif data is not None:
        body = data

    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    raw = _do_request(req, timeout).decode("utf-8")
    return json.loads(raw) if raw else {}


def make_multipart_request(
    url: str,
    fields: dict,
    files: dict,
    headers: dict = None,
    timeout: int = 600,
) -> dict:
    """
    fields: { name: str_value }
    files:  { name: (filename, file_bytes, content_type) }
    """
    if headers is None:
        headers = {}

    boundary = uuid.uuid4().hex
    parts: list[bytes] = []

    for name, value in fields.items():
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")
        )

    for name, (filename, file_bytes, ctype) in files.items():
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                f"Content-Type: {ctype}\r\n\r\n"
            ).encode("utf-8")
        )
        parts.append(file_bytes)
        parts.append(b"\r\n")

    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    raw = _do_request(req, timeout).decode("utf-8")
    return json.loads(raw) if raw else {}


def download_file(url: str, headers: dict = None, timeout: int = 600) -> bytes:
    if headers is None:
        headers = {}
    req = urllib.request.Request(url, headers=headers, method="GET")
    return _do_request(req, timeout)
