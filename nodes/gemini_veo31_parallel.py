"""
StudioCore Parallel - Gemini API - Veo 3.1 (Submit / Collect)

節點對（Lite 版）：
  [Veo 3.1 Lite Submit]  → job_id (STRING)
  [Veo 3.1 Lite Collect] → images (IMAGE), video_path (STRING)

節點對（Fast 版）：
  [Veo 3.1 Fast Submit]  → job_id (STRING)
  [Veo 3.1 Fast Collect] → images (IMAGE), video_path (STRING)

Submit 節點瞬間回傳，所有影片生成請求在背景線程平行執行（含輪詢）。
Collect 節點等待影片生成完成後輸出所有影片幀（IMAGE tensor）供 Video Combine 使用。
"""

import logging
import os
import time

from ..utils.image_utils import (
    tensor_to_pil, pil_to_base64, video_file_to_tensor,
)
from ..utils.http_utils import make_request, download_file
from ..utils.job_registry import JobRegistry

logger = logging.getLogger("StudioCoreParallel")

_registry = JobRegistry()

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


# ═══════════════════════════════════════════════════════════════════
# 背景執行函式（整個流程：送請求 → 輪詢 → 下載 → 轉 tensor）
# ═══════════════════════════════════════════════════════════════════

def _bg_veo31(
    api_key: str,
    model_id: str,
    prompt: str,
    aspect_ratio: str,
    resolution: str,
    duration_seconds: int,
    seed: int,
    poll_interval: int,
    max_wait: int,
    image_b64: str | None,     # 已在主線程轉好的 base64（或 None）
):
    """
    完整的 Veo 3.1 生成流程，在背景線程中執行：
    1. 發送 predictLongRunning 請求
    2. 輪詢 operation 狀態
    3. 下載影片
    4. 解碼幀 → IMAGE tensor
    回傳 (tensor, filepath) tuple。
    """
    url = f"{GEMINI_BASE_URL}/models/{model_id}:predictLongRunning"
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key.strip(),
    }

    instance = {"prompt": prompt}
    if image_b64:
        instance["image"] = {
            "bytesBase64Encoded": image_b64,
            "mimeType": "image/png",
        }

    parameters = {
        "aspectRatio": aspect_ratio,
        "resolution": resolution,
        "durationSeconds": duration_seconds,
    }
    if seed >= 0:
        parameters["seed"] = seed

    payload = {"instances": [instance], "parameters": parameters}

    logger.info(f"[BG] Veo3.1 {model_id} → POST {url}")
    result = make_request(url, method="POST", headers=headers, json_data=payload)

    operation_name = result.get("name")
    if not operation_name:
        raise RuntimeError(f"Veo3.1: no operation name in response: {result}")

    # --- 輪詢 ---
    poll_url = f"{GEMINI_BASE_URL}/{operation_name}"
    poll_headers = {"x-goog-api-key": api_key.strip()}
    elapsed = 0

    while elapsed < max_wait:
        time.sleep(poll_interval)
        elapsed += poll_interval

        status = make_request(poll_url, method="GET", headers=poll_headers)
        if status.get("done", False):
            logger.info(f"[BG] Veo3.1 done in {elapsed}s  op={operation_name}")

            samples = (
                status.get("response", {})
                      .get("generateVideoResponse", {})
                      .get("generatedSamples", [])
            )
            if not samples:
                raise RuntimeError(f"Veo3.1: done but no samples: {status}")

            video_uri = samples[0].get("video", {}).get("uri")
            if not video_uri:
                raise RuntimeError(f"Veo3.1: no video URI: {samples[0]}")

            # --- 下載 ---
            logger.info(f"[BG] Veo3.1 downloading video...")
            video_bytes = download_file(video_uri, headers=poll_headers)

            # --- 存檔 ---
            import folder_paths
            out_dir = folder_paths.get_output_directory()
            ts = int(time.time())
            variant = "lite" if "lite" in model_id else "fast"
            filename = f"sc_parallel_veo31_{variant}_{ts}.mp4"
            filepath = os.path.join(out_dir, filename)
            with open(filepath, "wb") as f:
                f.write(video_bytes)
            logger.info(f"[BG] Veo3.1 saved: {filepath}")

            # --- 解碼幀 ---
            tensor = video_file_to_tensor(filepath)
            return (tensor, filepath)

        logger.info(f"[BG] Veo3.1 polling... {elapsed}s / {max_wait}s")

    raise TimeoutError(
        f"Veo3.1 timed out after {max_wait}s. Try increasing max_wait."
    )


# ═══════════════════════════════════════════════════════════════════
# Node 1a: Veo 3.1 Lite Submit
# ═══════════════════════════════════════════════════════════════════

