import importlib.util
import csv
import io
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

path = Path(__file__).resolve().parents[1] / 'server/app.py'
spec = importlib.util.spec_from_file_location('printfleet_app', path)
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)
INGEST = {'Authorization': 'Bearer ' + 'i' * 40}
VIEW = {'Authorization': 'Bearer ' + 'v' * 40}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('INGEST_TOKEN', 'i' * 40)
    monkeypatch.setenv('DASHBOARD_TOKEN', 'v' * 40)
    monkeypatch.setattr(a, 'DB', str(tmp_path / 'fleet.db'))
    with TestClient(a.app) as c:
        yield c


def sample(seq=1, **kwargs):
    payload = dict(schema_version=1, collector_id='collector1', boot_id='boot1', seq=seq,
                printer_id='printer1', captured_at=int(time.time()), uptime_ms=1000*seq,
                name='Ender 5', model='Ender 5 Max', host='192.168.1.50', online=True,
                data={'objects': {'extruder': {'temperature': 205.5}, 'heater_bed': {'temperature': 60},
                                  'virtual_sdcard': {'progress': .25}, 'temperature_sensor chamber': {'temperature': 35}}})
    return payload | kwargs


def post(c, s):
    return c.post('/api/v1/telemetry', json=s, headers=INGEST)


def test_auth_and_role_separation(client):
    assert client.post('/api/v1/telemetry', json=sample()).status_code == 401
    assert client.post('/api/v1/telemetry', json=sample(), headers=VIEW).status_code == 401
    assert client.get('/api/v1/printers', headers=INGEST).status_code == 401
    assert client.get('/api/v1/printers').status_code == 401
    assert client.get('/healthz').json() == {'status': 'ok'}


def test_ack_idempotency_and_arbitrary_objects(client):
    s = sample()
    result = post(client, s)
    assert result.json() == {'accepted': True, 'duplicate': False, 'boot_id': 'boot1', 'seq': 1}
    assert post(client, s).json()['duplicate'] is True
    with a.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM samples').fetchone()[0] == 1
    row = client.get('/api/v1/printers', headers=VIEW).json()['printers'][0]
    assert row['data']['objects']['temperature_sensor chamber']['temperature'] == 35


def test_late_retry_does_not_regress_live_state(client):
    post(client, sample(2))
    post(client, sample(1))
    assert client.get('/api/v1/printers', headers=VIEW).json()['printers'][0]['seq'] == 2
    s = sample(1)
    s['boot_id'] = 'earlier_boot'
    s['captured_at'] -= 100
    post(client, s)
    assert client.get('/api/v1/printers', headers=VIEW).json()['printers'][0]['boot_id'] == 'boot1'


def test_reboot_sequence_and_collector_isolation(client):
    post(client, sample(100))
    s = sample(1); s['boot_id'] = 'boot2'; post(client, s)
    t = sample(1); t['collector_id'] = 'collector2'; post(client, t)
    rows = client.get('/api/v1/printers', headers=VIEW).json()['printers']
    assert len(rows) == 2
    assert rows[0]['boot_id'] == 'boot2'


def test_roster_hides_removed_printers_without_deleting_history(client):
    first = sample(1, printer_ids=['printer1', 'printer2'], upload_seconds=120)
    assert post(client, first).status_code == 200
    second = sample(2, printer_id='printer2', printer_ids=['printer1', 'printer2'], upload_seconds=120)
    assert post(client, second).status_code == 200
    changed = sample(4, printer_ids=['printer1'], upload_seconds=120)
    assert post(client, changed).status_code == 200
    rows = client.get('/api/v1/printers', headers=VIEW).json()['printers']
    assert [r['printer_id'] for r in rows] == ['printer1']
    assert rows[0]['upload_seconds'] == 120
    with a.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM samples').fetchone()[0] == 3
        assert db.execute('SELECT COUNT(*) FROM latest').fetchone()[0] == 2
    # A delayed retry from the old roster must not restore removed printers.
    delayed = sample(3, printer_id='printer2', printer_ids=['printer1', 'printer2'], upload_seconds=120)
    delayed['captured_at'] -= 100
    assert post(client, delayed).status_code == 200
    assert len(client.get('/api/v1/printers', headers=VIEW).json()['printers']) == 1


