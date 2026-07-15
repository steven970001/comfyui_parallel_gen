"""
StudioCore Parallel - Vertex AI - Gemini Omni Flash (Submit / Collect)

節點對：
  [Omni Flash (Vertex) Submit]  → job_id (STRING)
  [Omni Flash (Vertex) Collect] → images (IMAGE), video_path (STRING), interaction_id (STRING)

與 nodes/gemini_omniflash_parallel.py（AI Studio / 純 API Key 版本）功能相同，
差別在於改走 **Vertex AI Agent Platform** 的 Interactions 端點：

  POST https://aiplatform.googleapis.com/v1beta1/projects/{project}/locations/{location}/interactions
  Authorization: Bearer <OAuth2 access token>

Vertex AI 不接受單純的 API Key，需要用 GCP Service Account JSON 金鑰換發
OAuth2 Access Token（見 utils/gcp_auth.py，內建快取＋自動刷新，效期內
不會重複打 token 端點）。
"""

import base64
import logging
import os
import re
import time

from ..utils.image_utils import tensor_to_pil, pil_to_base64, video_file_to_tensor
from ..utils.http_utils import make_request, download_file
from ..utils.job_registry import JobRegistry
from ..utils.gcp_auth import get_access_token, get_project_id

logger = logging.getLogger("StudioCoreParallel")

_registry = JobRegistry()

OMNI_MODEL_REF = "gemini-omni-flash-preview"

_MIME_BY_EXT = {
    "mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm",
    "avi": "video/x-msvideo", "mkv": "video/x-matroska",
}

_FILE_ID_RE = re.compile(r"files/([^/:?]+)")


# ═══════════════════════════════════════════════════════════════════
# 背景執行函式
# ═══════════════════════════════════════════════════════════════════

def _extract_model_video(interaction: dict) -> dict | None:
    for step in interaction.get("steps", []):
        if step.get("type") != "model_output":
            continue
        for item in step.get("content", []):
            if item.get("type") == "video":
                return item
    return None


def _bg_omniflash_vertex(
    service_account_json: str,
    project_id: str,
    location: str,
    prompt: str,
    aspect_ratio: str,
    task: str,
    video_path: str | None,
    image_b64: str | None,     # 已在主線程轉好的 base64（或 None）
    previous_interaction_id: str | None,
    poll_interval: int,
    max_wait: int,
):
    """
    完整的 Vertex AI Omni Flash 生成/編輯流程，在背景線程中執行：
    1. 用 Service Account 換發 access token
    2. 組合 input（video/image/text）→ POST .../interactions
    3. 若回應非 completed，輪詢 interaction 直到完成
    4. 影片以 inline（base64）交付則直接解碼；若回傳 uri 則嘗試直接下載（best-effort）
    5. 存檔 → 解碼幀 → IMAGE tensor
    回傳 (tensor, filepath, interaction_id) tuple。
    """
    access_token = get_access_token(service_account_json)
    resolved_project = project_id.strip() if project_id.strip() else get_project_id(service_account_json)

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {access_token}",
    }

    input_parts = []
    if video_path:
        with open(video_path, "rb") as f:
            video_bytes = f.read()
        ext = os.path.splitext(video_path)[1].lower().lstrip(".")
        mime = _MIME_BY_EXT.get(ext, "video/mp4")
        input_parts.append({
            "type": "video",
            "mime_type": mime,
            "data": base64.b64encode(video_bytes).decode("utf-8"),
        })
    if image_b64:
        input_parts.append({
            "type": "image",
            "mime_type": "image/png",
            "data": image_b64,
        })
    input_parts.append({"type": "text", "text": prompt})

    resolved_task = task
    if resolved_task == "auto":
        if video_path:
            resolved_task = "edit"
        elif image_b64:
            resolved_task = "image_to_video"
        else:
            resolved_task = "text_to_video"

    response_format = {"type": "video", "delivery": "inline"}
    if resolved_task != "edit":
        # edit 任務沿用來源影片的長寬比，Vertex 會拒絕另外指定 aspect_ratio
        response_format["aspect_ratio"] = aspect_ratio

    payload = {
        "model": OMNI_MODEL_REF,
        "input": input_parts,
        "response_format": response_format,
        "generation_config": {"video_config": {"task": resolved_task}},
    }
    if previous_interaction_id:
        payload["previous_interaction_id"] = previous_interaction_id.strip()

    url = f"https://aiplatform.googleapis.com/v1beta1/projects/{resolved_project}/locations/{location}/interactions"
    logger.info(f"[BG] OmniFlash(Vertex) task={resolved_task} project={resolved_project} → POST {url}")
    interaction = make_request(url, method="POST", headers=headers, json_data=payload, timeout=max_wait)

    # --- 若非同步完成，輪詢 interaction 狀態（token 可能中途過期，每輪重新取一次） ---
    interaction_id = interaction.get("id", "")
    elapsed = 0
    while interaction.get("status") not in ("completed", "failed") and elapsed < max_wait:
        time.sleep(poll_interval)
        elapsed += poll_interval
        headers["Authorization"] = f"Bearer {get_access_token(service_account_json)}"
        interaction = make_request(f"{url}/{interaction_id}", method="GET", headers=headers)
        logger.info(f"[BG] OmniFlash(Vertex) polling... {elapsed}s / {max_wait}s")

    if interaction.get("status") == "failed":
        raise RuntimeError(f"Omni Flash (Vertex) generation failed: {interaction}")

    video_item = _extract_model_video(interaction)
    if not video_item:
        raise RuntimeError(f"Omni Flash (Vertex): no video in response: {interaction}")

    if video_item.get("data"):
        video_bytes = base64.b64decode(video_item["data"])
    else:
        video_uri = video_item.get("uri")
        if not video_uri:
            raise RuntimeError(f"Omni Flash (Vertex): video item has neither data nor uri: {video_item}")
        # Vertex 目前文件範例僅示範 inline（base64）交付；若遇到 uri，直接嘗試以 Bearer token 下載（best-effort）。
        logger.info("[BG] OmniFlash(Vertex) downloading video via uri (best-effort)...")
        video_bytes = download_file(video_uri, headers=headers)

    # --- 存檔 ---
    import folder_paths
    out_dir = folder_paths.get_output_directory()
    ts = int(time.time())
    filename = f"sc_parallel_omniflash_vertex_{ts}.mp4"
    filepath = os.path.join(out_dir, filename)
    with open(filepath, "wb") as f:
        f.write(video_bytes)
    logger.info(f"[BG] OmniFlash(Vertex) saved: {filepath}")

    # --- 解碼幀 ---
    tensor = video_file_to_tensor(filepath)
    return (tensor, filepath, interaction_id)