class StudioCoreParallelVeo31LiteSubmit:
    """
    StudioCore Parallel - Gemini API - Veo 3.1 Lite - Submit
    瞬間發出影片生成請求（720p / 1080p），在背景線程輪詢並下載。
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
                    "tooltip": "Gemini API 金鑰",
                }),
                "prompt": ("STRING", {
                    "default": "A cinematic drone shot over a mountain lake at sunrise",
                    "multiline": True,
                }),
                "aspect_ratio": (["16:9", "9:16"], {"default": "16:9"}),
                "resolution": (["720p", "1080p"], {
                    "default": "720p",
                    "tooltip": "Lite 版不支援 4K",
                }),
                "duration_seconds": ([4, 6, 8], {"default": 8}),
            },
            "optional": {
                "image": ("IMAGE", {"tooltip": "Image-to-Video（選填）"}),
                "seed": ("INT", {"default": -1, "min": -1, "max": 2147483647, "step": 1}),
                "poll_interval": ("INT", {"default": 10, "min": 5, "max": 60, "step": 5}),
                "max_wait": ("INT", {"default": 600, "min": 60, "max": 1800, "step": 60}),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("job_id",)
    FUNCTION = "submit"
    CATEGORY = "StudioCore Parallel/Gemini API"
    DESCRIPTION = "[STEP 1] 立刻發出 Veo 3.1 Lite 影片生成請求，背景平行執行，回傳 job_id"

    def submit(self, api_key, prompt, aspect_ratio, resolution, duration_seconds,
               image=None, seed=-1, poll_interval=10, max_wait=600):
        if not api_key.strip():
            raise ValueError("請提供 Gemini API Key！")

        # 在主線程轉換 image tensor（ComfyUI 主線程環境，torch 安全）
        image_b64 = None
        if image is not None:
            from PIL import Image as PILImage
            pil_img = tensor_to_pil(image)
            image_b64 = pil_to_base64(pil_img, format="PNG")

        job_id = _registry.submit(
            _bg_veo31,
            api_key, "veo-3.1-lite-generate-preview",
            prompt, aspect_ratio, resolution, duration_seconds,
            seed, poll_interval, max_wait, image_b64,
        )
        logger.info(f"[Veo3.1 Lite Submit] job_id={job_id}  prompt={prompt[:60]}...")
        return (job_id,)


# ═══════════════════════════════════════════════════════════════════
# Node 1b: Veo 3.1 Lite Collect
# ═══════════════════════════════════════════════════════════════════

class StudioCoreParallelVeo31LiteCollect:
    """
    StudioCore Parallel - Gemini API - Veo 3.1 Lite - Collect
    等待 Veo 3.1 Lite Submit 任務完成，輸出影片幀 (IMAGE) 與路徑 (STRING)。
    IMAGE 輸出可直接連接 Video Combine (VHS) 節點。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "job_id": ("STRING", {
                    "default": "", "multiline": False,
                    "tooltip": "來自 Veo 3.1 Lite Submit 的 job_id",
                }),
            },
            "optional": {
                "collect_timeout": ("INT", {
                    "default": 700, "min": 60, "max": 1800, "step": 60,
                    "tooltip": "等待上限（秒），應 >= Submit 節點的 max_wait",
                }),
            },
        }

    RETURN_TYPES = ("IMAGE", "STRING")
    RETURN_NAMES = ("images", "video_path")
    OUTPUT_NODE = True
    FUNCTION = "collect"
    CATEGORY = "StudioCore Parallel/Gemini API"
    DESCRIPTION = "[STEP 2] 等待並取回 Veo 3.1 Lite 影片，輸出全部影片幀(IMAGE) + 儲存路徑"

    def collect(self, job_id, collect_timeout=700):
        if not job_id.strip():
            raise ValueError("job_id 為空！請確認已連接 Veo 3.1 Lite Submit 節點的輸出。")
        tensor, filepath = _registry.collect(job_id.strip(), timeout=collect_timeout)
        logger.info(f"[Veo3.1 Lite Collect] job_id={job_id} done → {filepath}")
        return (tensor, filepath)


# ═══════════════════════════════════════════════════════════════════
# Node 2a: Veo 3.1 Fast Submit
# ═══════════════════════════════════════════════════════════════════

