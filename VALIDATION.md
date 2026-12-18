# Validation record — 25 October 2026

## Printer capacity and modal error fix — 18 December 2026

The collector at `10.133.132.163` reported firmware `0.2.0-ota1`, `max_printers: 12`, and two saved printers. A disabled third printer was added through the live API, observed in `/api/status`, and removed; the original count and 2,617-byte configuration returned. The dashboard now displays failed Add Printer submissions in an alert inside the open dialog, above the modal backdrop. Firmware `0.2.1-ota2` was built and installed through the LAN OTA endpoint, booting from `app0` with the same collector ID and configuration size. On the updated firmware, a duplicate endpoint returned HTTP 409 with the expected error text, and the disabled third-printer add/remove test passed again. UI placement was code-reviewed; the dialog itself was not visually exercised in a browser automation run.

## Local OTA verification — 18 December 2026

On the user's ESP32-S3 N16R8 at COM3 and `10.133.132.163`, the 64 KiB NVS region and original 3 MiB app slot were read to ignored local recovery files before the USB migration. The revised partition table retained NVS at `0x310000` and added `ota_1` at `0x320000`. PlatformIO built the 1,027,456-byte binary, flashed the bootloader, table, OTA metadata, and `ota_0` without erasing NVS, and verified the written hashes. The collector ID and 2,617-byte configuration matched before and after reboot. A LAN HTTP firmware upload wrote `ota_1` and booted it; the rollback endpoint then booted `ota_0`. The final rebuilt dashboard image was uploaded again over LAN and booted from `ota_1`, with the same collector ID and configuration size. The tested binary and recovery reads are in `.pio/recovery/` and excluded from Git because NVS contains secrets. This test does not prove recovery from a completely unbootable future image; USB recovery remains available.

## 12-printer capacity correction — 18 December 2026

The firmware runtime capacity is now 12 printers and the global upload queue is 24 messages. The prior 14,000-byte serialized-configuration ceiling was a separate effective limit because the same NVS blob contains the TLS root CA, credentials, and all printer definitions. The safe ceiling is now 24,000 bytes inside the dedicated 64 KiB NVS partition.

| Check | Result |
| --- | --- |
| Reference firmware compile/link | PASS — PlatformIO Espressif32 6.10.0 / Arduino-ESP32 2.0.17 |
| Build size | PASS — flash 1,020,129 bytes of 3,145,728; static RAM 50,372 bytes of 327,680 |
| Partition layout | PASS — 64 KiB labeled NVS, no overlap, within 16 MiB flash |
| Synthetic maximum-field configuration | PASS — 12 printers fit below the 24,000-byte application ceiling; checked by `tools/check_fleet_capacity.py` |
| Existing configuration preservation | Code-reviewed — unchanged JSON/NVS keys are read in place; read/parse/oversize failures stop without overwriting NVS |
| Physical 10–12-printer soak test | NOT RUN — requires the user's fleet and should be observed for 24–72 hours |

## v0.1.1 boot-layout correction

The user reported ROM-only software-reset loops on an N16R8. Inspection found that v0.1.0's partition CSV used app offset `0x20000`, incompatible with the standard Arduino first-app upload address `0x10000`. The initial PlatformIO compile and partition generation did not validate Arduino IDE's upload placement.

The corrected CSV uses `app0` at `0x10000`, OTA metadata at `0xe000`, and moves 64 KiB default NVS to `0x310000`, after the app. The PlatformIO configuration now explicitly sets 16 MB flash / QIO / OPI PSRAM. The C++ firmware and web application are unchanged. Table alignment, overlap, end-of-flash bounds, and label lookup are checked by `tools/check_partition_layout.py`. This layout still requires a real upload and boot on the user's board; the reported log alone cannot establish the sole reset cause.

## Original v0.1.0 checks (historical, not a physical boot test)

This is an initial implementation intended for bench validation. It has not been connected to a physical ESP32-S3 or Creality printer in this environment.

| Check | Result |
| --- | --- |
| Reference firmware compile/link | PASS — PlatformIO Espressif32 6.10.0, Arduino-ESP32 2.0.17, ArduinoJson 7.3.1, ESP32-S3 DevKitC target with OPI PSRAM overrides |
| Build size | Flash 978,841 bytes / 3,145,728-byte app partition; static RAM 47,300 / 327,680 bytes. Runtime allocations and task stacks are additional |
| Original custom partition generation | Generated successfully, but **incorrect for standard Arduino upload**: app offset was `0x20000`. Superseded by v0.1.1 |
| Backend automated integration tests | PASS — 8 tests |
| Clean Python environment install | PASS — requirements installed independently; `pip check` reports no broken dependencies |
| Actual HTTP service smoke test | PASS — uvicorn startup, health, ingest acknowledgment, repeated-message deduplication, authenticated latest-state read |
| Mock printer smoke test | PASS — API-key-protected server info and object query responses |
| Generated dashboard JavaScript | PASS — Node syntax check |
| Dashboard visual/browser automation | NOT RUN — Chromium download failed; manual desktop/mobile UI review still required |
| Arduino IDE / ESP32 core 3.x compile | NOT RUN — reference build used core 2.0.17 |
| Docker image/Compose execution | NOT RUN — Docker unavailable in the execution environment |
| Dokploy deployment, real TLS chain and NTP | NOT RUN — no access to user's VPS or network |
| Physical Wi-Fi, NVS retention, reboot/outage recovery | NOT RUN — hardware/network bench tests required |
| Creality Ender 5 Max / Ender 3 V3 compatibility | NOT RUN — requires responses from the installed Moonraker builds |
| Sustained fleet/heap testing | NOT RUN — complete 24–72-hour soak test before deployment |

The automated tests cover:

1. Authentication and separation of ingest/read permissions.
2. Idempotent acknowledgment and preservation of arbitrary raw object data.
3. Out-of-order retries not regressing the latest state.
4. Reboot sequence handling and collector isolation.
5. Schema validation, unexpected-field rejection, malformed JSON, and body-size limits.
6. Historical aggregation over the requested window and null offline readings.
7. Retention pruning preserving latest state and schema reinitialization preserving the database.
8. Dashboard delivery and response security headers.

The dependency set is pinned in the supplied requirements files. The test client emits an upstream httpx deprecation warning with the selected Starlette version; tests pass. Use separate Python environments for the VPS application and optional PlatformIO tooling because their web-tool dependencies have different constraints.

No credentials or real printer/VPS data are included in this package. No VPS deployment was performed.
