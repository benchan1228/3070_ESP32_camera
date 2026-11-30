# Sentinel ESP32-S3 Firmware Targets

All ESP32-S3 firmware profiles are grouped under this directory. Choose the subfolder that matches your board and operating mode:

| Folder | Target Board & Operating Profile | Build / IDE Entrypoint |
| --- | --- | --- |
| [`camera/`](camera/) | **Primary Wireless Doorway Camera** — PIR deep sleep, `OV3660` `640 × 480` raw-to-JPEG burst (5 photos) + 5 s `INMP441` audio, HTTPS upload via Cloudflare to Shared Dashboard, `30 s` pulsing alarm, and two-way `I2S` intercom (`90 s` idle keep-awake). | Open [`camera.ino`](camera/camera.ino) in Arduino IDE (16 MB Flash, OPI PSRAM). See [`SHARED-DASHBOARD.md`](camera/SHARED-DASHBOARD.md) and [`AUDIO-SETUP.md`](camera/AUDIO-SETUP.md). |
| [`camera/lan_preview/`](camera/lan_preview/) | **Optional LAN Preview & Edge Identity Camera** — Always-on `1920 × 1080` native JPEG capture, LAN MJPEG streaming (`:80` / `:81`) for the LCD viewer, and optional `ESP-DL` local `face_store` (`V2` identity uploads). | `python firmware/camera/lan_preview/tools/build_arduino.py` (`--flash-size 4` or `--identity --flash-size 8`). See [`camera/lan_preview/README.md`](camera/lan_preview/README.md). |
| [`lcd_viewer/`](lcd_viewer/) | **Optional 2.8" Touchscreen Viewer** — Waveshare `ESP32-S3-Touch-LCD-2.8 V2` (`ST7789` + `CST3530` + `LVGL 8.3.10`) displaying live LAN MJPEG preview from [`camera/lan_preview/`](camera/lan_preview/) and UTC+8 clock. | `./firmware/lcd_viewer/build.ps1` or open [`lcd_viewer.ino`](lcd_viewer/lcd_viewer.ino) with `firmware/` set as the Arduino Sketchbook. See [`lcd_viewer/README.md`](lcd_viewer/README.md). |
