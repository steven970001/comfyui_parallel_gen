"""
StudioCore Parallel - Azure Foundry - GPT Image 1.5 (Submit / Collect)

節點對：
  [Generate Submit]  → job_id (STRING)
  [Generate Collect] → image  (IMAGE)
  [Edit Submit]      → job_id (STRING)
  [Edit Collect]     → image  (IMAGE)

Submit 節點瞬間回傳，所有 API 請求在背景線程平行執行。
Collect 節點等待對應任務完成後輸出結果。
"""

import logging
import os
import time
import threading
from collections import defaultdict
from urllib.parse import urlparse

from ..utils.image_utils import (
    tensor_to_pil, pil_to_tensor,
    pil_to_base64, base64_to_pil, pil_to_bytes,
)
from ..utils.http_utils import make_request, make_multipart_request
from ..utils.job_registry import JobRegistry

logger = logging.getLogger("StudioCoreParallel")

_registry = JobRegistry()

AZURE_API_VERSION_GENERATE = "2024-02-01"
AZURE_API_VERSION_EDIT    = "2025-04-01-preview"

# 用來限制同一個 Azure API Endpoint 同時發送的請求數（避免 429）
# 改用 dict，如果是不同的 endpoint 就能真正平行，相同的 endpoint 就乖乖排隊
_azure_semaphores = defaultdict(lambda: threading.Semaphore(1))


def _base_url(endpoint_url: str) -> str:
    """
    從 endpoint_url 中只保留 scheme + host（自動去除多餘的 path / query string）。
    允許使用者貼入完整的 API URL 也能正常運作。
    例：
      https://xxx.azure.com/openai/deployments/gpt-image-1.5/images/generations?api-version=2024-02-01
      → https://xxx.azure.com
    """
    parsed = urlparse(endpoint_url.strip())
    # 若沒有 scheme，嘗試補上 https://
    if not parsed.scheme:
        parsed = urlparse("https://" + endpoint_url.strip())
    return f"{parsed.scheme}://{parsed.netloc}"


# ═══════════════════════════════════════════════════════════════════
# 背景執行函式（由 ThreadPoolExecutor 執行，回傳 IMAGE tensor）
# ═══════════════════════════════════════════════════════════════════

def _bg_generate(api_key, endpoint_url, deployment_name, api_version, payload):
    """Azure GPT-Image-2 Generate：在背景線程完成 API 呼叫並回傳 IMAGE tensor。"""
    base = _base_url(endpoint_url)
    deployment_name = deployment_name.strip()
    url = (
        f"{base}/openai/deployments/{deployment_name}"
        f"/images/generations?api-version={api_version}"
    )
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key.strip()}",
    }

    logger.info(f"[BG] Azure Generate → waiting for semaphore... (URL: {url})")
    with _azure_semaphores[base]:
        logger.info(f"[BG] Azure Generate → starting request...")
        result = make_request(url, method="POST", headers=headers, json_data=payload)

    if "data" not in result or not result["data"]:
        raise RuntimeError(f"Azure Generate: no data in response: {result}")

    b64 = result["data"][0].get("b64_json")
    if not b64:
        raise RuntimeError(f"Azure Generate: missing b64_json: {result['data'][0]}")

    pil_img = base64_to_pil(b64)
    return pil_to_tensor(pil_img)


def _bg_edit(api_key, url, fields, image_bytes, mask_bytes):
    """Azure GPT-Image-2 Edit：在背景線程完成 multipart 上傳並回傳 IMAGE tensor。"""
    headers = {"Authorization": f"Bearer {api_key.strip()}"}

    files = {"image": ("image.png", image_bytes, "image/png")}
    if mask_bytes is not None:
        files["mask"] = ("mask.png", mask_bytes, "image/png")

    # 擷取 base url 作為 semaphore key
    base = _base_url(url)
    logger.info(f"[BG] Azure Edit → waiting for semaphore... (URL: {url})")
    with _azure_semaphores[base]:
        logger.info(f"[BG] Azure Edit → starting request...")
        result = make_multipart_request(url, fields=fields, files=files, headers=headers)

    if "data" not in result or not result["data"]:
        raise RuntimeError(f"Azure Edit: no data in response: {result}")

    b64 = result["data"][0].get("b64_json")
    if not b64:
        raise RuntimeError(f"Azure Edit: missing b64_json: {result['data'][0]}")

    pil_img = base64_to_pil(b64)
    return pil_to_tensor(pil_img)


# ═══════════════════════════════════════════════════════════════════
# Node 1a: Generate Submit
# ═══════════════════════════════════════════════════════════════════