def test_legacy_roster_excludes_abandoned_records(client):
    assert post(client, sample(1, printer_id='removed')).status_code == 200
    with a.connect() as db:
        db.execute('UPDATE latest SET received_at=received_at-? WHERE printer_id=?', (3 * 86400, 'removed'))
    assert post(client, sample(2)).status_code == 200
    rows = client.get('/api/v1/printers', headers=VIEW).json()['printers']
    assert [r['printer_id'] for r in rows] == ['printer1']


def test_rejects_invalid_roster(client):
    assert post(client, sample(printer_ids=['other'], upload_seconds=15)).status_code == 422
    assert post(client, sample(printer_ids=['printer1', 'printer1'], upload_seconds=15)).status_code == 422
    with a.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM samples').fetchone()[0] == 0


def test_validation_and_byte_limits(client):
    s = sample(); s['seq'] = -1
    assert post(client, s).status_code == 422
    s = sample(); s['printer_id'] = '../bad'
    assert post(client, s).status_code == 422
    s = sample(); s['secret'] = 'should never be uploaded'
    assert post(client, s).status_code == 422
    s = sample(); s['data']['huge'] = 'a' * 40000
    assert post(client, s).status_code == 413
    assert client.post('/api/v1/telemetry', content='not json', headers=INGEST).status_code == 422


def test_history_covers_time_range_and_null_offline(client):
    now = int(time.time())
    s = sample(); s['captured_at'] = now-3500; post(client, s)
    s = sample(2); s['online'] = False; s['captured_at'] = now-1800; s['data'] = {}; post(client, s)
    s = sample(3); s['captured_at'] = now; post(client, s)
    r = client.get('/api/v1/history?collector_id=collector1&printer_id=printer1&hours=1&limit=20', headers=VIEW)
    assert r.status_code == 200
    points = r.json()['points']
    assert len(points) == 3
    assert points[0]['nozzle'] == 205.5 and points[1]['nozzle'] is None
    assert points[-1]['progress'] == .25
    assert client.get('/api/v1/history?collector_id=collector1&printer_id=printer1&hours=1000', headers=VIEW).status_code == 422


def test_retention_preserves_latest_and_restart_preserves_database(client):
    post(client, sample())
    with a.connect() as db:
        db.execute('UPDATE samples SET received_at=?', (int(time.time())-31*86400,))
    a.prune()
    a.initialize()
    with a.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM samples').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM latest').fetchone()[0] == 1


def test_ui_contains_no_cdn_or_credentials(client):
    r = client.get('/')
    assert r.status_code == 200 and 'PrintFleet' in r.text
    assert 'https://cdn.' not in r.text
    assert 'frame-ancestors' in r.headers['content-security-policy']
    assert 'i' * 40 not in r.text


def test_firmware_release_roles_and_persistence(client):
    image = b'\xe9' + b'F' * 4095
    assert client.post('/api/v1/firmware?version=0.3.0', content=image, headers=INGEST).status_code == 401
    assert client.post('/api/v1/firmware?version=0.3.0', content=b'bad', headers=VIEW).status_code == 400
    response = client.post('/api/v1/firmware?version=0.3.0', content=image, headers=VIEW)
    assert response.status_code == 200
    manifest = response.json()
    assert manifest['sha256'] == hashlib.sha256(image).hexdigest()
    assert client.get('/api/v1/firmware/manifest', headers=VIEW).status_code == 401
    assert client.get('/api/v1/firmware/manifest', headers=INGEST).json() == manifest
    assert client.get('/api/v1/firmware/image', headers=INGEST).content == image
    assert client.get('/api/v1/firmware/download', headers=VIEW).content == image
    assert client.post('/api/v1/firmware?version=too-large', content=b'\xe9' + b'X' * a.MAX_FIRMWARE, headers=VIEW).status_code == 413
    assert client.get('/api/v1/firmware', headers=VIEW).json() == manifest
    a.initialize()
    assert client.get('/api/v1/firmware/manifest', headers=INGEST).json() == manifest


def test_csv_export_excel_safe_and_authenticated(client):
    s = {**sample(), 'name': '=SUM(1,2)'}
    assert post(client, s).status_code == 200
    assert client.get('/api/v1/export.csv').status_code == 401
    response = client.get('/api/v1/export.csv', headers=VIEW)
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == 1
    assert rows[0]['name'] == "'=SUM(1,2)"
    assert rows[0]['nozzle_c'] == '205.5'
    assert rows[0]['printer_id'] == 'printer1'
    assert len(list(csv.DictReader(io.StringIO(client.get('/api/v1/export.csv?collector_id=other', headers=VIEW).text)))) == 0