# ═══════════════════════════════════════════════════════════════════
# Node 1: Omni Flash (Vertex) Submit
# ═══════════════════════════════════════════════════════════════════

class StudioCoreParallelOmniFlashVertexSubmit:
    """
    StudioCore Parallel - Vertex AI - Omni Flash - Submit
    瞬間發出影片生成／對話式編輯請求（走 Vertex AI，Service Account 驗證），
    在背景線程輪詢並下載。回傳 job_id 供 Collect 節點使用。
    """

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("NaN")

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "service_account_json": ("STRING", {
                    "default": "", "multiline": False,
                    "tooltip": "GCP Service Account 金鑰檔案路徑（JSON），需具備 Vertex AI User 權限",
                }),
                "prompt": ("STRING", {
                    "default": "Make the lighting warmer and add gentle falling snow",
                    "multiline": True,
                    "tooltip": "文字生影片的描述，或影片/圖片編輯指令",
                }),
                "task": ([
                    "auto", "text_to_video", "image_to_video", "edit", "reference_to_video",
                ], {
                    "default": "auto",
                    "tooltip": "auto：依是否提供 video_path/image 自動判斷",
                }),
                "aspect_ratio": (["16:9", "9:16"], {"default": "16:9"}),
            },
            "optional": {
                "project_id": ("STRING", {
                    "default": "", "multiline": False,
                    "tooltip": "GCP Project ID，留空則自動從 service_account_json 讀取",
                }),
                "location": ("STRING", {
                    "default": "global", "multiline": False,
                    "tooltip": "Vertex AI 區域，例如 global / us-central1",
                }),
                "video_path": ("STRING", {
                    "default": "", "multiline": False,
                    "tooltip": "要編輯的來源影片路徑（本機檔案）。上限約 3 秒素材",
                }),
                "image": ("IMAGE", {"tooltip": "Image-to-Video 的來源圖片（選填）"}),
                "previous_interaction_id": ("STRING", {
                    "default": "", "multiline": False,
                    "tooltip": "接上一輪 Collect 節點輸出的 interaction_id，可對同一支影片做多輪對話式編輯",
                }),
                "poll_interval": ("INT", {"default": 10, "min": 5, "max": 60, "step": 5}),
                "max_wait": ("INT", {"default": 600, "min": 60, "max": 1800, "step": 60}),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("job_id",)
    FUNCTION = "submit"
    CATEGORY = "StudioCore Parallel/Vertex AI"
    DESCRIPTION = "[STEP 1] 立刻發出 Vertex AI Omni Flash 影片生成／編輯請求，背景平行執行，回傳 job_id"

    def submit(self, service_account_json, prompt, task, aspect_ratio,
               project_id="", location="global",
               video_path="", image=None, previous_interaction_id="",
               poll_interval=10, max_wait=600):
        if not service_account_json.strip():
            raise ValueError("請提供 service_account_json（GCP Service Account 金鑰檔案路徑）！")
        if not os.path.isfile(service_account_json.strip()):
            raise ValueError(f"找不到 service_account_json 指定的檔案：{service_account_json}")
        if not prompt.strip():
            raise ValueError("請提供 prompt！")

        video_path = video_path.strip() if video_path else ""
        if video_path and not os.path.isfile(video_path):
            raise ValueError(f"找不到 video_path 指定的檔案：{video_path}")

        # 在主線程轉換 image tensor（ComfyUI 主線程環境，torch 安全）
        image_b64 = None
        if image is not None:
            pil_img = tensor_to_pil(image)
            image_b64 = pil_to_base64(pil_img, format="PNG")

        job_id = _registry.submit(
            _bg_omniflash_vertex,
            service_account_json.strip(), project_id, location.strip() or "global",
            prompt, aspect_ratio, task,
            video_path or None, image_b64,
            previous_interaction_id.strip() or None,
            poll_interval, max_wait,
        )
        logger.info(f"[OmniFlash(Vertex) Submit] job_id={job_id}  task={task}  prompt={prompt[:60]}...")
        return (job_id,)


# ═══════════════════════════════════════════════════════════════════
# Node 2: Omni Flash (Vertex) Collect
# ═══════════════════════════════════════════════════════════════════

class StudioCoreParallelOmniFlashVertexCollect:
    """
    StudioCore Parallel - Vertex AI - Omni Flash - Collect
    等待 Omni Flash (Vertex) Submit 任務完成，輸出影片幀 (IMAGE)、路徑 (STRING)，
    以及 interaction_id（可接回下一個 Submit 節點做多輪編輯）。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "job_id": ("STRING", {
                    "default": "", "multiline": False,
                    "tooltip": "來自 Omni Flash (Vertex) Submit 的 job_id",
                }),
            },
            "optional": {
                "collect_timeout": ("INT", {
                    "default": 700, "min": 60, "max": 1800, "step": 60,
                    "tooltip": "等待上限（秒），應 >= Submit 節點的 max_wait",
                }),
            },
        }

    RETURN_TYPES = ("IMAGE", "STRING", "STRING")
    RETURN_NAMES = ("images", "video_path", "interaction_id")
    OUTPUT_NODE = True
    FUNCTION = "collect"
    CATEGORY = "StudioCore Parallel/Vertex AI"
    DESCRIPTION = "[STEP 2] 等待並取回 Vertex AI Omni Flash 影片，輸出全部影片幀(IMAGE) + 儲存路徑 + interaction_id"

    def collect(self, job_id, collect_timeout=700):
        if not job_id.strip():
            raise ValueError("job_id 為空！請確認已連接 Omni Flash (Vertex) Submit 節點的輸出。")
        tensor, filepath, interaction_id = _registry.collect(job_id.strip(), timeout=collect_timeout)
        logger.info(f"[OmniFlash(Vertex) Collect] job_id={job_id} done → {filepath} (interaction_id={interaction_id})")
        return (tensor, filepath, interaction_id)


# ═══════════════════════════════════════════════════════════════════
# Node Mappings
# ═══════════════════════════════════════════════════════════════════

NODE_CLASS_MAPPINGS = {
    "SC_Parallel_OmniFlashVertex_Submit":  StudioCoreParallelOmniFlashVertexSubmit,
    "SC_Parallel_OmniFlashVertex_Collect": StudioCoreParallelOmniFlashVertexCollect,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "SC_Parallel_OmniFlashVertex_Submit":  "SC Parallel - Vertex - Omni Flash - Submit 🚀",
    "SC_Parallel_OmniFlashVertex_Collect": "SC Parallel - Vertex - Omni Flash - Collect 🎞️",
}
