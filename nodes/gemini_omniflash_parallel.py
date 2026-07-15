"""
StudioCore Parallel - Gemini API - Omni Flash (Submit / Collect)

節點對：
  [Omni Flash Submit]  → job_id (STRING)
  [Omni Flash Collect] → images (IMAGE), video_path (STRING), interaction_id (STRING)

Gemini Omni Flash（model: gemini-omni-flash-preview）透過 Interactions API
支援「文字生影片」「圖片生影片」「影片對話式編輯」三種模式，同一顆節點依
是否提供 video_path / image 自動判斷任務類型（也可手動指定）。

Submit 節點瞬間回傳，所有請求在背景線程平行執行（含輪詢／檔案下載）。
Collect 節點等待完成後輸出影片幀（IMAGE tensor）、影片路徑，以及
interaction_id（可接回下一個 Submit 節點的 previous_interaction_id，
串接多輪「對話式編輯」）。
"""

import base64
import logging
import os
import re
import time

from ..utils.image_utils import tensor_to_pil, pil_to_base64, video_file_to_tensor
from ..utils.http_utils import make_request, download_file
from ..utils.job_registry import JobRegistry

logger = logging.getLogger("StudioCoreParallel")

_registry = JobRegistry()

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
OMNI_MODEL_ID = "gemini-omni-flash-preview"

_MIME_BY_EXT = {
    "mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm",
    "avi": "video/x-msvideo", "mkv": "video/x-matroska",
}

_FILE_ID_RE = re.compile(r"files/([^/:?]+)")


# ═══════════════════════════════════════════════════════════════════
# 背景執行函式（整個流程：組 input → 送請求 → [輪詢] → 下載 → 轉 tensor）
# ═══════════════════════════════════════════════════════════════════

def _extract_model_video(interaction: dict) -> dict | None:
    """從 Interactions API 回應中找出 model_output 的 video content。"""
    for step in interaction.get("steps", []):
        if step.get("type") != "model_output":
            continue
        for item in step.get("content", []):
            if item.get("type") == "video":
                return item
    return None


def _wait_file_active(file_uri: str, headers: dict, poll_interval: int, max_wait: int) -> None:
    """URI delivery 的影片存放於 Files API，需輪詢至 state == ACTIVE 才能下載。"""
    m = _FILE_ID_RE.search(file_uri)
    if not m:
        return  # 找不到 file id 就直接嘗試下載，交給 download_file 報錯
    file_id = m.group(1)
    status_url = f"{GEMINI_BASE_URL}/files/{file_id}"

    elapsed = 0
    while elapsed < max_wait:
        info = make_request(status_url, method="GET", headers=headers)
        state = info.get("state", "")
        if state == "ACTIVE":
            return
        if state == "FAILED":
            raise RuntimeError(f"Omni Flash: file processing failed: {info}")
        time.sleep(poll_interval)
        elapsed += poll_interval
        logger.info(f"[BG] OmniFlash file polling... {elapsed}s / {max_wait}s (state={state})")

    raise TimeoutError(f"Omni Flash: file not ACTIVE after {max_wait}s")


