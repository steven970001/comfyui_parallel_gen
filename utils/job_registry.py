"""
StudioCore Parallel - Job Registry
全域單例，管理所有非同步 API 任務的 Future 物件。

使用 ThreadPoolExecutor 讓所有 API 請求真正平行運行於背景線程，
Submit 節點呼叫 submit() 瞬間回傳 job_id，
Collect 節點呼叫 collect() 阻塞至任務完成並取回結果。
"""

import concurrent.futures
import logging
import threading
import uuid

logger = logging.getLogger("StudioCoreParallel")


class JobRegistry:
    """
    執行緒安全的全域 Job 管理器 (Singleton)。
    所有 Submit/Collect 節點共用同一個 ThreadPoolExecutor。
    """
    _instance = None
    _init_lock = threading.Lock()

    def __new__(cls):
        with cls._init_lock:
            if cls._instance is None:
                inst = super().__new__(cls)
                # 最多同時 32 個背景 API 請求
                inst._executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=32,
                    thread_name_prefix="StudioCoreParallel",
                )
                inst._jobs: dict[str, concurrent.futures.Future] = {}
                inst._jobs_lock = threading.Lock()
                cls._instance = inst
                logger.info("[StudioCoreParallel] JobRegistry initialized (max_workers=32)")
        return cls._instance

    def submit(self, fn, *args, **kwargs) -> str:
        """
        將 fn(*args, **kwargs) 提交至線程池執行。
        立刻回傳 job_id（8 位 hex），不等待執行完成。
        """
        job_id = uuid.uuid4().hex[:8].upper()
        future = self._executor.submit(fn, *args, **kwargs)

        with self._jobs_lock:
            self._jobs[job_id] = future

        logger.info(f"[StudioCoreParallel] Job submitted: {job_id} | Active jobs: {len(self._jobs)}")
        return job_id

    def collect(self, job_id: str, timeout: float = 1800):
        """
        阻塞直到 job_id 對應的任務完成，回傳結果。
        完成後自動從 registry 清除該 job。
        若 job_id 不存在則拋出 ValueError。
        """
        with self._jobs_lock:
            future = self._jobs.get(job_id)

        if future is None:
            raise ValueError(
                f"[StudioCoreParallel] Job ID '{job_id}' not found. "
                "Make sure you connected the correct Submit node's job_id output."
            )

        logger.info(f"[StudioCoreParallel] Waiting for job: {job_id}")
        try:
            result = future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            raise TimeoutError(
                f"[StudioCoreParallel] Job '{job_id}' timed out after {timeout}s."
            )
        except Exception as e:
            # 讓錯誤繼續往上拋，讓 ComfyUI 顯示
            raise

        # 取回後清理
        with self._jobs_lock:
            self._jobs.pop(job_id, None)

        logger.info(f"[StudioCoreParallel] Job collected: {job_id}")
        return result

    def status(self) -> dict:
        """回傳目前所有 job 的狀態（供 debug 使用）。"""
        with self._jobs_lock:
            return {
                jid: "done" if f.done() else ("running" if f.running() else "pending")
                for jid, f in self._jobs.items()
            }


# 模組層級的單例（import 時即建立）
_registry = JobRegistry()
