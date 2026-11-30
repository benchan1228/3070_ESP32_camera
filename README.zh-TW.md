# Sentinel — ESP32-S3 智能門口攝影機、AI 伺服器與共享監控面板

[English](README.md) | **繁體中文** | [简体中文](README.zh-CN.md)

Sentinel 是一套用於家居門口的無線監控系統。有人經過時，ESP32-S3 攝影機會拍照及錄音，經 Cloudflare 的 HTTPS 入口上傳至後端。後端以 FastAPI 接收資料，使用 YOLOv8n 和 Qwen2.5-VL 分析事件。家人可在瀏覽器或 Android 應用程式查看結果，也可加裝 2.8 吋觸控螢幕，在區域網絡內查看即時畫面。

[目錄結構](#目錄結構) · [主要功能](#主要功能) · [硬件與環境需求](#硬件與環境需求) · [系統架構](#系統架構) · [啟動步驟](#啟動步驟) · [日常使用](#日常使用)

## 目錄結構

| 路徑 | 內容 |
| --- | --- |
| [`firmware/camera/`](firmware/camera/) | **門口攝影機主韌體**，使用 Arduino-ESP32。PIR 喚醒攝影機後，`OV3660` 連拍 5 張 640 × 480 照片，將原始影格轉為 JPEG，同時以 `INMP441` 錄音 5 秒。支援經 Cloudflare 上傳、30 秒間歇聲光警報及雙向 `I2S` 對講。等候對講的閒置時間為 90 秒。詳見[共享監控面板設定](firmware/camera/SHARED-DASHBOARD.md)及[音訊接線與設定](firmware/camera/AUDIO-SETUP.md)。 |
| [`firmware/camera/lan_preview/`](firmware/camera/lan_preview/) | 另一款模組化攝影機韌體。支援最高 1920 × 1080 拍攝、供 LCD 使用的區域網絡 MJPEG 預覽，以及選用的裝置端人臉識別（`V2` 上傳協定）。 |
| [`firmware/lcd_viewer/`](firmware/lcd_viewer/) | 選用的 **Waveshare ESP32-S3-Touch-LCD-2.8 V2** 觸控顯示器韌體。以 `LVGL 8.3.10` 顯示區域網絡上的 MJPEG 影像。 |
| [`server/`](server/) | FastAPI 上傳服務與監控面板（`main.py`）、`YOLOv8n`、`Qwen2.5-VL-7B` 與 LoRA 分析程序（`worker.py`）、判斷一致性檢查（`behavior_safety.py`）、`YuNet` 與 `SFace` 家人識別（`server_faces.py`）、雙向對講（`intercom_api.py`）、Firebase 推送及自動化測試（`run_tests.py`）。詳見 [AutoDL 啟動指南](server/AUTODL-STARTUP.md)。 |
| [`android/`](android/) | Android 應用程式原始碼，包含共享監控面板及通知服務。 |
| [`android/apk/Sentinel-Monitor-1.6.3.apk`](android/apk/Sentinel-Monitor-1.6.3.apk) | 可在 Android 手機安裝的應用程式，提供共享監控面板、遙距停止警報、語音對講和 Firebase 通知整合。 |
| [`cloudflare/`](cloudflare/) | Cloudflare Worker 原始碼，負責將 HTTPS 和 WebSocket 請求轉送至連接監控面板的隧道。 |
| [`docs/architecture/`](docs/architecture/) | 中英雙語互動 HTML 及 SVG 架構圖，涵蓋整體系統、即時預覽、拍攝及事件分析。 |
| [`tests/`](tests/) | 跨 C++ 和 Python 的測試，檢查韌體傳送的資料欄位與伺服器的預期是否一致（`test_firmware_contract.py`）。 |

## 主要功能

- **感應移動後拍攝及錄音。** 被動紅外線感應器（PIR）喚醒處於深度睡眠的攝影機。攝影機連拍 5 張照片，同時以 `INMP441` 錄下約 4 至 5 秒的 16 kHz 單聲道音訊。[主韌體](firmware/camera/)將 `OV3660` 的 640 × 480 原始影格轉為 JPEG，[區域網絡預覽韌體](firmware/camera/lan_preview/)則支援最高 1920 × 1080。光線感應器控制白色 LED 補光。每次 HTTPS 上傳均保留事件及影格編號，方便將同一事件的證據放在一起查看。
- **區域網絡即時預覽。** 使用預覽韌體時，LCD 直接從攝影機接收 320 × 240 MJPEG 影像。預覽連線須經驗證，並可續期。PIR 觸發拍攝時會暫停預覽，優先記錄事件。
- **觸控設定。** Wi-Fi 與攝影機配對資料可分別設定，並儲存在非揮發性記憶體（NVS）。螢幕可顯示連線狀態和經網絡校時的 UTC+8 時鐘，亦可透過 USB 序列埠設定。
- **共享或多帳戶監控面板。** 瀏覽器與 Android 應用程式均可使用。預設的共享模式（`SHARED_DASHBOARD=1`）免登入，方便家人查看門口動態。多帳戶模式（`SHARED_DASHBOARD=0`）則區分管理員和檢視者，依攝影機歸屬控制存取權限。面板可查看歷史事件及連拍錄音、遙距停止警報和雙向對講。
- **兩種事件分析模式。** CPU 模式將證據交由人工覆核。GPU 模式先用 `YOLOv8n` 偵測人物，再由經 LoRA 微調的 `Qwen2.5-VL-7B` 綜合多張照片判斷事件。[一致性檢查](server/behavior_safety.py)會核對判斷依據所引用的影格編號及文字描述。若有矛盾，系統會使用未裁切原圖重試一次；仍未能釐清的事件會送交人工覆核。攝影機收到 `suspicious` 結果時，會啟動最長 30 秒的間歇聲光警報。
- **家人識別與危險事件優先。** [伺服器](server/server_faces.py)可用 `YuNet` 與 `SFace` 比對已登記家人的臉孔，亦支援攝影機端識別及 `V2` 上傳。啟用家人豁免後，認出的家人到訪會留在歷史紀錄中，並可免除誤報。確認有暴力（`violence`）或持刀（`knife_held`）時，即使認出家人，仍會發出警報。

## 硬件與環境需求

攝影機和 LCD 各自使用一塊開發板，透過 Wi-Fi 通訊。下列 GPIO 編號分別對應各自的開發板。燒錄前請核對實際板型、影像感應器、記憶體容量與接線，再選擇相符的腳位及快閃記憶體設定。

| 組件 | 硬件或環境需求 |
| --- | --- |
| 攝影機主控 | 配備 PSRAM 的 ESP32-S3，採用 **ESP32-S3-EYE 腳位配置**。Arduino 設定選用 OPI PSRAM，攝影機需搭配相容的影像感應器。韌體只在偵測到 OV5640 時啟用該感應器專用的待機控制。 |
| 攝影機快閃記憶體 | 預覽版本預設 **4 MB**，其中 3 MB 作應用程式分區。裝置端識別版本預設 **8 MB**，其中 6 MB 作應用程式分區，另設 `face_store`。亦支援 16 MB 設定。請按實際容量選擇，4 MB 版本只支援預覽及拍攝。 |
| 攝影機周邊 | PIR 感應器、類比光線感應器、白色補光燈、紅色警報燈、蜂鳴器、**INMP441** 麥克風，以及連接揚聲器的 **MAX98357** 放大器。外接負載須使用合適的電源及驅動電路，並與開發板共地。 |
| LCD 顯示器 | **Waveshare ESP32-S3-Touch-LCD-2.8 V2**，配備 2.8 吋 ST7789 螢幕、CST3530 電容式觸控、**16 MB 快閃記憶體及 8 MB PSRAM**。240 × 320 面板橫向顯示為 **320 × 240**。V1 採用另一款觸控晶片。[官方開發板說明](https://docs.waveshare.com/ESP32-S3-Touch-LCD-2.8) |
| 網絡 | 2.4 GHz Wi-Fi。攝影機與 LCD 須能在區域網絡內直接連線。攝影機上傳時亦須能連上 **HTTPS** 伺服器，並取得網絡時間以驗證 TLS 憑證。 |
| 網頁服務及 CPU 分析 | 開發參考版本為 Python **3.12**。背景分析程序需要 Linux 或 WSL。Windows 可獨立執行網頁及接收上傳的服務。請預留空間儲存照片、音訊及 SQLite 資料庫。 |
| 選用的 AI 伺服器 | Linux、相容的 NVIDIA CUDA 與 PyTorch 環境、足以執行所選 Qwen 模型的顯示記憶體，以及已下載的 Qwen、LoRA 和 YOLO 權重。模型權重與 GPU 軟件環境須另行準備。 |
| 韌體開發工具 | Arduino CLI 或 IDE，搭配 **Arduino-ESP32 3.3.12**。LCD 使用指定版本 **LVGL 8.3.10** 及 RGB565 色彩格式。LCD 的 PowerShell 建置指令亦需要 Python，且須能從 PATH 找到原生 `g++`。 |

<details>
<summary>查看 GPIO 腳位對照表</summary>

| 攝影機功能 | GPIO 或設定 |
| --- | --- |
| 攝影機 D0–D7 | `11, 9, 8, 10, 12, 18, 17, 16` |
| XCLK / SCCB SDA / SCCB SCL | `15`（20 MHz）/ `4` / `5` |
| VSYNC / HREF / PCLK | `6` / `7` / `13`，PWDN 與重設均為 `-1` |
| PIR / 光線感應器 ADC | `1` / `2`，光線門檻值須按實際感應器校準 |
| 白色補光燈 / 紅色警報燈 / 蜂鳴器 | `21` / `48` / `47`，高電位啟動 |
| INMP441 BCLK / WS / DIN | `39` / `40` / `41`，I2S0、3.3 V、左聲道 |
| MAX98357 BCLK / WS / DOUT | `14` / `38` / `42`，使用獨立的 I2S1 時鐘 |

| LCD 功能 | GPIO 或設定 |
| --- | --- |
| 螢幕 MOSI / SCLK / CS / DC / 重設 | `45` / `40` / `42` / `41` / `39`，FSPI 40 MHz |
| 背光 | `5`，PWM 控制 |
| 觸控 SDA / SCL / 重設 / 中斷 | `1` / `3` / `2` / `4`，I2C 位址 `0x58` |
| BOOT / 電池供電保持 | `0` / `7` |

腳位定義可參閱[攝影機腳位](firmware/camera/lan_preview/main/camera_pins.h)、[攝影機設定](firmware/camera/lan_preview/main/project_settings.h)及 [LCD 開發板驅動](firmware/lcd_viewer/src/board/board_port.cpp)。兩塊板上各自使用相同編號的 GPIO，彼此透過 Wi-Fi 通訊。

</details>

## 系統架構

下圖展示攝影機、LCD 顯示器、伺服器及瀏覽器之間的資料流，涵蓋即時預覽、事件拍攝、分析及警報回傳。

[互動架構圖（簡體中文）](docs/architecture/system-zh.html) · [原尺寸 SVG（簡體中文）](docs/architecture/system-zh.svg)

[![ESP32 監控系統架構圖](docs/architecture/system-zh.svg)](docs/architecture/system-zh.svg)

[LCD 顯示器](firmware/lcd_viewer/README.md)先透過攝影機的連接埠 80 驗證配對，再從連接埠 81 直接接收 MJPEG。兩條連線均在受信任的區域網絡內使用 HTTP 及配對權杖，即時影像直接由攝影機送往 LCD。攝影機同時只接受一個預覽連線，每次授權有效期為 30 秒，LCD 每 10 秒續期一次。

PIR 觸發時，拍攝優先於預覽。[區域網絡預覽韌體](firmware/camera/lan_preview/README.md)會將最多 5 張全高清 JPEG 複製到獨立緩衝區，錄音約 4 秒，並使用專屬裝置憑證經 HTTPS 上傳。拍攝及裝置端識別（如有啟用）完成後，只要原有連線仍然有效，LCD 即可恢復預覽。裝置端識別版本將人臉範本保存在攝影機，由 V2 上傳識別資料。上傳確認表示證據已儲存，分析結果則由背景程序另行產生。

[伺服器](server/main.py)儲存多媒體檔案及 SQLite 狀態，按事件及影格編號組合照片。收集時限預設為 30 秒，到期時相片仍未齊全的事件會送交人工覆核。獨立的[分析程序](server/worker.py)在 CPU 模式下將完整事件排入人工覆核，在 GPU 模式下執行 YOLO、Qwen 分析及後續的警報判斷。家人警報豁免預設關閉。分析失敗或結果不明確時均須覆核。在多帳戶模式下，面板依裝置歸屬控制存取權限。攝影機定期向伺服器查詢結果，收到 `suspicious` 才會啟動警報。查詢逾時表示尚未取得判斷。

點選上圖可放大。下載專案後，可用瀏覽器開啟互動 HTML，縮放、搜尋及查看相關原始碼。架構圖預設為淺色，可自行切換主題和顯示樣式。

## 啟動步驟

建議依序**啟動伺服器及設定帳戶 → 啟動分析程序 → 設定攝影機及燒錄韌體 → 配對 LCD → 使用監控面板**。尚未連接硬件時，可先在電腦上試用網頁介面。

### 1. 取得專案

```bash
git clone https://github.com/benchan1228/3070_ESP32_camera.git
cd 3070_ESP32_camera
```

除另有說明，以下指令均從專案根目錄執行。本機憑證、影音檔案、資料庫、SDK、模型權重及編譯後的韌體須另行準備。[主攝影機韌體](firmware/camera/SHARED-DASHBOARD.md)使用的 AutoDL GPU 及 Cloudflare Quick Tunnel 部署方式見 [AutoDL 啟動指南](server/AUTODL-STARTUP.md)。

### 2. 啟動網頁服務與 CPU 覆核程序

[`server/main.py`](server/main.py)預設啟用**共享監控面板**（`SHARED_DASHBOARD=1`），開啟 `/` 即可直接使用。如需多帳戶登入及按裝置歸屬分配權限，可在執行 `bootstrap` 和 `uvicorn` 之前設定 `SHARED_DASHBOARD=0`。

以下範例示範多帳戶登入。完整的本機流程需要在 **Linux 或 WSL 中執行網頁服務與分析程序**，兩者使用同一份專案、同一個 Python 環境及相同的 `CAMERA_DATA_DIR` 絕對路徑。使用 WSL 時，建議將專案及虛擬環境放在 Linux 檔案系統內。

在第一個終端機執行：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r server/requirements-web.txt
export CAMERA_DATA_DIR="$PWD/server/ai-data"
export AUTH_ALLOW_HTTP=1
export AI_RUNTIME_MODE=cpu_review
# 以下設定啟用多帳戶登入及管理頁面。使用共享模式時可省略。
export SHARED_DASHBOARD=0
.venv/bin/python server/manage_users.py bootstrap
.venv/bin/python -m uvicorn main:app --app-dir server --host 127.0.0.1 --port 8000
```

在**相同專案根目錄**開啟第二個終端機：

```bash
export CAMERA_DATA_DIR="$PWD/server/ai-data"
.venv/bin/python server/worker.py --cpu-review
```

多帳戶模式可開啟[本機登入頁面](http://127.0.0.1:8000/login)。CPU 模式會保留證據，讓使用者作出判斷。`AI_RUNTIME_MODE` 只控制網頁健康檢查回應顯示的模式，實際執行的分析模式由 `--cpu-review` 選定。網頁服務和分析程序均須啟動，佇列中的完整事件才會獲處理。

`AUTH_ALLOW_HTTP=1` 供上述本機測試使用。讓實體攝影機連線時，請在網頁服務前方配置 HTTPS 反向代理，使用攝影機信任的憑證，並確認攝影機所在網絡可連上該網址。重新啟動網頁服務前，請取消 `AUTH_ALLOW_HTTP` 設定。`127.0.0.1` 只指向目前使用的裝置。

反向代理須保留對外的 `Host` 標頭，並傳送 `X-Forwarded-Proto: https`。請設定 Uvicorn 只信任來自該代理位址的轉送標頭，以便瀏覽器操作通過同源檢查。

<details>
<summary>使用 Windows PowerShell 啟動網頁及上傳接收服務</summary>

```powershell
python -m venv .venv
$projectPython = '.\.venv\Scripts\python.exe'
& $projectPython -m pip install -r server/requirements-web.txt
$env:CAMERA_DATA_DIR = Join-Path $PWD 'server/ai-data'
$env:AUTH_ALLOW_HTTP = '1'
& $projectPython server/manage_users.py bootstrap
& $projectPython -m uvicorn main:app --app-dir server --host 127.0.0.1 --port 8000
```

分析程序使用 Unix 的 `fcntl` 模組。需要處理事件時，請依照上述 Linux 或 WSL 步驟執行兩個服務，並確認兩者使用同一個資料目錄。

</details>

### 3. 建立帳戶及登記攝影機

以下步驟適用於多帳戶模式。

1. 帳戶資料庫為空時，`bootstrap` 會建立管理員帳戶，並將初始登入資料寫入 **`$CAMERA_DATA_DIR/auth/initial-admin.txt`**。請在本機私下開啟。
2. 登入後到 **Account**（`/account`）更改密碼，再移除初始憑證檔案。再次執行 `bootstrap` 時會保留現有帳戶。
3. 在 **Admin**（`/admin`）建立檢視者帳戶，輸入攝影機的完整裝置 ID，並將攝影機指派給該帳戶。
4. 將指派時顯示的裝置權杖存入攝影機的本機設定。每次指派或重新指派都會產生新權杖。該檢視者可在面板查看攝影機事件及管理家庭成員。

### 4. 設定攝影機及準備韌體

主攝影機的設定見[共享監控面板韌體指南](firmware/camera/SHARED-DASHBOARD.md)。以下步驟適用於支援區域網絡預覽的韌體版本。

以下範例使用 **Windows PowerShell**。請先安裝指定版本的 ESP32 核心，並確定 PATH 可找到 `arduino-cli`。首次使用時建立本機設定：

```powershell
if (-not (Test-Path 'firmware/camera/lan_preview/main/project_local.h')) {
    Copy-Item 'firmware/camera/lan_preview/main/project_local.example.h' 'firmware/camera/lan_preview/main/project_local.h'
}
```

編輯已設為由 Git 忽略的 `project_local.h`：

| 設定項目 | 內容 |
| --- | --- |
| `PROJECT_WIFI_SSID`、`PROJECT_WIFI_PASSWORD` | 攝影機使用的 2.4 GHz Wi-Fi 名稱及密碼。 |
| `PROJECT_DEVICE_ID`、`PROJECT_DEVICE_TOKEN` | 已登記的完整裝置 ID，以及指派時取得的上傳權杖。 |
| `PROJECT_UPLOAD_URL` | 例如 `https://your-server.example/api/device/upload`。兩種韌體均使用 `/api/device/upload` 結尾，包括支援 V2 的識別版本。 |
| `PROJECT_PREVIEW_TOKEN` | 獨立產生的隨機配對權杖，長度為 24 至 128 個可用於網址的 ASCII 字元，例如 32 個隨機十六進位字元。LCD 須填寫相同權杖。 |
| `PROJECT_DEEP_SLEEP` | 如需隨時開啟區域網絡預覽，請設為 `0`。 |

按開發板實際的快閃記憶體容量，選擇**其中一種**建置方式：

```powershell
# 區域網絡預覽與事件拍攝，預設為 4 MB 版本
python firmware/camera/lan_preview/tools/build_arduino.py --cli arduino-cli --flash-size 4

# 裝置端識別、本機人臉範本及 V2 上傳，需要至少 8 MB
python firmware/camera/lan_preview/tools/prepare_face_models.py
python firmware/camera/lan_preview/tools/build_arduino.py --cli arduino-cli --identity --flash-size 8
```

如 CLI 使用獨立的 SDK 設定，請加入 `--config-file <your-arduino-cli.yaml>`。Windows 建置路徑應避免使用 `+` 字元。準備模型的指令會下載指定版本的公開檔案。使用裝置端人臉登記時，須先初始化 `face_store`。自動格式化預設關閉，初次配置儲存空間時請留意原有人臉範本。

建置結果位於 `firmware/camera/lan_preview/build-camera_preview/output/` 或 `firmware/camera/lan_preview/build-camera_identity/output/`。核對板型、序列埠及分區後，再依開發板的上傳程序燒錄。寫入完整出廠映像可能覆蓋已儲存的資料。詳見[區域網絡預覽韌體指南](firmware/camera/lan_preview/README.md)。

### 5. 準備及配對 LCD

在 PowerShell 安裝指定版本的相依套件並建置：

```powershell
python firmware/lcd_viewer/prepare_dependencies.py
& ./firmware/lcd_viewer/build.ps1 -ArduinoCli arduino-cli
```

亦可在 Arduino IDE 開啟 `firmware/lcd_viewer/lcd_viewer.ino`，並保留旁邊的 `src/` 目錄。將 `firmware` 設為 Sketchbook，使用已準備好的 LVGL 程式庫並選擇 **ESP32S3 Dev Module / 16 MB flash / OPI PSRAM / 16M Flash (3MB APP/9.9MB FATFS) / USB CDC On Boot Enabled**。有關燒錄及保留 NVS 設定的步驟，請參閱 [LCD 指南](firmware/lcd_viewer/README.md)。

燒錄後，在 LCD 上完成以下設定：

1. 開啟 **Setup → Wi-Fi**，選擇或輸入網絡，然後按 **Save & restart**。完成 Wi-Fi 設定後即可查看連線資訊及時鐘。
2. 開啟 **Setup → Camera**，輸入攝影機的**區域網絡主機名稱或 IPv4 位址**及 `PROJECT_PREVIEW_TOKEN`。在 **Advanced** 中將控制連接埠設為 **80**，串流連接埠設為 **81**，然後按 **Save & restart**。
3. 每個頁面只儲存該頁的設定。兩組設定均完成，且 LCD 能連上攝影機時，即可預覽。LCD 使用攝影機的區域網絡位址及配對權杖。對外的伺服器網址及上傳權杖用於事件上傳。

亦可參考 [setup.example.json](firmware/lcd_viewer/setup.example.json)，透過 **115200 baud** 的 USB 序列埠傳送單行 JSON 物件，以換行符結束。USB 設定會取代整份設定，觸控螢幕則可分別更新 Wi-Fi 或攝影機配對資料。

<details>
<summary>選用 GPU 分析程序</summary>

請先準備可運作的 Linux CUDA、PyTorch 和 Qwen 環境，並安裝相容的 Transformers 及 `qwen-vl-utils`。確認已安裝 `server/requirements-web.txt` 所列的套件，再安裝 `server/requirements-worker.txt` 的額外套件，並保留相容的 Torch 版本。模型及 GPU 環境須另行配置。

先停止 CPU 覆核程序。進入 GPU 環境後，使用與網頁服務相同的資料目錄絕對路徑，並指定已下載模型的位置：

```bash
export CAMERA_DATA_DIR="$PWD/server/ai-data"
export QWEN_MODEL_PATH="/path/to/Qwen2.5-VL-7B-Instruct"
export QWEN_LORA_PATH="/path/to/lora-adapter"
export YOLO_MODEL_PATH="/path/to/yolov8n.pt"
python server/worker.py
```

LoRA 目錄須包含 `adapter_config.json` 及 `adapter_model.safetensors`。上述指令會從本機載入權重。每個資料目錄只執行一個分析程序。如需讓網頁健康檢查顯示 GPU 模式，可在網頁服務的環境中設定 `AI_RUNTIME_MODE=gpu_required`。分析模式取決於所啟動的分析程序。

</details>

## 日常使用

| 用途 | 操作 |
| --- | --- |
| 查看即時影像 | 在 LCD 按 **Start preview** 或短按 **BOOT**。每次預覽為 60 秒，按 **Continue 60s** 可由當刻重新倒數。按 **Close** 或再按一次 **BOOT** 即可停止。 |
| 查看預覽暫停原因 | PIR 拍攝、人臉登記或裝置端識別可能暫停影像。畫面超過 1 秒未取得新影格時，會顯示影像已過期。攝影機完成工作後，只要連線仍有效就可恢復預覽。 |
| 拍攝事件 | 攝影機開機後，等候 PIR 預熱約 30 秒，再走入感應範圍。即使 LCD 沒有開啟預覽，攝影機仍可拍攝、上傳並查詢判斷結果。 |
| 查看及覆核事件 | 開啟 `/`。如使用多帳戶模式，請以獲指派該攝影機的帳戶登入。檢視照片及錄音後，可按 **Keep** 填寫描述並保留事件、按 **Dismiss** 刪除該覆核項目保留的照片，或按 **Retry** 將符合條件的完整事件重新排入佇列。CPU 模式的事件均須人工覆核。 |
| 登記家人 | 在 `/members` 輸入名字並按 **Add member**，再選擇 1 至 5 張同一人的清晰 JPEG、PNG 或 WebP 照片，確認儲存即可。可用正面和略有角度的照片。伺服器會從接納的照片建立人臉範本。若另外採用裝置端登記，須使用已指派、在線並支援識別的攝影機，由一人面對鏡頭，在 120 秒內取得 3 個相符樣本，等候裝置確認完成登記。 |
| 使用音訊及對講 | 在面板播放事件錄音。使用對講時，瀏覽器會將麥克風收音傳到攝影機的揚聲器。請允許使用麥克風、透過安全的瀏覽器連線開啟面板，並確認攝影機可接聽。 |
| 查看時間及喚醒背光 | LCD 經 SNTP 校時後顯示 UTC+8。已儲存 Wi-Fi 設定時，如沒有預覽且不在設定頁面，背光會在喚醒或重設計時後 30 秒熄滅。按 **BOOT** 可喚醒螢幕，Wi-Fi 會保持連線。 |

請將 Wi-Fi 密碼、配對及上傳權杖、初始管理員登入資料、SQLite 資料庫、私人照片、錄音及本機人臉範本保存在 Git 以外。手機推送另需設定 Firebase 專案及登記用戶端，基本監控功能可獨立使用。

[English](README.md) | **繁體中文** | [简体中文](README.zh-CN.md)
