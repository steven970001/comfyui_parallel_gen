"""
StudioCore Parallel - GCP Service Account 認證工具
用 Service Account JSON 金鑰檔案換發／快取 Vertex AI OAuth2 Access Token。

同一把金鑰檔案路徑的 Credentials 物件會被快取，效期內重複使用，
接近或已過期時才呼叫 Google 換發新 token（執行緒安全）。
"""

import json
import logging
import threading

from google.auth.transport.requests import Request
from google.oauth2 import service_account

logger = logging.getLogger("StudioCoreParallel")

_SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]

_cred_cache: dict[str, service_account.Credentials] = {}
_cache_lock = threading.Lock()


def get_access_token(service_account_json_path: str) -> str:
    """
    回傳指定 Service Account 金鑰檔案對應的有效 access token。
    Token 快過期或已過期才會實際打網路換發，其餘情況直接用快取。
    """
    path = service_account_json_path.strip()

    with _cache_lock:
        creds = _cred_cache.get(path)
        if creds is None:
            creds = service_account.Credentials.from_service_account_file(path, scopes=_SCOPES)
            _cred_cache[path] = creds

        if not creds.valid:
            creds.refresh(Request())
            logger.info(f"[GCP Auth] Refreshed Vertex AI access token ({path})")

        return creds.token


def get_project_id(service_account_json_path: str) -> str:
    """從 Service Account JSON 檔案讀取 project_id（使用者未手動指定 project_id 時的備援）。"""
    with open(service_account_json_path.strip(), "r", encoding="utf-8") as f:
        data = json.load(f)
    project_id = data.get("project_id", "")
    if not project_id:
        raise ValueError(f"Service Account JSON 內找不到 project_id：{service_account_json_path}")
    return project_id
