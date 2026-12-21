"""PrintFleet collector API. One uvicorn worker; SQLite resides on a persistent volume."""
import asyncio
import csv
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid

from fastapi import FastAPI, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, ConfigDict
from starlette.concurrency import run_in_threadpool

DB = os.getenv('DATABASE_PATH', '/data/printfleet.db')
RETENTION = int(os.getenv('RETENTION_DAYS', '30'))
MAX_BODY = 32768
MAX_FIRMWARE = 3145728
ID = r'^[A-Za-z0-9_-]{1,64}$'


def connect(*, streaming=False):
    db = sqlite3.connect(DB, timeout=10, check_same_thread=not streaming)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA busy_timeout=10000')
    return db


def initialize():
    Path(DB).parent.mkdir(parents=True, exist_ok=True)
    with connect() as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript('''
        CREATE TABLE IF NOT EXISTS samples (
          collector_id TEXT NOT NULL, boot_id TEXT NOT NULL, seq INTEGER NOT NULL,
          printer_id TEXT NOT NULL, captured_at INTEGER, uptime_ms INTEGER NOT NULL,
          received_at INTEGER NOT NULL, payload TEXT NOT NULL,
          PRIMARY KEY(collector_id, boot_id, seq));
        CREATE INDEX IF NOT EXISTS by_printer ON samples(collector_id, printer_id, received_at DESC);
        CREATE INDEX IF NOT EXISTS by_received ON samples(received_at);
        CREATE TABLE IF NOT EXISTS latest (
          collector_id TEXT NOT NULL, printer_id TEXT NOT NULL, received_at INTEGER NOT NULL,
          captured_at INTEGER, payload TEXT NOT NULL,
          PRIMARY KEY(collector_id, printer_id));
        CREATE TABLE IF NOT EXISTS collector_state (
          collector_id TEXT PRIMARY KEY, boot_id TEXT NOT NULL, seq INTEGER NOT NULL,
          captured_at INTEGER, received_at INTEGER NOT NULL,
          printer_ids TEXT NOT NULL, upload_seconds INTEGER NOT NULL);
        ''')


def prune():
    # Rows are removed in bounded transactions; latest is intentionally retained.
    cutoff = int(time.time()) - RETENTION * 86400
    while True:
        with connect() as db:
            n = db.execute('DELETE FROM samples WHERE rowid IN (SELECT rowid FROM samples WHERE received_at < ? LIMIT 2000)', (cutoff,)).rowcount
        if n < 2000:
            break


async def maintenance():
    while True:
        await asyncio.sleep(3600)
        await run_in_threadpool(prune)


@asynccontextmanager
async def lifespan(app):
    if len(os.getenv('INGEST_TOKEN', '')) < 32 or len(os.getenv('DASHBOARD_TOKEN', '')) < 32:
        raise RuntimeError('Set distinct INGEST_TOKEN and DASHBOARD_TOKEN, each at least 32 characters')
    if os.environ['INGEST_TOKEN'] == os.environ['DASHBOARD_TOKEN']:
        raise RuntimeError('Use distinct ingest and dashboard tokens')
    if not 1 <= RETENTION <= 3650:
        raise RuntimeError('RETENTION_DAYS must be between 1 and 3650')
    initialize()
    await run_in_threadpool(prune)
    task = asyncio.create_task(maintenance())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title='PrintFleet', lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware('http')
async def bounded_body(request, call_next):
    # Enforce actual bytes, including chunked bodies, before JSON parsing.
    if request.method == 'POST' and request.url.path != '/api/v1/firmware':
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_BODY:
                from starlette.responses import JSONResponse
                return JSONResponse({'detail': 'Payload too large'}, status_code=413)
        request._body = bytes(body)
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'"
    return response


def auth(env):
    async def check(request: Request):
        expected = os.getenv(env, '')
        supplied = request.headers.get('authorization', '')
        if not expected or not hmac.compare_digest(supplied, 'Bearer ' + expected):
            raise HTTPException(401, 'Invalid token')
    return check


class Sample(BaseModel):
    model_config = ConfigDict(extra='forbid')
    schema_version: int = Field(ge=1, le=1)
    collector_id: str = Field(pattern=ID)
    boot_id: str = Field(pattern=ID)
    seq: int = Field(ge=1, le=9223372036854775807)
    printer_id: str = Field(pattern=ID)
    captured_at: int | None = Field(default=None, ge=1700000000, le=4102444800)
    uptime_ms: int = Field(ge=0)
    name: str = Field(max_length=96)
    model: str = Field(default='', max_length=96)
    host: str = Field(max_length=253)
    online: bool
    error: str = Field(default='', max_length=256)
    data: dict
    diagnostics: dict = Field(default_factory=dict)
    printer_ids: list[str] | None = Field(default=None, max_length=12)
    upload_seconds: int | None = Field(default=None, ge=2, le=3600)