class StudioCoreParallelVeo31FastSubmit:
    """
    StudioCore Parallel - Gemini API - Veo 3.1 Fast - Submit
    瞬間發出影片生成請求（720p / 1080p / 4K），在背景線程輪詢並下載。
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
                    "tooltip": "Gemini API 金鑰",
                }),
                "prompt": ("STRING", {
                    "default": "A cinematic drone shot over a mountain lake at sunrise",
                    "multiline": True,
                }),
                "aspect_ratio": (["16:9", "9:16"], {"default": "16:9"}),
                "resolution": (["720p", "1080p", "4k"], {
                    "default": "720p",
                    "tooltip": "Fast 版支援 4K",
                }),
                "duration_seconds": ([4, 6, 8], {"default": 8}),
            },
            "optional": {
                "image": ("IMAGE", {"tooltip": "Image-to-Video（選填）"}),
                "seed": ("INT", {"default": -1, "min": -1, "max": 2147483647, "step": 1}),
                "poll_interval": ("INT", {"default": 10, "min": 5, "max": 60, "step": 5}),
                "max_wait": ("INT", {"default": 600, "min": 60, "max": 1800, "step": 60}),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("job_id",)
    FUNCTION = "submit"
    CATEGORY = "StudioCore Parallel/Gemini API"
    DESCRIPTION = "[STEP 1] 立刻發出 Veo 3.1 Fast 影片生成請求，背景平行執行，回傳 job_id"

    def submit(self, api_key, prompt, aspect_ratio, resolution, duration_seconds,
               image=None, seed=-1, poll_interval=10, max_wait=600):
        if not api_key.strip():
            raise ValueError("請提供 Gemini API Key！")

        image_b64 = None
        if image is not None:
            pil_img = tensor_to_pil(image)
            image_b64 = pil_to_base64(pil_img, format="PNG")

        job_id = _registry.submit(
            _bg_veo31,
            api_key, "veo-3.1-fast-generate-preview",
            prompt, aspect_ratio, resolution, duration_seconds,
            seed, poll_interval, max_wait, image_b64,
        )
        logger.info(f"[Veo3.1 Fast Submit] job_id={job_id}  prompt={prompt[:60]}...")
        return (job_id,)


# ═══════════════════════════════════════════════════════════════════
# Node 2b: Veo 3.1 Fast Collect
# ═══════════════════════════════════════════════════════════════════

class StudioCoreParallelVeo31FastCollect:
    """
    StudioCore Parallel - Gemini API - Veo 3.1 Fast - Collect
    等待 Veo 3.1 Fast Submit 任務完成，輸出影片幀 (IMAGE) 與路徑 (STRING)。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "job_id": ("STRING", {
                    "default": "", "multiline": False,
                    "tooltip": "來自 Veo 3.1 Fast Submit 的 job_id",
                }),
            },
            "optional": {
                "collect_timeout": ("INT", {
                    "default": 700, "min": 60, "max": 1800, "step": 60,
                }),
            },
        }

    RETURN_TYPES = ("IMAGE", "STRING")
    RETURN_NAMES = ("images", "video_path")
    OUTPUT_NODE = True
    FUNCTION = "collect"
    CATEGORY = "StudioCore Parallel/Gemini API"
    DESCRIPTION = "[STEP 2] 等待並取回 Veo 3.1 Fast 影片，輸出全部影片幀(IMAGE) + 儲存路徑"

    def collect(self, job_id, collect_timeout=700):
        if not job_id.strip():
            raise ValueError("job_id 為空！請確認已連接 Veo 3.1 Fast Submit 節點的輸出。")
        tensor, filepath = _registry.collect(job_id.strip(), timeout=collect_timeout)
        logger.info(f"[Veo3.1 Fast Collect] job_id={job_id} done → {filepath}")
        return (tensor, filepath)


# ═══════════════════════════════════════════════════════════════════
# Node Mappings
# ═══════════════════════════════════════════════════════════════════

NODE_CLASS_MAPPINGS = {
    "SC_Parallel_Veo31Lite_Submit":   StudioCoreParallelVeo31LiteSubmit,
    "SC_Parallel_Veo31Lite_Collect":  StudioCoreParallelVeo31LiteCollect,
    "SC_Parallel_Veo31Fast_Submit":   StudioCoreParallelVeo31FastSubmit,
    "SC_Parallel_Veo31Fast_Collect":  StudioCoreParallelVeo31FastCollect,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "SC_Parallel_Veo31Lite_Submit":   "SC Parallel - Gemini - Veo 3.1 Lite - Submit 🚀",
    "SC_Parallel_Veo31Lite_Collect":  "SC Parallel - Gemini - Veo 3.1 Lite - Collect 🎬",
    "SC_Parallel_Veo31Fast_Submit":   "SC Parallel - Gemini - Veo 3.1 Fast - Submit 🚀",
    "SC_Parallel_Veo31Fast_Collect":  "SC Parallel - Gemini - Veo 3.1 Fast - Collect ⚡",
}
