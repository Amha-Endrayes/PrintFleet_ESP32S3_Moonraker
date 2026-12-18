"""Check this release's Arduino upload, flash size, alignment, and NVS assumptions."""
import csv
from pathlib import Path

path = Path(__file__).resolve().parents[1] / 'firmware/PrintFleet/partitions.csv'
rows = []
with path.open() as f:
    for r in csv.reader(line for line in f if line.strip() and not line.lstrip().startswith('#')):
        label, kind, subtype, start, size = [x.strip() for x in r[:5]]
        rows.append((label, kind, subtype, int(start, 0), int(size, 0)))
assert len({r[0] for r in rows}) == len(rows)
for i, (label, kind, subtype, start, size) in enumerate(rows):
    assert start % 0x1000 == 0 and size % 0x1000 == 0, label
    assert start >= 0x9000 and start + size <= 0x1000000, label
    if kind == 'app':
        assert start % 0x10000 == 0
    for other in rows[:i]:
        assert start >= other[3] + other[4] or other[3] >= start + size, (label, other[0])
by_name = {r[0]: r for r in rows}
assert by_name['otadata'][3:5] == (0xe000, 0x2000)
assert by_name['app0'][2:5] == ('ota_0', 0x10000, 0x300000)
assert by_name['nvs'][2:5] == ('nvs', 0x310000, 0x10000)
assert by_name['app1'][2:5] == ('ota_1', 0x320000, 0x300000)
assert max(r[3]+r[4] for r in rows) == 0x1000000
print('PASS: two 3 MiB OTA slots; OTA metadata 0xe000; 64 KiB NVS remains at 0x310000; no overlaps; 16 MiB flash bounds.')
