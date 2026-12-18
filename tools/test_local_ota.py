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
    parser.add_argument('action', choices=['status', 'install', 'rollback', 'capacity', 'duplicate'])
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
    elif args.action == 'duplicate':
        printers = request('/api/status')[1]['printers']
        if not printers:
            raise SystemExit('No existing printer available for duplicate check')
        first = printers[0]
        payload = {'name': 'Duplicate check', 'host': first['host'], 'port': first['port'],
                   'enabled': False}
        req = urllib.request.Request(base + '/api/printers', data=json.dumps(payload).encode(),
                                     headers=headers | {'Content-Type': 'application/json'})
        try:
            urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as error:
            body = json.load(error)
            if error.code != 409 or 'already saved' not in body.get('error', ''):
                raise SystemExit('Unexpected duplicate response')
            print('PASS: duplicate printer rejected with visible error text')
        else:
            raise SystemExit('Duplicate printer was unexpectedly accepted')
    elif args.action == 'capacity':
        before = request('/api/status')[1]
        if before['max_printers'] < 10:
            raise SystemExit('Firmware capacity is below ten printers')
        host = '198.51.100.42'
        payload = {'name': 'Temporary OTA capacity check', 'model': 'Test only', 'host': host,
                   'port': 7125, 'enabled': False}
        request('/api/printers', json.dumps(payload).encode(), {'Content-Type': 'application/json'})
        try:
            during = request('/api/status')[1]
            matches = [printer for printer in during['printers'] if printer['host'] == host]
            if len(matches) != 1 or len(during['printers']) != len(before['printers']) + 1:
                raise SystemExit('Third printer was not stored')
            print('PASS: temporary third printer saved; firmware limit:', during['max_printers'])
        finally:
            if matches := [printer for printer in request('/api/status')[1]['printers'] if printer['host'] == host]:
                request('/api/remove', json.dumps({'id': matches[0]['id']}).encode(),
                        {'Content-Type': 'application/json'})
        after = request('/api/status')[1]
        print('Restored original count:', len(after['printers']) == len(before['printers']))
    else:
        print(request('/api/ota/rollback', b'{}', {'Content-Type': 'application/json'}))


if __name__ == '__main__':
    main()
