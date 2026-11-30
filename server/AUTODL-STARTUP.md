# AutoDL GPU Server Startup Guide

Start your AutoDL GPU instance, then launch the three Sentinel services in separate terminals.

## Terminal 1 — Shared Web Dashboard (`main.py`)

```bash
cd /root/autodl-tmp/dashboard
source .web-venv/bin/activate
python main.py
```

Wait for: `Uvicorn running on http://0.0.0.0:8000`

> Note: Shared dashboard mode (`SHARED_DASHBOARD=1`) is enabled by default. If you use custom `REVIEW_TOKEN` or `UPLOAD_TOKEN` overrides, export their existing values before starting `python main.py`.

## Terminal 2 — YOLOv8n + Qwen2.5-VL Worker (`worker.py`)

```bash
conda activate /root/autodl-tmp/envs/qwen-vl
cd /root/autodl-tmp/dashboard
python worker.py
```

Wait for: `Models ready. Waiting for uploaded photos.`

> First-time setup: ensure YuNet and SFace ONNX face models are downloaded via `python download_face_models.py` if server-side family recognition is enabled.

## Terminal 3 — Cloudflare HTTPS Tunnel

```bash
cd /root/autodl-tmp/dashboard
./cloudflared tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:8000
```

When a Quick Tunnel URL (`https://*.trycloudflare.com`) is generated, update the `SERVER` target in the [Cloudflare Worker](../cloudflare/cloudflare-worker.mjs) and deploy it to your fixed Worker endpoint if routing camera uploads through it.

## Quick Alarm & Demo Verification

```bash
cd /root/autodl-tmp/dashboard
.web-venv/bin/python demo_alarm.py arm
```

Run automated server test suites:

```bash
cd /root/autodl-tmp/dashboard
.web-venv/bin/python run_tests.py --log-dir /tmp/sentinel_test_logs
```
