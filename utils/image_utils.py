"""
StudioCore Parallel - 影像工具函式
ComfyUI IMAGE tensor <-> PIL Image <-> base64 的轉換，
以及影片檔案解碼為 IMAGE tensor (N,H,W,C)。
"""

import base64
import io
import logging

import cv2
import numpy as np
from PIL import Image

try:
    import torch
except ImportError:
    torch = None

logger = logging.getLogger("StudioCoreParallel")


def tensor_to_pil(tensor) -> Image.Image:
    """ComfyUI IMAGE tensor (B,H,W,C) → PIL Image（取第一幀）"""
    if torch is not None and hasattr(tensor, "cpu"):
        arr = tensor.cpu().numpy()
    else:
        arr = np.array(tensor)
    if arr.ndim == 4:
        arr = arr[0]
    if arr.dtype in (np.float32, np.float64):
        arr = (arr * 255).clip(0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def pil_to_tensor(image: Image.Image):
    """PIL Image → ComfyUI IMAGE tensor (1,H,W,3)"""
    image = image.convert("RGB")
    arr = np.array(image).astype(np.float32) / 255.0
    if torch is not None:
        return torch.from_numpy(arr).unsqueeze(0)
    return np.expand_dims(arr, 0)


def pil_to_base64(image: Image.Image, format: str = "PNG") -> str:
    buf = io.BytesIO()
    image.save(buf, format=format)
    buf.seek(0)
    return base64.b64encode(buf.read()).decode("utf-8")


def base64_to_pil(b64_string: str) -> Image.Image:
    data = base64.b64decode(b64_string)
    return Image.open(io.BytesIO(data))


def pil_to_bytes(image: Image.Image, format: str = "PNG") -> bytes:
    buf = io.BytesIO()
    image.save(buf, format=format)
    buf.seek(0)
    return buf.read()


def video_file_to_tensor(video_path: str):
    """
    讀取 mp4 等影片檔案，解碼所有幀並回傳 IMAGE tensor (N,H,W,C)。
    直接可銜接 ComfyUI VideoHelperSuite Video Combine 的 images 輸入。
    """
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video file: {video_path}")

    frames = []
    while True:
        ret, frame = cap.read()
        if not ret:
            break
        frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        frames.append(frame.astype(np.float32) / 255.0)

    cap.release()

    if not frames:
        raise RuntimeError(f"No frames decoded from: {video_path}")

    arr = np.stack(frames, axis=0)   # (N, H, W, C)
    if torch is not None:
        return torch.from_numpy(arr)
    return arr
