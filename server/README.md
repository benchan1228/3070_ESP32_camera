# Sentinel ESP32 camera service

The flat server deployment lives at `/root/autodl-tmp/dashboard`. FastAPI accepts JPEG uploads into a SQLite queue. New uploads form events of up to five ordered photos. The worker waits for a complete event, checks every frame with YOLOv8n, and, when at least one frame contains a detected person, sends **all frames in one Qwen2.5-VL-7B-Instruct multi-image request**. One event produces one decision, one report, and at most one push-outbox record. Historical single-frame jobs retain their existing behavior and identifiers.

## Project layout

| Path | Responsibility |
| --- | --- |
| `main.py` | Upload, health, dashboard, photo, and review HTTP routes |
| `worker.py` | Event inference and legacy single-frame inference |
| `store.py`, `event_queue.py` | SQLite queues, deadlines, reports, and photo storage |
| `manual_review.py`, `review.py` | Whole-event and legacy review actions |
| `user_auth.py`, `ownership.py`, `manage_users.py` | Accounts and device ownership |
| `device_alarm_api.py` | Device/event alarm status |
| `push_api.py`, `push_events.py`, `push_dispatcher.py` | Mobile registration, push outbox, Firebase delivery |
| `index.html`, `login.html`, `account.html`, `admin.html`, `*.js`, `auth.css` | Pages and static assets beside the web entry point |
| `requirements-web.txt`, `requirements-worker.txt` | Web dependencies and additions to the existing Qwen environment |
| `test_*.py`, `test/` | Regression tests and offline replay fixtures |
| `run_tests.py`, `validate_event_processor.py` | Isolated CPU regression runner and real five-image preprocessing check |
| [Account setup](../README.md#3-create-users-and-register-the-camera) | Sign in, create users and assign a camera to an account in multi-user mode. |
| `ai-data/` | Runtime databases, `incoming/`, retained `photos/`, accounts, and worker lock |
| `photos/`, `logs/` | Existing historical photos and operational logs |

## Upload and collection

`POST /api/device/upload` still accepts **one JPEG per request**, authenticated with the device's Bearer token. Grouping is a server change; it does not require a multi-image HTTP upload.

| Header | Contract |
| --- | --- |
| `X-Device-ID` | Device identifier |
| `X-Event-ID` | Device event identifier; reuse for every photo of the same event |
| `X-Photo-Index` | Distinct integer from `1` through the event's expected photo count |
| `X-Expected-Photos` | Optional integer `1..5`, default **5**. Explicitly configured legacy devices can use `1`. |
| `X-Captured-At` | Optional ISO 8601 timestamp with a timezone, such as `2026-11-09T14:30:00+08:00` or `2026-11-09T06:30:00Z` |

The first accepted frame freezes the owner and expected count. Use the same expected count on every upload. The unique event identity is the device/event pair; a different owner must use a new device event identifier. Existing jobs without an event link are never regrouped.

`EVENT_WAIT_SECONDS` is a finite positive collection deadline measured from the **first accepted frame**. The default **30 seconds is provisional**, pending real firmware timing measurements. Duplicates do not extend it. Identical repeated uploads remain idempotent after closure. Changed content or conflicting metadata returns HTTP 409; a new frame after the deadline or collection closure also returns HTTP 409.

Events progress through `collecting → queued → processing`, followed by:

| Condition | Result |
| --- | --- |
| Missing indices at the deadline | `review`; keep received photos privately; no Qwen call or push |
| Complete input, no YOLO person detection in any frame | Uncertain / `review`; keep all photos; no Qwen call |
| Complete input, person detected in any frame | One Qwen request containing **all frames ordered by `photo_index`** |
| Qwen says `normal` | `discarded`; delete all event photos after the database commit |
| Qwen says `suspicious` | Retain all event photos; one event report and one push-outbox record |
| Qwen says `uncertain`, output is contradictory/invalid, or inference fails | `review`; retain all event photos privately |

No early normal/no-person filter deletes a frame before the event decision. Existing legacy single-frame processing stays compatible with old records.

## English output and report contract

The model returns JSON with `verdict` (`suspicious`, `normal`, or `uncertain`) and a grounded English `description`. Only suspicious results have an `activity_type`; it does not replace the verdict or change retention/push rules.

| `activity_type` | Dashboard label | Meaning |
| --- | --- | --- |
| `forced_entry` | Forced Entry | Visible forced entry behavior |
| `suspected_theft` | Suspected Theft | Visible possible theft; review context and permission |
| `violence` | Violence | Visible violent behavior |
| `suspicious` | Suspicious | Other suspicious behavior or unspecified subtype |

Unknown/absent suspicious subtypes, historical records without a subtype, and manual keeps use **Suspicious**. Normal and uncertain results have no subtype. Descriptions preserve uncertainty and distinguish visible actions from inferred intent.

`evidence_frame_indices` is an optional array of distinct available integer indices. Missing evidence defaults to `[]`; the server does not invent evidence selections. Booleans, duplicates, unavailable indices, and other invalid values are rejected. Example model output:

```json
{
  "verdict": "suspicious",
  "activity_type": "forced_entry",
  "description": "In photos 2 and 3, a person visibly pries at the door frame. The images do not establish permission.",
  "evidence_frame_indices": [2, 3]
}
```

Reports retain `id`, `report_id`, `status`, `analysis_status`, `description`, `timestamp`, `detected_at`, `analyzed_at`, `device_id`, `photo_url`, and `photo_name`. Event fields are additive. This abbreviated report illustrates a device explicitly configured for three photos:

```json
{
  "id": "<internal-event-id>",
  "report_id": "<internal-event-id>",
  "status": "suspicious",
  "description": "In photos 2 and 3, a person visibly pries at the door frame.",
  "activity_type": "forced_entry",
  "event_id": "device-motion-42",
  "expected_frames": 3,
  "frame_count": 3,
  "input_complete": true,
  "missing_indices": [],
  "evidence_frame_indices": [2, 3],
  "photo_url": "/photos/<frame-2-id>.jpg",
  "frames": [
    {"id": "<frame-1-id>", "photo_index": 1, "captured_at": "2026-11-09T06:30:00Z", "received_at": "2026-11-09T06:30:01Z", "photo_url": "/photos/<frame-1-id>.jpg"},
    {"id": "<frame-2-id>", "photo_index": 2, "captured_at": "2026-11-09T06:30:02Z", "received_at": "2026-11-09T06:30:03Z", "photo_url": "/photos/<frame-2-id>.jpg"},
    {"id": "<frame-3-id>", "photo_index": 3, "captured_at": null, "received_at": "2026-11-09T06:30:05Z", "photo_url": "/photos/<frame-3-id>.jpg"}
  ]
}
```

`captured_at` is optional/null; `received_at` records server receipt. The representative `photo_url` points to the first evidence frame or the first frame when evidence is empty, preserving older clients. Latest and history expose the entire ordered group; old reports without `frames` fall back to one photo. The gallery lists individual retained photos. Public lists contain only suspicious reports the signed-in user may access.

`/api/analysis/history` and `/api/analysis/latest` return one entry per event alongside legacy entries. The existing job-sequence cursor remains compatible; an event uses its first linked frame's sequence. `/api/analysis/report/{id}` and old report URLs continue to work. Devices still poll `/api/device/event-status`. Health retains `jobs` and adds `events` counts; the dashboard prefers `events`, without adding duplicated frame counts.

## Manual review

Each event card shows all available photos, the received/expected count, and missing indices. Photos remain private at `/api/review/{internal-event-id}/photo?frame_index=N`; an omitted index returns the first available frame. The UI constructs authenticated private routes, never fetching arbitrary image URLs from response data. Legacy review endpoints remain supported.

- **Keep as suspicious** requires a description and retains every photo as one human-reviewed alert with the generic **Suspicious** subtype.
- **Dismiss & delete photo** applies to the whole event. Confirmation explicitly includes all retained event photos. Bulk selection also selects whole events.
- **Retry AI** queues the whole event only if input is complete and its files exist. The UI disables retry for incomplete input and shows missing indices.

Polling preserves unsaved descriptions and selection. Review keys stay in memory/request headers, never in URLs or local storage. Ownership restrictions continue across reports, photos, review actions, and device routes.

Operators can list review work with `.web-venv/bin/python review.py`. After fixing inference failures, `review.py --retry` retries eligible complete events and legacy jobs; missing-input events cannot be retried as complete input.

## Startup

### Web

Use the same absolute data directory for Web, account commands, and Worker:

```bash
cd /root/autodl-tmp/dashboard
export CAMERA_DATA_DIR=/root/autodl-tmp/dashboard/ai-data
export EVENT_WAIT_SECONDS=30
.web-venv/bin/python main.py
```

Web listens on `0.0.0.0:8000`. Check reachability with `curl -fsS http://127.0.0.1:8000/api/health`; that check alone does not prove model readiness. Sign in at `/login`; administrators manage devices at `/admin`. In a fresh directory, `.web-venv/bin/python manage_users.py bootstrap` creates the first administrator and preserves credentials when accounts already exist.

To rebuild Web, create `.web-venv` with Python 3.10 and install `requirements-web.txt`. Registered devices use their individual Bearer tokens. Set `UPLOAD_TOKEN` before startup only if older devices require compatibility. Use the existing HTTPS endpoint for remote access.

### Worker after a GPU is available

Web-only operation is possible without a GPU or ESP32. Start inference after checking CUDA:

```bash
cd /root/autodl-tmp/dashboard
export CAMERA_DATA_DIR=/root/autodl-tmp/dashboard/ai-data
export EVENT_WAIT_SECONDS=30
export YOLO_MODEL_PATH=/root/autodl-tmp/models/yolov8n.pt
export QWEN_MODEL_PATH=/root/autodl-tmp/models/Qwen2.5-VL-7B-Instruct
export QWEN_LORA_PATH=/root/autodl-tmp/models/LoRA/inference
/root/autodl-tmp/envs/qwen-vl/bin/python -c 'import torch; assert torch.cuda.is_available(), "CUDA unavailable"' &&
  /root/autodl-tmp/envs/qwen-vl/bin/python worker.py
```

Worker loads the existing Qwen base on GPU, then attaches the deployed LoRA adapter. YOLO defaults to CPU at confidence `0.35`, configurable with `YOLO_DEVICE` and `YOLO_CONF`. `QWEN_MODEL_PATH` supplies the base model/processor and `QWEN_LORA_PATH` the adapter. Check for `Qwen LoRA adapter loaded from ...` and the model-ready message. If rebuilding, add `requirements-worker.txt` to the existing Qwen environment and preserve its Torch/CUDA versions.

For event inference, `EVENT_MAX_PIXELS` caps each image before preprocessing; the default is `401408` (`512 * 28 * 28`). All five images remain in the request. This image budget requires GPU accuracy/memory/latency calibration; one multi-image call is not a promise of unchanged inference time.

**Existing LoRA weights are unchanged.** This update does not retrain or replace the adapter or regroup historical data. Under `/root/autodl-tmp/models/LoRA/`:

- `inference/LoRA_weight.safetensors` is the deployed weight from `checkpoint-68`.
- `inference/adapter_config.json` belongs to the same checkpoint.
- `inference/adapter_model.safetensors` is the PEFT relative symlink to `LoRA_weight.safetensors`.
- `dataset/` preserves training-data scripts; training checkpoints and evaluation records remain under `qwen-vl-finetune/`.

### Optional remote access and push

Use the existing HTTPS tunnel configuration to forward to `http://127.0.0.1:8000`. For ngrok, set `DASHBOARD_PUBLIC_URL` to the configured hostname:

```bash
./ngrok http 8000 --url "${DASHBOARD_PUBLIC_URL:?set the configured HTTPS URL}"
```

Firebase delivery runs inside Web. Install `firebase-admin` and set `GOOGLE_APPLICATION_CREDENTIALS` to the absolute service-account JSON path before startup. Keep credentials outside the project. Existing archived environments and files remain in sibling `dashboard-archive-*` directories; `manifest.json` records original and archive paths.

## Verification without hardware

Run CPU regressions from isolated source copies with separate `CAMERA_DATA_DIR` directories. FastAPI `TestClient` tests require `httpx`. CPU model stubs cover the software paths for grouping, deadlines, idempotency, ordering, one multi-image call, parsing, group retention/deletion, ownership, push deduplication, and legacy compatibility. Browser-script semantic checks use mocked HTTP and a minimal DOM for frame ordering, safe routes, group actions, and old-record fallback.

```bash
cd /root/autodl-tmp/dashboard
/root/autodl-tmp/envs/qwen-vl/bin/python run_tests.py --log-dir /tmp/sentinel-five-frame-tests
/root/autodl-tmp/envs/qwen-vl/bin/python validate_event_processor.py
```

The runner executes each test module in its own subprocess with temporary data and external push credentials removed. The processor check creates five synthetic images in a temporary folder, uses the locally installed Qwen processor on CPU, and loads no Qwen or LoRA model weights. Do not run all test modules in one Python process, because their independent data-directory fixtures are initialized at import time.

These checks validate the software contract, **not real recognition quality**. They do not execute Qwen/LoRA GPU inference or measure ESP32 timing. Multi-frame accuracy, false positives/negatives, GPU memory, latency, and the final collection deadline require separate validation after GPU and camera connection.
