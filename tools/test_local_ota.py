"""Exercise local OTA with the saved NVS credential, without printing secrets."""
import argparse
import base64
import json
import re
import urllib.error
import urllib.request
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['status', 'install', 'rollback'])
    parser.add_argument('--host', default='10.133.132.163')
    parser.add_argument('--nvs', type=Path, default=Path('.pio/recovery/pre_ota_nvs.bin'))
    parser.add_argument('--bin', type=Path, default=Path('.pio/build/esp32-s3-n16r8/firmware.bin'))
    args = parser.parse_args()
    match = re.search(b'"admin_password":"([^"]+)"', args.nvs.read_bytes())
    if not match:
        raise SystemExit('Admin password could not be recovered from NVS backup')
    auth = base64.b64encode(b'admin:' + match.group(1)).decode('ascii')
    headers = {'Authorization': 'Basic ' + auth, 'X-Requested-With': 'PrintFleet'}
    base = 'http://' + args.host

    def request(path, data=None, extra=None):
        req = urllib.request.Request(base + path, data=data, headers=headers | (extra or {}))
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            print('HTTP error:', error.code, error.read()[:300].decode('utf-8', 'replace'))
            raise

    if args.action == 'status':
        code, result = request('/api/status')
        print(code, {key: result.get(key) for key in ('firmware_version', 'ota_slot', 'collector_id', 'config_bytes', 'wifi', 'max_printers')})
    elif args.action == 'install':
        image = args.bin.read_bytes()
        boundary = 'PrintFleetOtaBoundary'
        body = (('--' + boundary + '\r\nContent-Disposition: form-data; name="firmware"; filename="firmware.bin"\r\n'
                 'Content-Type: application/octet-stream\r\n\r\n').encode() + image +
                ('\r\n--' + boundary + '--\r\n').encode())
        print('Uploading', len(image), 'bytes')
        print(request('/api/ota', body, {'Content-Type': 'multipart/form-data; boundary=' + boundary}))
    else:
        print(request('/api/ota/rollback', b'{}', {'Content-Type': 'application/json'}))


if __name__ == '__main__':
    main()
