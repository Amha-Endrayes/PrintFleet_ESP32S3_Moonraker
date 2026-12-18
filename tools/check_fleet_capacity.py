"""Check that firmware/NVS limits can hold the advertised worst-case fleet."""
import json
from pathlib import Path
import re

root = Path(__file__).resolve().parents[1]
source = (root / "firmware/PrintFleet/PrintFleet.ino").read_text(encoding="utf-8")
partitions = (root / "firmware/PrintFleet/partitions.csv").read_text(encoding="utf-8")

runtime = re.search(r"MAX_PRINTERS=(\d+), QUEUE_DEPTH=(\d+)", source)
config = re.search(r"CONFIG_LIMIT=(\d+)", source)
nvs = re.search(r"^nvs,\s*data,\s*nvs,\s*[^,]+,\s*(0x[0-9A-Fa-f]+)", partitions, re.MULTILINE)
if not runtime or not config or not nvs:
    raise SystemExit("FAIL: could not read fleet/config/NVS constants")

max_printers, queue_depth = map(int, runtime.groups())
config_limit = int(config.group(1))
nvs_bytes = int(nvs.group(1), 16)

printer = {
    "id": "i" * 64,
    "host": "h" * 253,
    "port": 65535,
    "name": "n" * 96,
    "model": "m" * 96,
    "enabled": True,
    "api_key": "k" * 256,
}
worst_case = {
    "admin_password": "a" * 63,
    "ssid": "s" * 32,
    "wifi_password": "w" * 63,
    "vps_url": "https://" + "u" * 500,
    "vps_token": "t" * 256,
    "root_ca": "c" * 8000,
    "ntp_host": "n" * 253,
    "poll_seconds": 300,
    "upload_seconds": 3600,
    "scan_port": 65535,
    "hostname": "h" * 63,
    "rgb_led_pin": 48,
    "printers": [dict(printer) for _ in range(max_printers)],
}
serialized_bytes = len(json.dumps(worst_case, separators=(",", ":")).encode("utf-8"))

assert max_printers >= 10, f"FAIL: only {max_printers} printer slots"
assert queue_depth >= max_printers, "FAIL: queue is smaller than one fleet-wide upload round"
assert serialized_bytes <= config_limit, (
    f"FAIL: worst-case config is {serialized_bytes} bytes, limit is {config_limit}"
)
# Leave room for NVS entry metadata, namespace data, and replacement/GC activity.
assert config_limit * 2 < nvs_bytes, (
    f"FAIL: {config_limit}-byte blob is too large for safe replacement in {nvs_bytes}-byte NVS"
)

print(
    f"PASS: {max_printers} printers; queue {queue_depth}; worst-case config "
    f"{serialized_bytes}/{config_limit} bytes; NVS {nvs_bytes} bytes."
)