class StudioCoreParallelAzure15GenSubmit:
    """
    StudioCore Parallel - Azure Foundry - GPT Image 1.5 - Generate Submit
    瞬間發出生成請求並回傳 job_id，不等待 API 完成。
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
                    "tooltip": "Azure API 金鑰 (Bearer Token)",
                }),
                "endpoint_url": ("STRING", {
                    "default": "https://steven2-liao-studio-core.cognitiveservices.azure.com",
                    "multiline": False,
                    "tooltip": "Azure 端點 URL",
                }),
                "prompt": ("STRING", {
                    "default": "A breathtaking cinematic landscape",
                    "multiline": True,
                    "tooltip": "圖片生成提示詞",
                }),
                "size": (["1024x1024", "1024x1536", "1536x1024", "auto"], {"default": "1024x1024"}),
                "quality": (["low", "medium", "high", "auto"], {"default": "medium"}),
                "output_format": (["png", "jpg", "webp"], {"default": "png"}),
                "output_compression": ("INT", {"default": 100, "min": 0, "max": 100, "step": 1}),
                "n": ("INT", {"default": 1, "min": 1, "max": 4, "step": 1}),
            },
            "optional": {
                "deployment_name": ("STRING", {"default": "gpt-image-1.5", "multiline": False}),
                "api_version": ("STRING", {
                    "default": AZURE_API_VERSION_GENERATE,
                    "multiline": False,
                    "tooltip": "API 版本（生成用 2024-02-01）",
                }),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("job_id",)
    FUNCTION = "submit"
    CATEGORY = "StudioCore Parallel/Azure Foundry"
    DESCRIPTION = "[STEP 1] 立刻發出 Azure GPT-Image-2 生成請求，背景平行執行，回傳 job_id 給 Collect 節點"

    def submit(self, api_key, endpoint_url, prompt, size, quality, output_format,
               output_compression, n, deployment_name="gpt-image-1.5",
               api_version=AZURE_API_VERSION_GENERATE):
        if not api_key.strip():
            raise ValueError("請提供 Azure API Key！")

        payload = {
            "prompt": prompt, "size": size, "quality": quality,
            "output_format": output_format, "output_compression": output_compression, "n": n,
        }

        job_id = _registry.submit(
            _bg_generate,
            api_key, endpoint_url, deployment_name, api_version, payload,
        )
        logger.info(f"[Azure Generate Submit] job_id={job_id}  prompt={prompt[:60]}...")
        return (job_id,)


# ═══════════════════════════════════════════════════════════════════
# Node 1b: Generate Collect
# ═══════════════════════════════════════════════════════════════════

class StudioCoreParallelAzure15GenCollect:
    """
    StudioCore Parallel - Azure Foundry - GPT Image 1.5 - Generate Collect
    等待 Submit 節點的任務完成，輸出 IMAGE。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "job_id": ("STRING", {
                    "default": "", "multiline": False,
                    "tooltip": "來自 Generate Submit 節點的 job_id",
                }),
            },
            "optional": {
                "collect_timeout": ("INT", {
                    "default": 900, "min": 30, "max": 3600, "step": 30,
                    "tooltip": "等待上限（秒）",
                }),
            },
        }

    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("image",)
    FUNCTION = "collect"
    CATEGORY = "StudioCore Parallel/Azure Foundry"
    DESCRIPTION = "[STEP 2] 等待並取回 Azure GPT-Image-2 生成結果，輸出 IMAGE"

    def collect(self, job_id, collect_timeout=900):
        if not job_id.strip():
            raise ValueError("job_id 為空，請確認已正確連接 Submit 節點的輸出！")

        # 強制最低 900 秒，避免讀取到舊工作流中存檔的 300 秒
        collect_timeout = max(collect_timeout, 900)
        
        tensor = _registry.collect(job_id.strip(), timeout=collect_timeout)
        logger.info(f"[Azure Generate Collect] job_id={job_id} done")
        return (tensor,)


# ═══════════════════════════════════════════════════════════════════
# Node 2a: Edit Submit
# ═══════════════════════════════════════════════════════════════════