def _bg_omniflash(
    api_key: str,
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
    完整的 Omni Flash 生成/編輯流程，在背景線程中執行：
    1. 組合 input（video/image/text）→ POST /interactions
    2. 若回應非 completed，輪詢 interaction 直到完成
    3. 若影片以 URI 交付，輪詢 Files API 至 ACTIVE 後下載；base64 交付則直接解碼
    4. 存檔 → 解碼幀 → IMAGE tensor
    回傳 (tensor, filepath, interaction_id) tuple。
    """
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key.strip(),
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

    response_format = {"type": "video", "delivery": "uri"}
    if resolved_task != "edit":
        # edit 任務沿用來源影片的長寬比，API 會拒絕另外指定 aspect_ratio
        response_format["aspect_ratio"] = aspect_ratio

    payload = {
        "model": OMNI_MODEL_ID,
        "input": input_parts,
        "response_format": response_format,
        "generation_config": {"video_config": {"task": resolved_task}},
    }
    if previous_interaction_id:
        payload["previous_interaction_id"] = previous_interaction_id.strip()

    url = f"{GEMINI_BASE_URL}/interactions"
    logger.info(f"[BG] OmniFlash task={resolved_task} → POST {url}")
    interaction = make_request(url, method="POST", headers=headers, json_data=payload, timeout=max_wait)

    # --- 若非同步完成，輪詢 interaction 狀態 ---
    interaction_id = interaction.get("id", "")
    elapsed = 0
    while interaction.get("status") not in ("completed", "failed") and elapsed < max_wait:
        time.sleep(poll_interval)
        elapsed += poll_interval
        interaction = make_request(f"{url}/{interaction_id}", method="GET", headers=headers)
        logger.info(f"[BG] OmniFlash polling... {elapsed}s / {max_wait}s")

    if interaction.get("status") == "failed":
        raise RuntimeError(f"Omni Flash generation failed: {interaction}")

    video_item = _extract_model_video(interaction)
    if not video_item:
        raise RuntimeError(f"Omni Flash: no video in response: {interaction}")

    # --- 取得影片位元組（base64 直接解碼 / uri 需輪詢 Files API 後下載） ---
    if video_item.get("data"):
        video_bytes = base64.b64decode(video_item["data"])
    else:
        video_uri = video_item.get("uri")
        if not video_uri:
            raise RuntimeError(f"Omni Flash: video item has neither data nor uri: {video_item}")
        _wait_file_active(video_uri, headers, poll_interval, max_wait)
        logger.info("[BG] OmniFlash downloading video...")
        video_bytes = download_file(video_uri, headers=headers)

    # --- 存檔 ---
    import folder_paths
    out_dir = folder_paths.get_output_directory()
    ts = int(time.time())
    filename = f"sc_parallel_omniflash_{ts}.mp4"
    filepath = os.path.join(out_dir, filename)
    with open(filepath, "wb") as f:
        f.write(video_bytes)
    logger.info(f"[BG] OmniFlash saved: {filepath}")

    # --- 解碼幀 ---
    tensor = video_file_to_tensor(filepath)
    return (tensor, filepath, interaction_id)


# ═══════════════════════════════════════════════════════════════════
# Node 1: Omni Flash Submit
# ═══════════════════════════════════════════════════════════════════

class StudioCoreParallelOmniFlashSubmit:
    """
    StudioCore Parallel - Gemini API - Omni Flash - Submit
    瞬間發出影片生成／對話式編輯請求，在背景線程輪詢並下載。
    回傳 job_id 供 Collect 節點使用。
    """

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("NaN")

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "api_key": ("STRING", {
                    "default": "", "multiline": False,
                    "tooltip": "Gemini API 金鑰（AI Studio 取得，Omni Flash 目前為 Preview）",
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
                    "tooltip": "auto：依是否提供 video_path/image 自動判斷（有影片→edit，有圖片→image_to_video，皆無→text_to_video）",
                }),
                "aspect_ratio": (["16:9", "9:16"], {"default": "16:9"}),
            },
            "optional": {
                "video_path": ("STRING", {
                    "default": "", "multiline": False,
                    "tooltip": "要編輯的來源影片路徑（本機檔案，如另一個 Collect 節點輸出的 video_path）。上限約 3 秒素材",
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
    CATEGORY = "StudioCore Parallel/Gemini API"
    DESCRIPTION = "[STEP 1] 立刻發出 Gemini Omni Flash 影片生成／編輯請求，背景平行執行，回傳 job_id"

    def submit(self, api_key, prompt, task, aspect_ratio,
               video_path="", image=None, previous_interaction_id="",
               poll_interval=10, max_wait=600):
        if not api_key.strip():
            raise ValueError("請提供 Gemini API Key！")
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
            _bg_omniflash,
            api_key, prompt, aspect_ratio, task,
            video_path or None, image_b64,
            previous_interaction_id.strip() or None,
            poll_interval, max_wait,
        )
        logger.info(f"[OmniFlash Submit] job_id={job_id}  task={task}  prompt={prompt[:60]}...")
        return (job_id,)


# ═══════════════════════════════════════════════════════════════════
# Node 2: Omni Flash Collect
# ═══════════════════════════════════════════════════════════════════

class StudioCoreParallelOmniFlashCollect:
    """
    StudioCore Parallel - Gemini API - Omni Flash - Collect
    等待 Omni Flash Submit 任務完成，輸出影片幀 (IMAGE)、路徑 (STRING)，
    以及 interaction_id（可接回下一個 Submit 節點做多輪編輯）。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "job_id": ("STRING", {
                    "default": "", "multiline": False,
                    "tooltip": "來自 Omni Flash Submit 的 job_id",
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
    CATEGORY = "StudioCore Parallel/Gemini API"
    DESCRIPTION = "[STEP 2] 等待並取回 Omni Flash 影片，輸出全部影片幀(IMAGE) + 儲存路徑 + interaction_id"

    def collect(self, job_id, collect_timeout=700):
        if not job_id.strip():
            raise ValueError("job_id 為空！請確認已連接 Omni Flash Submit 節點的輸出。")
        tensor, filepath, interaction_id = _registry.collect(job_id.strip(), timeout=collect_timeout)
        logger.info(f"[OmniFlash Collect] job_id={job_id} done → {filepath} (interaction_id={interaction_id})")
        return (tensor, filepath, interaction_id)


# ═══════════════════════════════════════════════════════════════════
# Node Mappings
# ═══════════════════════════════════════════════════════════════════

NODE_CLASS_MAPPINGS = {
    "SC_Parallel_OmniFlash_Submit":  StudioCoreParallelOmniFlashSubmit,
    "SC_Parallel_OmniFlash_Collect": StudioCoreParallelOmniFlashCollect,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "SC_Parallel_OmniFlash_Submit":  "SC Parallel - Gemini - Omni Flash - Submit 🚀",
    "SC_Parallel_OmniFlash_Collect": "SC Parallel - Gemini - Omni Flash - Collect 🎞️",
}
