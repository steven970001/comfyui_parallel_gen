# Gemini Omni Flash 節點使用說明

Google **Gemini Omni Flash**（`gemini-omni-flash-preview`）影片生成／對話式編輯節點。
支援三種輸入：**影片**（編輯來源）、**圖片**（image-to-video）、**文字 prompt**，
可依需求單獨或組合使用。

本套件提供兩種版本，差別只在**認證方式**，功能與參數完全相同：

| 版本 | 節點名稱 | 認證方式 | 適合情境 |
|---|---|---|---|
| AI Studio 版 | `Parallel Gen - Gemini - Omni Flash - Submit/Collect` | 單一 API Key（字串） | 個人測試、快速上手，去 [Google AI Studio](https://ai.google.dev/) 建一把 key 就能用 |
| Vertex AI 版 | `Parallel Gen - Vertex - Omni Flash - Submit/Collect` | GCP Service Account JSON 金鑰 | 走公司 GCP 專案、企業計費/IAM 權控 |

不確定要用哪個 → 先用 **AI Studio 版**，設定最少最快能測試。

---

## 節點架構：Submit / Collect

跟套件其他節點一樣採用「非同步平行」設計：

```
[Submit 節點] --job_id--> [Job Sync（選用，多工作平行時用）] --> [Collect 節點]
```

- **Submit**：填好 API Key/金鑰、prompt、影片/圖片等參數後，會**立刻回傳 `job_id`**，
  實際 API 請求與輪詢在背景執行緒進行，不會卡住 ComfyUI 畫面。
- **Collect**：接上 Submit 的 `job_id`，會**等待該任務完成**後輸出結果：
  - `images`（IMAGE tensor，影片所有幀，可直接接 Video Combine 節點存成影片）
  - `video_path`（STRING，已存到 ComfyUI output 目錄的 mp4 路徑）
  - `interaction_id`（STRING，這輪生成/編輯的 ID，可接回下一個 Submit 節點的
    `previous_interaction_id`，做**連續多輪對話式編輯**，例如先換光線、再加雪、再換背景）

若同時要跑多個 Omni Flash（或跟 Veo3.1／Azure 等其他節點）平行生成，把所有 Submit 節點
接到 `Parallel Gen - Job Sync` 節點，再接到各自的 Collect，可讓所有 API 請求真正同時送出。

---

## 輸入欄位說明

### 必填

| 欄位 | 說明 |
|---|---|
| `api_key`（AI Studio 版）/ `service_account_json`（Vertex 版） | 見下方「認證設定」 |
| `prompt` | 文字描述：純文字生影片時是場景描述；有提供影片/圖片時是編輯指令（例如「把光線調暖、加入緩緩飄雪」） |
| `task` | `auto`（預設，依是否提供 `video_path`/`image` 自動判斷）／`text_to_video`／`image_to_video`／`edit`／`reference_to_video` |
| `aspect_ratio` | `16:9` 或 `9:16`。⚠️ **`task=edit` 時此欄位會被忽略**（編輯任務固定沿用來源影片的長寬比，多送這個參數 API 會直接回錯） |

### 選填

| 欄位 | 說明 |
|---|---|
| `video_path` | 要編輯的來源影片**本機檔案路徑**（例如接另一個 Collect 節點輸出的 `video_path`）。⚠️ 素材長度上限約 **3 秒** |
| `image` | IMAGE tensor，image-to-video 的來源圖片 |
| `previous_interaction_id` | 接上一輪 Collect 輸出的 `interaction_id`，做連續對話式編輯 |
| `poll_interval` / `max_wait` | 背景輪詢間隔／最長等待秒數 |
| `project_id`（Vertex 版限定） | GCP 專案 ID，留空會自動從 `service_account_json` 內讀取 |
| `location`（Vertex 版限定） | Vertex AI 區域，預設 `global` |

---

## 認證設定

### AI Studio 版（`api_key`）

1. 到 [Google AI Studio](https://ai.google.dev/) 建立一把 API Key。
2. 貼到 Submit 節點的 `api_key` 欄位即可。
3. 注意：這把 key 若是在 Cloud Console 建立、且有「API 限制」設定，要確認有勾選
   **Gemini API**（`generativelanguage.googleapis.com`），否則會出現
   `403 API_KEY_SERVICE_BLOCKED`。

### Vertex AI 版（`service_account_json`）

1. Google Cloud Console → IAM 與管理 → 服務帳戶，建立或選一個服務帳戶。
2. 指派角色 **Aiplatform 使用者**（`roles/aiplatform.user`，這個 Console 裡的中文顯示名稱是
   「Aiplatform 使用者」而非「Vertex AI 使用者」，用「Aiplatform」關鍵字搜尋比較好找）。
3. 該服務帳戶 →「金鑰」分頁 → 新增金鑰 → JSON → 下載。
4. 把 JSON 檔路徑貼到 Submit 節點的 `service_account_json` 欄位。
5. `project_id` 可留空，節點會自動從 JSON 檔讀取。

節點內建 access token 快取＋自動刷新（`utils/gcp_auth.py`），效期內不會重複打 token 端點，
長任務輪詢中途過期也會自動換發，不需要手動處理。

⚠️ **JSON 金鑰檔等同帳號密碼**：不要放進 git 版控、不要上傳雲端共用資料夾、不要外流。

---

## 常見錯誤排查

| 錯誤訊息 | 原因 / 解法 |
|---|---|
| `403 API_KEY_SERVICE_BLOCKED` | API Key 的「API 限制」沒有勾選 Gemini API，或 Vertex Express 金鑰未綁定正確服務範圍 |
| `Unsupported model interaction: ...` | `model` 欄位格式錯誤，Vertex 版正確值就是短名稱 `gemini-omni-flash-preview`，不需要加 `google/` 或 `publishers/google/models/` 前綴 |
| `The value 'base64' is not supported for 'response_format.delivery'` | Vertex 版的交付方式參數是 `inline`，不是 AI Studio 版用的 `base64`（節點內已處理，不會再遇到） |
| `Aspect ratio cannot be set in response format for edit task` | `task=edit` 時不能送 `aspect_ratio`（節點內已自動處理，不會再遇到） |
| `job_id 為空` / `not found` | Collect 節點沒有正確接上 Submit 節點的 `job_id` 輸出 |
| 找不到 `service_account_json` / `video_path` 指定的檔案 | 確認路徑是**當前這台電腦**上真實存在的絕對路徑（搬機器後路徑常會失效，需手動更新） |

---

## Omni Flash 模型限制（Google 官方）

- 目前為 **Public Preview**（模型 ID 帶 `-preview`），配額與可用性可能變動。
- 影片編輯（`edit`）的來源素材長度上限約 **3 秒**，且不支援多影片同時輸入。
- EEA / 瑞士 / 英國地區帳號目前**不能編輯已上傳影片**。
- 輸出目前為 720p / 24fps，長度 10 秒，計費約 **$0.10 / 秒**輸出影片。
- 生成影片會帶 Google **SynthID** 浮水印。

---

## 搬移到其他電腦

- 只要**整包搬移** `ComfyUI_windows_portable_260701` 資料夾（含 `python_embeded`），
  節點所需的 `google-auth` 套件已內建在 `python_embeded\Lib\site-packages`，
  新電腦不需要額外 `pip install`。
- `service_account_json` 欄位存的是**絕對路徑字串**，會被存進 workflow JSON。搬到新電腦後
  若路徑不同（磁碟代號、資料夾位置），需要在 Submit 節點手動改成新路徑。
- GCP 端的 IAM 角色、專案設定、Omni Flash 存取權限都綁在「服務帳號」上，跟執行的實體電腦
  無關，金鑰檔案完整帶過去即可，不需要重新設定。
- 新電腦需能連外網存取 `generativelanguage.googleapis.com`（AI Studio 版）或
  `aiplatform.googleapis.com` / `oauth2.googleapis.com`（Vertex 版），公司防火牆需留意。
