# StudioCore API Parallel Gen

ComfyUI 自訂節點套件：把多家雲端 AI 生成服務（Azure OpenAI Foundry、Google Gemini API、
Google Vertex AI）包裝成「**Submit / Collect**」節點對，讓多個雲端 API 請求可以**真正平行執行**，
不被 ComfyUI 預設的序列式節點執行卡住。

## 設計理念：Submit / Collect

每個雲端服務都拆成兩顆節點：

```
[Submit] --job_id--> [Collect] --> IMAGE / VIDEO
```

- **Submit**：填好參數後立刻回傳 `job_id`，實際 API 請求（含輪詢、下載）在背景執行緒執行，
  不卡住 ComfyUI workflow。
- **Collect**：接上 `job_id`，等待該任務完成後輸出結果（IMAGE tensor / 影片路徑）。

把多個 Submit 節點排在同一張圖前面，ComfyUI 依拓樸序列執行時每個都瞬間返回，
所有 API 請求會在背景執行緒真正同時進行；再由各自的 Collect 節點各自等待、各自取回結果。

若要確保「全部 Submit 都送出後才開始等待任何一個 Collect」，可以搭配
**`SC Parallel - Job Sync (同步閘)`** 節點：把所有 Submit 的 `job_id` 接進去，
它的輸出再接到各個 Collect，強制 ComfyUI 的執行順序先跑完所有 Submit。

底層由 `utils/job_registry.py` 的全域 `JobRegistry`（單例、`ThreadPoolExecutor(max_workers=32)`）
統一管理所有背景任務。

---

## 節點總覽

### Google Gemini API（AI Studio，單一 API Key 認證）

| 節點 | 用途 |
|---|---|
| `SC Parallel - Gemini - Veo 3.1 Lite - Submit/Collect` | Veo 3.1 Lite 文字/圖片生影片（720p/1080p） |
| `SC Parallel - Gemini - Veo 3.1 Fast - Submit/Collect` | Veo 3.1 Fast 文字/圖片生影片（720p/1080p/4K） |
| `SC Parallel - Gemini - Omni Flash - Submit/Collect` | **Omni Flash**：文字生影片、image-to-video、**影片對話式編輯**，三合一節點 |

### Google Vertex AI（Service Account JSON 金鑰認證）

| 節點 | 用途 |
|---|---|
| `SC Parallel - Vertex - Omni Flash - Submit/Collect` | 與上面 Omni Flash 功能相同，走企業 GCP 專案 / IAM 權控 |

> Omni Flash 節點的完整介紹（輸入欄位、認證設定步驟、常見錯誤排查、模型限制、
> 跨機器搬移注意事項）見 [`OMNI_FLASH_README.md`](./OMNI_FLASH_README.md)。

### Azure OpenAI Foundry

| 節點 | 用途 |
|---|---|
| `SC Parallel - Azure - GPT Image 2 - Generate/Edit Submit/Collect` | Azure Foundry GPT-Image-2 文生圖 / 圖片編輯 |
| `SC Parallel - Azure - GPT Image 1.5 - Generate/Edit Submit/Collect` | Azure Foundry GPT-Image-1.5 文生圖 / 圖片編輯 |

### 工具節點

| 節點 | 用途 |
|---|---|
| `SC Parallel - Job Sync (同步閘) 🔗` | 匯集多個 Submit 節點的 `job_id`，強制平行送出後才進入 Collect 階段 |

---

## 安裝

1. 把整個資料夾放進 ComfyUI 的 `custom_nodes/` 底下。
2. 安裝依賴（ComfyUI portable 版通常已內建，若缺少才需要手動裝）：
   ```
   pip install -r requirements.txt
   ```
3. 重新啟動 ComfyUI，節點會出現在 `StudioCore Parallel/*` 分類底下。

## 認證方式一覽

| 服務 | 認證方式 | 取得方式 |
|---|---|---|
| Gemini API (AI Studio) | 單一 API Key 字串 | [Google AI Studio](https://ai.google.dev/) |
| Vertex AI | Service Account JSON 金鑰檔路徑 | GCP Console → IAM 與管理 → 服務帳戶 → 金鑰 |
| Azure OpenAI Foundry | API Key（Bearer Token）+ Endpoint URL | Azure Portal → 你的 Foundry 資源 |

⚠️ 所有金鑰／Token 都是節點的 STRING 輸入欄位，**會被存進你儲存的 workflow JSON 檔案裡**。
分享 workflow 檔案前請記得清空這些欄位，避免金鑰外洩。Service Account JSON 金鑰檔本身
也不應該被加入版本控制。

## 授權與注意事項

本套件僅為各家雲端 API 的呼叫封裝，實際生成內容需遵循各服務商（Google、Azure/OpenAI）
自己的服務條款、內容政策與計費規則。使用前請自行確認帳號額度與合規要求。
