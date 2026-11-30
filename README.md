# Sentinel — ESP32-S3 Smart Doorway Camera, AI Server & Shared Dashboard

**English** | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md)

Sentinel is a wireless, motion-triggered home surveillance system combining an ESP32-S3 doorway camera, a FastAPI + YOLOv8n + Qwen2.5-VL backend (with Cloudflare HTTPS ingress), a shared browser/Android dashboard, and an optional 2.8-inch local touchscreen viewer.

[Repository layout](#repository-layout) · [Features](#features) · [Hardware](#hardware-and-requirements) · [Architecture](#architecture) · [Startup](#startup) · [Daily use](#daily-use)

## Repository layout

| Path | Description |
| --- | --- |
| [`firmware/camera/`](firmware/camera/) | **Primary wireless doorway firmware** (Arduino-ESP32): PIR deep sleep, `OV3660` 640 × 480 raw-to-JPEG burst (5 photos) + 5 s `INMP441` audio, HTTPS upload via Cloudflare, 30 s pulsing alarm, and two-way `I2S` intercom (`90 s` idle keep-awake). See [`SHARED-DASHBOARD.md`](firmware/camera/SHARED-DASHBOARD.md) and [`AUDIO-SETUP.md`](firmware/camera/AUDIO-SETUP.md). |
| [`firmware/camera/lan_preview/`](firmware/camera/lan_preview/) | Alternative modular camera firmware profile supporting 1920 × 1080 capture, LAN MJPEG preview for the LCD viewer, and optional on-device face identity (`V2` upload protocol). |
| [`firmware/lcd_viewer/`](firmware/lcd_viewer/) | Optional **Waveshare ESP32-S3-Touch-LCD-2.8 V2** local LAN MJPEG touchscreen viewer (`LVGL 8.3.10`). |
| [`server/`](server/) | FastAPI ingestion & dashboard (`main.py`), `YOLOv8n` + `Qwen2.5-VL-7B` + LoRA worker (`worker.py`), `behavior_safety.py` self-consistency verifier, `YuNet` + `SFace` family recognition (`server_faces.py`), two-way intercom (`intercom_api.py`), Firebase push, and automated server tests (`run_tests.py`). See [`AUTODL-STARTUP.md`](server/AUTODL-STARTUP.md). |
| [`android/`](android/) | Android companion app source, including the shared dashboard and notification services. |
| [`android/apk/Sentinel-Monitor-1.6.3.apk`](android/apk/Sentinel-Monitor-1.6.3.apk) | Android companion app wrapping the shared dashboard, remote alarm silence, intercom, and Firebase notification hooks. |
| [`cloudflare/`](cloudflare/) | Cloudflare Worker source for forwarding HTTPS and WebSocket requests to the dashboard tunnel. |
| [`docs/architecture/`](docs/architecture/) | Interactive bilingual HTML & SVG system, preview, capture, and processing architecture diagrams. |
| [`tests/`](tests/) | Cross-language C++/Python firmware-to-server metadata contract tests (`test_firmware_contract.py`). |

## Features

- **Motion-triggered evidence:** PIR wake from deep sleep captures a five-photo burst (`640 × 480` raw-to-JPEG on `OV3660` in [`firmware/camera/`](firmware/camera/), or up to `1920 × 1080` in [`firmware/camera/lan_preview/`](firmware/camera/lan_preview/)) alongside ~4–5 seconds of 16 kHz mono `INMP441` audio. A light sensor controls white LED dark-scene illumination; uploads retain event and frame identifiers over HTTPS.
- **Local live view (optional LCD profile):** the LCD receives 320 × 240 MJPEG directly from the camera (`firmware/camera/lan_preview/`). Viewing uses an authenticated, renewable session. Event capture has priority and temporarily pauses preview.
- **Touchscreen setup:** independently configure Wi-Fi and camera pairing, save settings in NVS, view connection status and show a UTC+8 network-synchronized clock. USB serial provisioning is also available.
- **Shared & multi-user web dashboard + Android app:** defaults to passwordless **Shared Dashboard mode** (`SHARED_DASHBOARD=1`) for household doorway monitoring, while preserving full administrator/viewer multi-user authentication (`SHARED_DASHBOARD=0`), device ownership, event history, burst recordings, remote alarm silence, and full two-way intercom.
- **Two assessment modes with VLM safety verification:** a CPU worker queues evidence for human review; the GPU worker uses `YOLOv8n` person gating and `Qwen2.5-VL-7B` (LoRA-adapted) for multi-frame event assessment. [`behavior_safety.py`](server/behavior_safety.py) verifies cited frame indices and narrative consistency, retrying once on original uncropped frames before escalating unresolved conflicts to manual review. The camera activates its 30-second pulsing sound/light alarm only on `suspicious` events.
- **Family recognition with danger override:** supports server-side `YuNet` + `SFace` familiar-face matching ([`server_faces.py`](server/server_faces.py)) as well as optional camera-side identity (`V2` uploads). Recognised family visits suppress nuisance alarms while remaining visible in history, whereas confirmed danger (`violence` or `knife_held`) always overrides family exemption.

## Hardware and requirements

The camera and display are **separate boards** connected over Wi-Fi. GPIO numbers below belong to their respective boards. Camera pin mapping and flash profiles are software configurations: confirm the actual board, sensor, memory and wiring before loading firmware.

| Component | Configured hardware / requirement |
| --- | --- |
| Camera controller | ESP32-S3 using the **ESP32-S3-EYE pin map**, with PSRAM; Arduino profiles select OPI PSRAM. A compatible camera sensor is required. OV5640-specific standby is used only when that sensor is detected. |
| Camera flash | Preview profile: default **4 MB** flash / 3 MB application. Identity profile: default **8 MB** / 6 MB application with a dedicated `face_store` partition. A 16 MB profile is available. Select the actual installed capacity; identity is not supported by the 4 MB profile. |
| Camera peripherals | PIR sensor, analog light sensor, white illumination, red alarm indicator, buzzer, **INMP441** microphone and **MAX98357** speaker amplifier. Use suitable power supplies, common ground and drivers for external loads. |
| LCD viewer | **Waveshare ESP32-S3-Touch-LCD-2.8 V2**: 2.8-inch ST7789 display, CST3530 capacitive touch, **16 MB flash + 8 MB PSRAM**. The 240 × 320 panel is used in **320 × 240 landscape**. V1 uses a different touch controller. [Board documentation](https://docs.waveshare.com/ESP32-S3-Touch-LCD-2.8) |
| Network | 2.4 GHz Wi-Fi. Camera and LCD need direct LAN reachability. The camera also needs a reachable **HTTPS** server endpoint and network time for TLS. |
| Web / CPU server | Python **3.12** is the reference development environment. Linux or WSL is required for the worker; Windows can run the web application and ingestion service. Storage must accommodate images, audio and SQLite databases. |
| Optional AI server | Linux, a compatible NVIDIA CUDA/PyTorch environment, enough GPU memory for the configured Qwen model, and local Qwen, LoRA and YOLO weights. Model weights and the GPU stack are not included. |
| Firmware tools | Arduino CLI or IDE with **Arduino-ESP32 3.3.12**; LCD uses pinned **LVGL 8.3.10**, RGB565. The LCD PowerShell builder also needs Python and native `g++` on PATH. |

<details>
<summary>Configured GPIO reference</summary>

| Camera function | GPIO / setting |
| --- | --- |
| Camera D0–D7 | `11, 9, 8, 10, 12, 18, 17, 16` |
| XCLK / SCCB SDA / SCCB SCL | `15` at 20 MHz / `4` / `5` |
| VSYNC / HREF / PCLK | `6` / `7` / `13`; PWDN and reset are `-1` |
| PIR / light ADC | `1` / `2`; calibrate the light threshold for the sensor |
| White light / red alarm / buzzer | `21` / `48` / `47`, active high |
| INMP441 BCLK / WS / DIN | `39` / `40` / `41`; I2S0, 3.3 V, left channel |
| MAX98357 BCLK / WS / DOUT | `14` / `38` / `42`; separate I2S1 clock domain |

| LCD function | GPIO / setting |
| --- | --- |
| Display MOSI / SCLK / CS / DC / reset | `45` / `40` / `42` / `41` / `39`; FSPI 40 MHz |
| Backlight | `5`, PWM |
| Touch SDA / SCL / reset / interrupt | `1` / `3` / `2` / `4`; I2C address `0x58` |
| BOOT / battery power hold | `0` / `7` |

The source references are [camera pins](firmware/camera/lan_preview/main/camera_pins.h), [camera settings](firmware/camera/lan_preview/main/project_settings.h) and [LCD board support](firmware/lcd_viewer/src/board/board_port.cpp). Matching GPIO numbers on the two boards do not imply a wired connection between them.

</details>

## Architecture

The diagram connects the camera, LCD viewer, server and browser in one view, including live preview, event capture, processing and alarm feedback.

[Interactive HTML](docs/architecture/system-en.html) · [Full-size SVG](docs/architecture/system-en.svg)

[![Complete ESP32 monitoring system architecture](docs/architecture/system-en.svg)](docs/architecture/system-en.svg)

The [LCD viewer](firmware/lcd_viewer/README.md) opens an authenticated session on camera port 80 and receives MJPEG directly on port 81. Both use the pairing token over HTTP on a trusted LAN; the server does not relay live video. The camera allows one viewing session with a 30-second lease, renewed by the LCD every 10 seconds.

PIR capture takes priority over preview. The [camera firmware](firmware/camera/lan_preview/README.md) copies up to five FHD JPEGs into owned memory, records approximately four seconds of audio, and uploads evidence over HTTPS using separate device credentials. Preview can resume after capture and any local identity processing if the current session is still valid, without waiting for server assessment. With identity firmware, face templates stay on the camera and V2 uploads include identity metadata. Upload acknowledgement means the evidence was saved, not that assessment has finished.

The [server](server/main.py) persists media and SQLite state, then groups frames by event and frame index. Incomplete events enter manual review when the collection window expires, 30 seconds by default. A separate [worker](server/worker.py) routes complete events to human review in CPU mode or YOLO/Qwen assessment and event policy in GPU mode. Family exemptions are disabled by default; uncertain or failed assessments require review. The dashboard limits access by device ownership. The camera polls for results and alarms only on `suspicious`; a timeout is not a normal verdict.

Click the diagram to enlarge it. After cloning, open the HTML in a browser for zoom, search and source details. It starts in light mode and retains theme and visual-style controls.

## Startup

Start the components in this order: **server and accounts → worker → camera configuration and firmware → LCD pairing → dashboard use**. The browser-only demo can be used before connecting hardware.

### 1. Get the project

```bash
git clone https://github.com/benchan1228/3070_ESP32_camera.git
cd 3070_ESP32_camera
```

Commands below run from the repository root unless stated otherwise. Local credentials, media/databases, SDKs, model weights and generated firmware are not included in the repository. For the AutoDL GPU + Cloudflare Quick Tunnel production deployment used with [`firmware/camera/`](firmware/camera/SHARED-DASHBOARD.md), see [`server/AUTODL-STARTUP.md`](server/AUTODL-STARTUP.md).

### 2. Start the web application and CPU review worker

By default, [`server/main.py`](server/main.py) starts in **Shared Dashboard mode** (`SHARED_DASHBOARD=1`), serving `/` directly without login. To use multi-account login and per-user device ownership instead, export `SHARED_DASHBOARD=0` before running `bootstrap` and `uvicorn`.

For a complete local workflow, run **both processes in Linux or WSL** using the same checkout, Python environment and absolute `CAMERA_DATA_DIR`. With WSL, prefer a checkout and virtual environment inside its Linux filesystem.

Terminal 1:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r server/requirements-web.txt
export CAMERA_DATA_DIR="$PWD/server/ai-data"
export AUTH_ALLOW_HTTP=1
export AI_RUNTIME_MODE=cpu_review
# Optional: set SHARED_DASHBOARD=0 to require multi-user login (/login, /admin)
export SHARED_DASHBOARD=0
.venv/bin/python server/manage_users.py bootstrap
.venv/bin/python -m uvicorn main:app --app-dir server --host 127.0.0.1 --port 8000
```

Terminal 2, from the **same repository root**:

```bash
export CAMERA_DATA_DIR="$PWD/server/ai-data"
.venv/bin/python server/worker.py --cpu-review
```

Open [http://127.0.0.1:8000/login](http://127.0.0.1:8000/login). The CPU worker retains evidence for manual review; it does not perform visual AI inference. `AI_RUNTIME_MODE` labels the web health response; `--cpu-review` selects the actual worker mode. Running the web service alone does not process complete queued events.

`AUTH_ALLOW_HTTP=1` is for this loopback browser demo. For real camera access, put the web application behind an HTTPS reverse proxy with a certificate trusted by the camera, make that endpoint reachable from the camera network, and unset `AUTH_ALLOW_HTTP` before restarting the web process. The camera cannot upload to the loopback HTTP demo URL.

The proxy must preserve the public `Host` and send `X-Forwarded-Proto: https`; configure Uvicorn to trust forwarded headers only from the proxy address. These values are needed for the browser's same-origin authentication checks.

<details>
<summary>Windows PowerShell: web interface and ingestion only</summary>

```powershell
python -m venv .venv
$projectPython = '.\.venv\Scripts\python.exe'
& $projectPython -m pip install -r server/requirements-web.txt
$env:CAMERA_DATA_DIR = Join-Path $PWD 'server/ai-data'
$env:AUTH_ALLOW_HTTP = '1'
& $projectPython server/manage_users.py bootstrap
& $projectPython -m uvicorn main:app --app-dir server --host 127.0.0.1 --port 8000
```

The worker uses the Unix `fcntl` module. For event processing, use the Linux/WSL setup above for both services; do not accidentally create separate data directories for the web application and worker.

</details>

### 3. Create users and register the camera

1. On an empty account database, `bootstrap` creates the administrator and writes initial credentials to **`$CAMERA_DATA_DIR/auth/initial-admin.txt`**. Read that file privately; it is not a repository file.
2. Sign in, open **Account** (`/account`), change the password, then remove the initial credential file. Re-running `bootstrap` does not reset an existing account.
3. In **Admin** (`/admin`), create a viewer account, register the exact camera device ID and assign the camera to that viewer.
4. Save the device token shown at assignment into the camera's local configuration. Assignment/reassignment rotates this token. Use the viewer account for that camera's dashboard and member management.

### 4. Configure and prepare the camera

For the primary doorway camera, follow the [shared dashboard firmware guide](firmware/camera/SHARED-DASHBOARD.md). The steps below configure the optional LAN preview firmware.

The following firmware examples use **Windows PowerShell**, an installed `arduino-cli` on PATH and the pinned ESP32 core. Preserve an existing local configuration:

```powershell
if (-not (Test-Path 'firmware/camera/lan_preview/main/project_local.h')) {
    Copy-Item 'firmware/camera/lan_preview/main/project_local.example.h' 'firmware/camera/lan_preview/main/project_local.h'
}
```

Edit the ignored `project_local.h`:

| Setting | Value to provide |
| --- | --- |
| `PROJECT_WIFI_SSID`, `PROJECT_WIFI_PASSWORD` | Camera's 2.4 GHz network credentials |
| `PROJECT_DEVICE_ID`, `PROJECT_DEVICE_TOKEN` | Exact registered device ID and assigned upload token |
| `PROJECT_UPLOAD_URL` | `https://your-server.example/api/device/upload`; retain this suffix for both profiles, including identity/V2 |
| `PROJECT_PREVIEW_TOKEN` | An independent random token of 24–128 ASCII URL-safe characters; a 32-character random hexadecimal token is compatible. Use the same token on the LCD. |
| `PROJECT_DEEP_SLEEP` | Keep `0` for on-demand LAN preview |

Choose **one** build profile that matches the board's actual capacity:

```powershell
# Preview and event capture; default 4 MB profile
python firmware/camera/lan_preview/tools/build_arduino.py --cli arduino-cli --flash-size 4

# Alternative: identity, local face templates and V2 uploads; at least 8 MB flash
python firmware/camera/lan_preview/tools/prepare_face_models.py
python firmware/camera/lan_preview/tools/build_arduino.py --cli arduino-cli --identity --flash-size 8
```

Supply `--config-file <your-arduino-cli.yaml>` if the CLI uses a separate installed SDK configuration. On Windows, use a simple build path without `+` characters. The model preparation command downloads pinned public inputs. Identity enrollment also needs an initialized `face_store`; automatic formatting is disabled, so first-time storage provisioning must be handled deliberately without erasing existing templates.

Build outputs are in `firmware/camera/lan_preview/build-camera_preview/output/` or `firmware/camera/lan_preview/build-camera_identity/output/`. These commands build firmware only. Use a board-appropriate upload procedure after confirming the board, port and partition layout; do not assume a merged factory image preserves saved data. See the [camera guide](firmware/camera/lan_preview/README.md).

### 5. Prepare and pair the LCD

Prepare the pinned LCD dependency and build from PowerShell:

```powershell
python firmware/lcd_viewer/prepare_dependencies.py
& ./firmware/lcd_viewer/build.ps1 -ArduinoCli arduino-cli
```

Alternatively, open `firmware/lcd_viewer/lcd_viewer.ino` in Arduino IDE with its adjacent `src/` directory. Use `firmware` as the sketchbook, the prepared LVGL library, and **ESP32S3 Dev Module / 16 MB flash / OPI PSRAM / 16M Flash (3MB APP/9.9MB FATFS) / USB CDC On Boot Enabled**. See the [LCD guide](firmware/lcd_viewer/README.md) for the board-specific upload procedure and NVS preservation.

After installing the correct firmware:

1. On the LCD, open **Setup → Wi-Fi**, select or enter the network, then **Save & restart**. Wi-Fi alone enables connection information and the clock.
2. Open **Setup → Camera**, enter the camera's **LAN hostname or IPv4 address** and `PROJECT_PREVIEW_TOKEN`. In Advanced, use control port **80** and stream port **81**, then **Save & restart**.
3. Each page saves its own group and preserves the other. Preview becomes available when both groups are configured and the camera is reachable. The server URL and upload token are not the LCD pairing values.

USB setup is available at **115200 baud** using [setup.example.json](firmware/lcd_viewer/setup.example.json), sent as one newline-terminated JSON object. USB provisioning replaces the whole configuration; touchscreen saves update only their selected group.

<details>
<summary>Optional: enable the GPU assessment worker</summary>

Use an existing working Linux CUDA/PyTorch/Qwen environment with compatible Transformers and `qwen-vl-utils`. Ensure it also has the Web dependencies from `server/requirements-web.txt`, then install `server/requirements-worker.txt` without replacing its compatible Torch stack. The worker list supplements this environment; it is not a complete model installation.

Stop the CPU worker first. In the GPU environment, set the same absolute data directory used by the web application and paths to locally available model files:

```bash
export CAMERA_DATA_DIR="$PWD/server/ai-data"
export QWEN_MODEL_PATH="/path/to/Qwen2.5-VL-7B-Instruct"
export QWEN_LORA_PATH="/path/to/lora-adapter"
export YOLO_MODEL_PATH="/path/to/yolov8n.pt"
python server/worker.py
```

The LoRA directory must contain `adapter_config.json` and `adapter_model.safetensors`. Model loading is local; this command does not provision weights. Keep one worker per data directory. If setting the web health label, use `AI_RUNTIME_MODE=gpu_required` in the web process environment; that setting itself does not switch worker modes.

</details>

## Daily use

| Task | How to use it |
| --- | --- |
| View live video | Tap **Start preview** or briefly press LCD **BOOT**. A session lasts 60 seconds; **Continue 60s** restarts the countdown from that moment. Tap **Close** or press BOOT again to stop. |
| Understand a paused preview | PIR capture, enrollment or identity processing may pause video. Frames older than one second are marked stale; a valid session can resume after camera work completes. |
| Capture an event | Allow the PIR warm-up period of approximately 30 seconds after camera startup, then trigger motion. The camera captures, uploads and polls the event result independently of LCD viewing. |
| Review events | Sign in as the assigned viewer at `/`. Inspect events, images and recordings. CPU-mode events require a human decision. **Keep** requires a description; **Dismiss** deletes the retained review images; **Retry** requeues an eligible complete event. |
| Enroll a family member | Open **Family members** (`/members`), add a name, then choose and save 1–5 clear JPEG, PNG or WebP photos of the same person. The server builds a face template from each accepted photo. |
| Use audio | Play event recordings in the dashboard. Talkback sends browser microphone audio to the camera speaker; it needs microphone permission, a secure browser context and an available camera. |
| Read clock / power state | The LCD shows UTC+8 after SNTP synchronization. With saved Wi-Fi and no active viewing/Setup, the backlight turns off 30 seconds after its wake/reset trigger; BOOT wakes it. Wi-Fi stays connected. |

Keep Wi-Fi credentials, pairing/upload tokens, initial admin credentials, SQLite databases, personal images/audio and local face templates outside Git. Optional mobile push additionally requires a configured Firebase project and a registered client; it is separate from basic monitoring.

**English** | [繁體中文](README.zh-TW.md) | [简体中文](README.zh-CN.md)