def save(sample):
    now = int(time.time())
    data = sample.model_dump()
    encoded = json.dumps(data, separators=(',', ':'), allow_nan=False)
    with connect() as db:
        inserted = db.execute('INSERT OR IGNORE INTO samples VALUES (?,?,?,?,?,?,?,?)', (
            sample.collector_id, sample.boot_id, sample.seq, sample.printer_id,
            sample.captured_at, sample.uptime_ms, now, encoded)).rowcount
        if inserted:
            if sample.printer_ids is not None and sample.upload_seconds is not None:
                if sample.printer_id not in sample.printer_ids or len(set(sample.printer_ids)) != len(sample.printer_ids) or any(not re.fullmatch(ID, p) for p in sample.printer_ids):
                    raise HTTPException(422, 'Invalid printer roster')
                state = db.execute('SELECT * FROM collector_state WHERE collector_id=?', (sample.collector_id,)).fetchone()
                state_newer = state is None
                if state is not None:
                    if state['boot_id'] == sample.boot_id:
                        state_newer = sample.seq > state['seq']
                    elif sample.captured_at and state['captured_at']:
                        state_newer = sample.captured_at >= state['captured_at']
                    else:
                        state_newer = True
                if state_newer:
                    db.execute('INSERT OR REPLACE INTO collector_state VALUES (?,?,?,?,?,?,?)', (
                        sample.collector_id, sample.boot_id, sample.seq, sample.captured_at,
                        now, json.dumps(sample.printer_ids), sample.upload_seconds))
            # Arrival time is not observation time: delayed retries must not regress live state.
            old = db.execute('SELECT payload FROM latest WHERE collector_id=? AND printer_id=?', (sample.collector_id, sample.printer_id)).fetchone()
            previous = json.loads(old['payload']) if old else None
            newer = previous is None
            if previous:
                if previous['boot_id'] == sample.boot_id:
                    newer = sample.seq > previous['seq']
                elif sample.captured_at and previous.get('captured_at'):
                    newer = sample.captured_at >= previous['captured_at']
                else:
                    newer = True  # no clock across boots: arrival order is the only available order
            if newer:
                db.execute('INSERT OR REPLACE INTO latest VALUES (?,?,?,?,?)', (
                    sample.collector_id, sample.printer_id, now, sample.captured_at, encoded))
    return {'accepted': True, 'duplicate': not bool(inserted), 'boot_id': sample.boot_id, 'seq': sample.seq}


@app.post('/api/v1/telemetry', dependencies=[Depends(auth('INGEST_TOKEN'))])
def ingest(sample: Sample):
    return save(sample)


@app.get('/healthz')
def health():
    with connect() as db:
        db.execute('SELECT 1').fetchone()
    return {'status': 'ok'}


@app.get('/api/v1/printers', dependencies=[Depends(auth('DASHBOARD_TOKEN'))])
def printers():
    with connect() as db:
        rows = db.execute('SELECT * FROM latest ORDER BY collector_id, printer_id').fetchall()
        states = {r['collector_id']: r for r in db.execute('SELECT * FROM collector_state').fetchall()}
    now = int(time.time())
    newest = {}
    for r in rows:
        newest[r['collector_id']] = max(newest.get(r['collector_id'], 0), r['received_at'])
    visible = []
    for r in rows:
        state = states.get(r['collector_id'])
        if state:
            if r['printer_id'] not in json.loads(state['printer_ids']):
                continue
            interval = state['upload_seconds']
        else:
            # Legacy firmware did not send a roster. Hide records long abandoned
            # relative to the collector's most recent sample, without deleting history.
            if r['received_at'] < newest[r['collector_id']] - 86400:
                continue
            interval = 15
        visible.append(dict(json.loads(r['payload']), received_at=r['received_at'],
            age_s=max(0, now - r['received_at']), upload_seconds=interval))
    return {'printers': visible}


