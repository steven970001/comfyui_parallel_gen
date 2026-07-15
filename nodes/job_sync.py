"""
StudioCore Parallel - Job Sync (同步閘)

核心節點：強制 ComfyUI 先執行完所有 Submit 節點，再開始任何 Collect 節點。

原理：
  ComfyUI 按拓撲順序執行節點。若 Submit → Collect 是獨立的兩條鏈，
  拓撲排序可能把它們排成 Submit1→Collect1→Submit2→Collect2（循序）。
  
  插入 Job Sync 後，所有 Submit 的輸出匯聚至 Sync，Sync 的輸出再分散到各 Collect，
  形成「所有 Submit 必須先完成 → Sync → 所有 Collect 才能開始」的依賴關係。
  
  由於 Submit 是瞬間回傳（背景線程已啟動），等到第一個 Collect 開始等待時，
  所有 API 請求都已經在背景同時跑了 → 真正的平行化。

使用方式：
  [Submit A] → job_id_1 ──┐
  [Submit B] → job_id_2 ──┼──→ [Job Sync] ──→ out_1 → [Collect A] → IMAGE
  [Submit C] → job_id_3 ──┘              ──→ out_2 → [Collect B] → IMAGE
                                          ──→ out_3 → [Collect C] → IMAGE

  最多同時支援 8 組 job（可擴充）。
"""

import logging
import time

logger = logging.getLogger("StudioCoreParallel")

# 支援的最大並行 slot 數
MAX_SLOTS = 8


class SCParallelJobSync:
    """
    SC Parallel - Job Sync (同步閘)
    
    將多個 Submit 節點的 job_id 匯聚後原封不動輸出。
    本身不做任何運算，純粹建立依賴邊，
    強制 ComfyUI 在所有 Submit 完成後才開始執行 Collect。
    """

    @classmethod
    def INPUT_TYPES(cls):
        required = {
            "job_id_1": ("STRING", {
                "default": "",
                "multiline": False,
                "tooltip": "來自第 1 個 Submit 節點的 job_id",
            }),
        }
        optional = {}
        for i in range(2, MAX_SLOTS + 1):
            optional[f"job_id_{i}"] = ("STRING", {
                "default": "",
                "multiline": False,
                "tooltip": f"來自第 {i} 個 Submit 節點的 job_id（選填）",
            })
        return {"required": required, "optional": optional}

    # 固定 8 個輸出 slot
    RETURN_TYPES = tuple(["STRING"] * MAX_SLOTS)
    RETURN_NAMES = tuple([f"job_id_{i}" for i in range(1, MAX_SLOTS + 1)])
    FUNCTION = "sync"
    CATEGORY = "StudioCore Parallel/Utils"
    DESCRIPTION = (
        "🔗 同步閘：將所有 Submit 節點的 job_id 匯聚後直通輸出。\n"
        "用途是強制 ComfyUI 先執行完全部 Submit，再開始任何 Collect，\n"
        "達成真正的 API 平行呼叫。"
    )

    def sync(self, job_id_1="", **kwargs):
        # 收集所有 job_id
        ids = [job_id_1]
        for i in range(2, MAX_SLOTS + 1):
            ids.append(kwargs.get(f"job_id_{i}", ""))

        active = [jid for jid in ids if jid.strip()]
        logger.info(
            f"[Job Sync] Passing through {len(active)} active job(s): "
            + ", ".join(active)
        )

        return tuple(ids)


NODE_CLASS_MAPPINGS = {
    "SC_Parallel_JobSync": SCParallelJobSync,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "SC_Parallel_JobSync": "SC Parallel - Job Sync (同步閘) 🔗",
}
