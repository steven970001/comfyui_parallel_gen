"""
Parallel Gen
雲端 AI 服務的「非同步平行生成」ComfyUI 節點套件。

每個 API 拆成兩個節點：
  [Submit] - 瞬間發出 API 請求（背景執行），回傳 JOB_ID
  [Collect] - 接收 JOB_ID，等待結果完成後輸出 IMAGE/VIDEO

將多個 Submit 節點排在前面，ComfyUI 循序觸發時每個都瞬間返回，
背景線程同時並行執行所有 API 呼叫，
再由各自的 Collect 節點等待並取回結果。
"""

import logging

logger = logging.getLogger("ParallelGen")

from .nodes import (
    azure_gpt_image2,
    azure_gpt_image15,
    gemini_veo31,
    gemini_omniflash,
    gemini_omniflash_vertex,
    job_sync,
)

NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}

_node_modules = [
    azure_gpt_image2,
    azure_gpt_image15,
    gemini_veo31,
    gemini_omniflash,
    gemini_omniflash_vertex,
    job_sync,
]

for module in _node_modules:
    NODE_CLASS_MAPPINGS.update(getattr(module, "NODE_CLASS_MAPPINGS", {}))
    NODE_DISPLAY_NAME_MAPPINGS.update(getattr(module, "NODE_DISPLAY_NAME_MAPPINGS", {}))

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS"]

logger.info(
    f"[Parallel Gen] Loaded {len(NODE_CLASS_MAPPINGS)} nodes: "
    + ", ".join(NODE_CLASS_MAPPINGS.keys())
)