@app.get('/api/v1/history', dependencies=[Depends(auth('DASHBOARD_TOKEN'))])
def history(collector_id: str = Query(pattern=ID), printer_id: str = Query(pattern=ID),
            hours: int = Query(default=24, ge=1, le=168), limit: int = Query(default=600, ge=1, le=2000)):
    # SQL bucket averaging preserves the entire requested period within a bounded result.
    start = int(time.time()) - hours * 3600
    width = max(1, (hours * 3600 + limit - 1) // limit)
    with connect() as db:
        rows = db.execute('''SELECT (COALESCE(captured_at,received_at)/?)*? AS t,
            AVG(CASE WHEN json_extract(payload,'$.online')=1 THEN json_extract(payload,'$.data.objects.extruder.temperature') END) AS nozzle,
            AVG(CASE WHEN json_extract(payload,'$.online')=1 THEN json_extract(payload,'$.data.objects.heater_bed.temperature') END) AS bed,
            AVG(CASE WHEN json_extract(payload,'$.online')=1 THEN json_extract(payload,'$.data.objects.virtual_sdcard.progress') END) AS progress,
            COUNT(*) AS samples
            FROM samples WHERE collector_id=? AND printer_id=?
            AND received_at>=? AND COALESCE(captured_at,received_at)>=?
            GROUP BY t ORDER BY t LIMIT ?''', (width, width, collector_id, printer_id, start, start, limit)).fetchall()
    return {'points': [dict(r) for r in rows], 'bucket_seconds': width}


def firmware_dir():
    path = Path(DB).parent / 'firmware'
    path.mkdir(parents=True, exist_ok=True)
    return path


def published_firmware():
    path = firmware_dir() / 'manifest.json'
    if not path.exists():
        raise HTTPException(404, 'No firmware published')
    return json.loads(path.read_text(encoding='utf-8'))


@app.post('/api/v1/firmware', dependencies=[Depends(auth('DASHBOARD_TOKEN'))])
async def publish_firmware(request: Request, version: str = Query(pattern=r'^[A-Za-z0-9._-]{1,48}$')):
    directory = firmware_dir()
    temporary = directory / ('upload-' + uuid.uuid4().hex + '.tmp')
    digest = hashlib.sha256()
    size = 0
    try:
        with temporary.open('wb') as output:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_FIRMWARE:
                    raise HTTPException(413, 'Firmware exceeds 3 MiB OTA slot')
                digest.update(chunk)
                output.write(chunk)
        with temporary.open('rb') as uploaded:
            magic = uploaded.read(1)
        if size < 4096 or magic != b'\xe9':
            raise HTTPException(400, 'Not an ESP32 application image')
        sha = digest.hexdigest()
        image = directory / (sha + '.bin')
        os.replace(temporary, image)
        manifest = {'version': version, 'size': size, 'sha256': sha,
                    'url': '/api/v1/firmware/image'}
        metadata = directory / ('manifest-' + uuid.uuid4().hex + '.tmp')
        metadata.write_text(json.dumps(manifest), encoding='utf-8')
        os.replace(metadata, directory / 'manifest.json')
        return manifest
    finally:
        temporary.unlink(missing_ok=True)


@app.get('/api/v1/firmware', dependencies=[Depends(auth('DASHBOARD_TOKEN'))])
def firmware_info():
    try:
        return published_firmware()
    except HTTPException as error:
        if error.status_code == 404:
            return {'published': False}
        raise


@app.get('/api/v1/firmware/manifest', dependencies=[Depends(auth('INGEST_TOKEN'))])
def firmware_manifest():
    return published_firmware()


def firmware_image(sha256=None):
    sha256 = sha256 or published_firmware()['sha256']
    image = firmware_dir() / (sha256 + '.bin')
    if not image.is_file():
        raise HTTPException(404, 'Firmware image missing')
    return FileResponse(image, media_type='application/octet-stream', filename='printfleet.bin')


@app.get('/api/v1/firmware/image', dependencies=[Depends(auth('INGEST_TOKEN'))])
def device_firmware_image(sha256: str | None = Query(default=None, pattern=r'^[0-9a-f]{64}$')):
    return firmware_image(sha256)


@app.get('/api/v1/firmware/download', dependencies=[Depends(auth('DASHBOARD_TOKEN'))])
def download_firmware():
    return firmware_image()


def csv_safe(value):
    value = '' if value is None else str(value)
    return "'" + value if value.startswith(('\t', '\r', '\n')) or value.lstrip().startswith(('=', '+', '-', '@')) else value


@app.get('/api/v1/export.csv', dependencies=[Depends(auth('DASHBOARD_TOKEN'))])
def export_csv(collector_id: str | None = Query(default=None, pattern=ID)):
    def rows():
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(['received_at_utc', 'captured_at_utc', 'collector_id', 'printer_id',
                         'boot_id', 'seq', 'name', 'model', 'host', 'online', 'error',
                         'nozzle_c', 'bed_c', 'progress', 'filename', 'uptime_ms', 'data_json'])
        yield buffer.getvalue()
        buffer.seek(0); buffer.truncate(0)
        with connect(streaming=True) as db:
            if collector_id:
                cursor = db.execute('SELECT * FROM samples WHERE collector_id=? ORDER BY received_at, rowid', (collector_id,))
            else:
                cursor = db.execute('SELECT * FROM samples ORDER BY received_at, rowid')
            for row in cursor:
                sample = json.loads(row['payload'])
                objects = sample['data'].get('objects')
                if not isinstance(objects, dict):
                    objects = {}
                def field(obj, key):
                    value = objects.get(obj)
                    return value.get(key) if isinstance(value, dict) else None
                def stamp(value):
                    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value else ''
                writer.writerow([stamp(row['received_at']), stamp(row['captured_at']),
                    row['collector_id'], row['printer_id'], row['boot_id'], row['seq'],
                    csv_safe(sample.get('name')), csv_safe(sample.get('model')),
                    csv_safe(sample.get('host')), sample.get('online'), csv_safe(sample.get('error')),
                    field('extruder', 'temperature'), field('heater_bed', 'temperature'),
                    field('virtual_sdcard', 'progress'),
                    csv_safe(field('print_stats', 'filename')), row['uptime_ms'],
                    json.dumps(sample.get('data', {}), separators=(',', ':'))])
                yield buffer.getvalue()
                buffer.seek(0); buffer.truncate(0)
    return StreamingResponse(rows(), media_type='text/csv; charset=utf-8',
        headers={'Content-Disposition': 'attachment; filename="printfleet-telemetry.csv"'})


@app.get('/')
def dashboard():
    return FileResponse(Path(__file__).parent / 'static' / 'index.html')
