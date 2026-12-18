# N16R8 ROM reset-loop recovery

The module marking specifies **16 MB flash + 8 MB OPI PSRAM**. The original v0.1.0 package had an Arduino upload-layout error: the CSV placed the application at `0x20000`, whereas standard Arduino upload places the first app at `0x10000`. The new table keeps that app address and moves the 64 KiB NVS region after it. This is a likely explanation for the reported reset loop, not a diagnosis proved by the ROM log alone.

## Upload the corrected package

1. Extract the new release into a new folder. Open **`firmware/PrintFleet/PrintFleet.ino`**. Keep its new `partitions.csv` and `web_ui.h` beside it. Do not compile from the old extracted folder.
2. Set the following in Arduino IDE:

| Tools setting | Value |
| --- | --- |
| Board | ESP32S3 Dev Module, unless your exact development board has its own profile |
| Flash Size | 16 MB (128 Mb) |
| Flash Mode | QIO 80 MHz (quad flash; **not OPI flash**) |
| PSRAM | OPI PSRAM (octal; **not QSPI PSRAM**) |
| Partition Scheme | A menu option with at least a 3 MB app budget, such as Huge APP. The sketch-local CSV supplies the actual layout |
| Core Debug Level | Verbose for troubleshooting |
| Upload Speed | 115200 for initial recovery |
| Erase All Flash Before Sketch Upload | Enabled for this recovery upload only |
| USB CDC On Boot | Enabled if monitoring the native ESP32 USB port; Disabled if monitoring a separate USB-to-UART bridge |
| Serial Monitor baud | 115200 |

Full erasure deletes all saved Wi-Fi/printer/VPS settings and credentials. They are reprovisioned after boot. Disable full erasure for later routine uploads.

3. Enable verbose upload output in Arduino IDE preferences. Upload the **complete sketch** using the normal Upload command, so bootloader, partition table, OTA initialization data, and application are all written. Uploading only a firmware binary is insufficient after this layout change.
4. In the upload output, verify that the application `.bin` is written at `0x10000` (or that a merged image contains it there). The partition table should be written at `0x8000`.
5. Press RESET/EN once after uploading. Reopen the correct serial port at 115200; native USB can enumerate as a different port.
6. Expect the `PrintFleet admin / ...` and setup AP messages. Join `PrintFleet-...`, then open `http://192.168.4.1`.

If upload cannot connect: hold BOOT, tap RESET/EN, release BOOT, and retry upload. After uploading, reset with BOOT released.

## If it still resets

Send the complete Arduino **upload output**, the log immediately after reset, the installed **esp32 by Espressif Systems version**, and a screenshot of the Arduino Tools settings. Say whether the cable is in the native USB port or the USB-UART port, if your board has both.

`rst:0x3` alone identifies a software reset class. It does not establish a PSRAM failure, watchdog issue, defective board, or an application exception. The reported saved PC is in the bootloader-address region, so correct the boot/upload layout before investigating application telemetry tasks. Native USB settings can hide application logs; they do not by themselves prove that the application never ran.

Official references:

- https://docs.espressif.com/projects/arduino-esp32/en/latest/tutorials/partition_table.html
- https://docs.espressif.com/projects/arduino-esp32/en/latest/troubleshooting.html