class StudioCoreParallelAzure15EditSubmit:
    """
    StudioCore Parallel - Azure Foundry - GPT Image 1.5 - Edit Submit
    瞬間發出圖片編輯請求（含可選遮罩），背景平行執行，回傳 job_id。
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
                    "tooltip": "Azure API 金鑰 (Bearer Token)",
                }),
                "endpoint_url": ("STRING", {
                    "default": "https://steven2-liao-studio-core.cognitiveservices.azure.com",
                    "multiline": False,
                }),
                "image": ("IMAGE", {"tooltip": "要編輯的原始圖片"}),
                "prompt": ("STRING", {
                    "default": "Make this black and white",
                    "multiline": True,
                }),
                "size": (["1024x1024", "1024x1536", "1536x1024", "auto"], {"default": "1024x1024"}),
                "quality": (["low", "medium", "high", "auto"], {"default": "medium"}),
                "n": ("INT", {"default": 1, "min": 1, "max": 4, "step": 1}),
            },
            "optional": {
                "mask": ("IMAGE", {"tooltip": "遮罩圖片（選填）"}),
                "deployment_name": ("STRING", {"default": "gpt-image-1.5", "multiline": False}),
                "api_version": ("STRING", {
                    "default": AZURE_API_VERSION_EDIT,
                    "multiline": False,
                    "tooltip": "API 版本（編輯用 2025-04-01-preview）",
                }),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("job_id",)
    FUNCTION = "submit"
    CATEGORY = "StudioCore Parallel/Azure Foundry"
    DESCRIPTION = "[STEP 1] 立刻發出 Azure GPT-Image-2 編輯請求，背景平行執行，回傳 job_id"

    def submit(self, api_key, endpoint_url, image, prompt, size, quality, n,
               mask=None, deployment_name="gpt-image-1.5",
               api_version=AZURE_API_VERSION_EDIT):
        if not api_key.strip():
            raise ValueError("請提供 Azure API Key！")

        base = _base_url(endpoint_url)
        deployment_name = deployment_name.strip()
        url = (
            f"{base}/openai/deployments/{deployment_name}"
            f"/images/edits?api-version={api_version}"
        )
        fields = {"prompt": prompt, "size": size, "quality": quality, "n": str(n)}

        # 在 submit 這裡就把 tensor 轉成 bytes（ComfyUI 主線程，安全）
        pil_img = tensor_to_pil(image)
        image_bytes = pil_to_bytes(pil_img, format="PNG")
        mask_bytes = pil_to_bytes(tensor_to_pil(mask), format="PNG") if mask is not None else None

        job_id = _registry.submit(
            _bg_edit,
            api_key, url, fields, image_bytes, mask_bytes,
        )
        logger.info(f"[Azure Edit Submit] job_id={job_id}  prompt={prompt[:60]}...")
        return (job_id,)


# ═══════════════════════════════════════════════════════════════════
# Node 2b: Edit Collect
# ═══════════════════════════════════════════════════════════════════

class StudioCoreParallelAzure15EditCollect:
    """
    StudioCore Parallel - Azure Foundry - GPT Image 1.5 - Edit Collect
    等待 Edit Submit 任務完成，輸出 IMAGE。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "job_id": ("STRING", {
                    "default": "", "multiline": False,
                    "tooltip": "來自 Edit Submit 節點的 job_id",
                }),
            },
            "optional": {
                "collect_timeout": ("INT", {
                    "default": 900, "min": 30, "max": 3600, "step": 30,
                }),
            },
        }

    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("image",)
    FUNCTION = "collect"
    CATEGORY = "StudioCore Parallel/Azure Foundry"
    DESCRIPTION = "[STEP 2] 等待並取回 Azure GPT-Image-2 編輯結果，輸出 IMAGE"

    def collect(self, job_id, collect_timeout=900):
        if not job_id.strip():
            raise ValueError("job_id 為空，請確認已連接 Edit Submit 節點！")
            
        # 強制最低 900 秒，避免讀取到舊工作流中存檔的 300 秒
        collect_timeout = max(collect_timeout, 900)
        
        tensor = _registry.collect(job_id.strip(), timeout=collect_timeout)
        logger.info(f"[Azure Edit Collect] job_id={job_id} done")
        return (tensor,)


# ═══════════════════════════════════════════════════════════════════
# Node Mappings
# ═══════════════════════════════════════════════════════════════════

NODE_CLASS_MAPPINGS = {
    "SC_Parallel_Azure15_GenSubmit":   StudioCoreParallelAzure15GenSubmit,
    "SC_Parallel_Azure15_GenCollect":  StudioCoreParallelAzure15GenCollect,
    "SC_Parallel_Azure15_EditSubmit":  StudioCoreParallelAzure15EditSubmit,
    "SC_Parallel_Azure15_EditCollect": StudioCoreParallelAzure15EditCollect,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "SC_Parallel_Azure15_GenSubmit":   "SC Parallel - Azure - GPT Image 1.5 - Generate Submit 🚀",
    "SC_Parallel_Azure15_GenCollect":  "SC Parallel - Azure - GPT Image 1.5 - Generate Collect 🖼️",
    "SC_Parallel_Azure15_EditSubmit":  "SC Parallel - Azure - GPT Image 1.5 - Edit Submit 🚀",
    "SC_Parallel_Azure15_EditCollect": "SC Parallel - Azure - GPT Image 1.5 - Edit Collect ✏️",
}
