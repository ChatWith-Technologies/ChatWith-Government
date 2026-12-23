"""CBO cost estimates, as Congress.gov attaches them to bills: one row per estimate listed on a bill,
with the bill identifiers, title, publication time, description and cbo.gov link exactly as published.

Source: GPO's BILLSTATUS bulk archives on govinfo.gov (keyless U.S. government public domain XML),
one ZIP per Congress and bill type, whose `<cboCostEstimates>` items carry the four published fields.
Nothing is inferred from titles; there are no parsed cost figures here (budget_figures: false).

Fail-closed publication rules:
  - Rejects malformed XML, mismatched bill numbers, non-cbo.gov URLs, or truncated bill sequences.
  - Holds snapshot replacement if any previously covered bill vanishes from the archive.
  - Holds snapshot replacement if any previously recorded (bill_id, url) estimate disappears
    without an explicit entry in `reviewed_withdrawals` carrying written evidence.
"""
import re
import time
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

SOURCE = 'cbo_reports'
BULK = 'https://www.govinfo.gov/bulkdata/BILLSTATUS'
TYPES = ('hr', 's', 'hjres', 'sjres', 'hconres', 'sconres', 'hres', 'sres')
FIRST_CONGRESS = 108  # GPO's BILLSTATUS bulk data starts with the 108th Congress.
FILE = re.compile(r'BILLSTATUS-(\d{3})-([a-z]+)\.zip')
MEMBER = re.compile(r'BILLSTATUS-(\d{3})([a-z]+)([1-9]\d{0,7})\.xml')
URL = re.compile(r'https://www\.cbo\.gov/\S+')
PUBLISHED = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z')
MAX_ESTIMATES = 5000
MAX_PER_BILL = 200
MAX_BILLS = 30000
MAX_MEMBER_BYTES = 25 * 1024 * 1024     # 25 MiB per XML member (zip-bomb guard)
MAX_ARCHIVE_BYTES = 500 * 1024 * 1024   # 500 MiB total unpacked archive bound
KNOWN_GAPS = [
    'estimate titles, dates and links only; the estimates and their cost figures stay on cbo.gov',
    'only estimates Congress.gov has attached to a bill in BILLSTATUS; absence does not prove CBO never published a score',
    "each archive is GPO's snapshot at its publication time; later estimates arrive on the next run",
    'values are as published, including upstream encoding quirks in a few descriptions',
]


def current_congress(today):
    """A Congress starts on 3 January of an odd year."""
    congress = (today.year - 1789) // 2 + 1
    return congress - 1 if today.year % 2 == 1 and (today.month, today.day) < (1, 3) else congress


def congresses(dataset, today=None):
    """Congresses to collect: an explicit 'N' or 'N:M' dataset, else the current one (UTC)."""
    latest = current_congress(today or datetime.now(timezone.utc).date())
    if dataset in (None, '', SOURCE):
        return [latest]
    match = re.fullmatch(r'(\d{3})(?::(\d{3}))?', dataset)
    if not match:
        raise ValueError("dataset must be 'N' or 'N:M' (Congress numbers)")
    start, end = int(match[1]), int(match[2] or match[1])
    if not FIRST_CONGRESS <= start <= end <= latest:
        raise ValueError(f'Congress range must be ascending within {FIRST_CONGRESS}..{latest}')
    return list(range(start, end + 1))


def fetch(ctx):
    if ctx.fixture_dir:
        return sorted(p for p in ctx.fixture_dir.glob('BILLSTATUS-*.zip') if FILE.fullmatch(p.name))
    paths = []
    for congress in congresses(ctx.dataset):
        for typ in TYPES:
            name = f'BILLSTATUS-{congress}-{typ}.zip'
            paths.append(ctx.fetch_file(name, f'{BULK}/{congress}/{typ}/{name}'))
            time.sleep(2)
    return paths


def _text(node, path):
    value = node.findtext(path)
    return value.strip() if isinstance(value, str) and value.strip() else None


def parse_with_witness(congress, typ, members):
    """Pure: one archive's (member name, XML bytes) pairs -> (estimate rows, frozenset of present bill numbers).
    Raises when a member is not the bill its name says, an estimate lacks a required field, numbers are missing
    beyond what reservations explain, or a calibration bound is crossed."""
    rows, numbers = [], set()
    for name, raw in members:
        match = MEMBER.fullmatch(name)
        if not match or int(match[1]) != congress or match[2] != typ:
            raise ValueError(f'{name}: not a {congress} {typ} BILLSTATUS record')
        number = int(match[3])
        if number in numbers:
            raise ValueError(f'{name}: repeated bill')
        numbers.add(number)
        root = ET.fromstring(raw)
        bill = root.find('bill')
        if root.tag != 'billStatus' or bill is None:
            raise ValueError(f'{name}: no billStatus/bill element')
        if (_text(bill, 'congress'), (_text(bill, 'type') or '').lower(), _text(bill, 'number')) != (str(congress), typ, str(number)):
            raise ValueError(f'{name}: record names a different bill')
        items = bill.findall('cboCostEstimates/item')
        if len(items) > MAX_PER_BILL:
            raise ValueError(f'{name}: {len(items)} estimates is above the {MAX_PER_BILL} per-bill bound')
        bill_id = f'{congress}-{typ}-{number}'
        for ordinal, item in enumerate(items, start=1):
            title, url, published = _text(item, 'title'), _text(item, 'url'), _text(item, 'pubDate')
            if not title or not url or not URL.fullmatch(url) or not published or not PUBLISHED.fullmatch(published):
                raise ValueError(f'{name}: estimate {ordinal} lacks a title, a cbo.gov url or a pubDate')
            datetime.fromisoformat(published.replace('Z', '+00:00'))
            rows.append({
                'bill_id': bill_id,
                'ordinal': ordinal,
                'congress': congress,
                'bill_type': typ,
                'bill_number': number,
                'published_at': published,
                'title': title,
                'description': _text(item, 'description'),
                'url': url,
                'locator': f'{name}#/billStatus/bill/cboCostEstimates/item[{ordinal}]',
            })
    if not numbers:
        raise ValueError(f'{congress} {typ}: archive holds no bills')
    if len(numbers) > MAX_BILLS or len(rows) > MAX_ESTIMATES:
        raise ValueError(f'{congress} {typ}: {len(numbers)} bills / {len(rows)} estimates is above the calibration bound')
    missing = max(numbers) - len(numbers)
    if missing > 25 + max(numbers) // 100:
        raise ValueError(f'{congress} {typ}: {missing} bill numbers below {max(numbers)} are missing')
    return rows, frozenset(numbers)


def parse(congress, typ, members):
    """Pure: one archive's (member name, XML bytes) pairs -> estimate rows."""
    rows, _ = parse_with_witness(congress, typ, members)
    return rows


COLUMNS = ('bill_id', 'ordinal', 'congress', 'bill_type', 'bill_number', 'published_at', 'title', 'description', 'url')


def read_archive(path):
    """Yield every member of one archive; zipfile verifies each member's CRC.
    Enforces per-member and cumulative unpacked byte limits against zip bombs."""
    total_bytes = 0
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            if info.file_size > MAX_MEMBER_BYTES:
                raise ValueError(f'{info.filename}: declared size {info.file_size} exceeds {MAX_MEMBER_BYTES} byte bound')
            total_bytes += info.file_size
            if total_bytes > MAX_ARCHIVE_BYTES:
                raise ValueError(f'{path.name}: unpacked archive size exceeds {MAX_ARCHIVE_BYTES} byte bound')
            raw = archive.read(info)
            if len(raw) > MAX_MEMBER_BYTES:
                raise ValueError(f'{info.filename}: actual size {len(raw)} exceeds {MAX_MEMBER_BYTES} byte bound')
            yield info.filename, raw


def load(ctx, conn, paths, *, reviewed_withdrawals=None):
    """Load BILLSTATUS zip archives fail-closed.

    Holds snapshot replacement if either:
      - a previously covered bill_number is absent from the archive, OR
      - any previously recorded (bill_id, url) estimate disappears without an explicit entry
        in `reviewed_withdrawals` (mapping (bill_id, url) -> non-empty evidence note).
    """
    withdrawals = dict(reviewed_withdrawals or {})
    for key, note in withdrawals.items():
        if not isinstance(note, str) or not note.strip():
            raise ValueError(f'reviewed withdrawal for {key} requires a non-empty evidence note')

    for path in paths:
        match = FILE.fullmatch(path.name)
        if not match or match[2] not in TYPES:
            raise ValueError(f'unexpected file {path.name}')
        congress, typ = int(match[1]), match[2]
        rows, present_numbers = parse_with_witness(congress, typ, read_archive(path))
        dates = sorted(r['published_at'][:10] for r in rows)
        new_keys = {(r['bill_id'], r['url']) for r in rows}

        def write(path=path, rows=rows, congress=congress, typ=typ, present_numbers=present_numbers, new_keys=new_keys):
            doc = ctx.document(path, {'congress': congress, 'bill_type': typ, 'estimates': len(rows)}, 'cbo-billstatus-v1')
            observed = conn.execute(
                'SELECT retrieved_at FROM ingest.acquisition WHERE blob_sha256 = %s ORDER BY retrieved_at DESC LIMIT 1',
                (doc['blob_sha256'],),
            ).fetchone()[0]

            previous_pairs = {
                (row[0], row[1])
                for row in conn.execute(
                    'SELECT bill_id, url FROM congress.cbo_cost_estimate WHERE congress = %s AND bill_type = %s',
                    (congress, typ),
                ).fetchall()
            }
            previous_bills = {int(bid.split('-')[2]) for bid, _ in previous_pairs}
            omitted_bills = sorted(previous_bills - present_numbers)
            if omitted_bills:
                raise ValueError(
                    f'{congress} {typ}: refusing CBO snapshot replacement; {len(omitted_bills)} previously covered bill(s) '
                    f'absent from archive (first: {omitted_bills[:5]})'
                )
            unexplained_drops = sorted(pair for pair in (previous_pairs - new_keys) if pair not in withdrawals)
            if unexplained_drops:
                raise ValueError(
                    f'{congress} {typ}: refusing CBO snapshot replacement; {len(unexplained_drops)} previously recorded '
                    f'estimate(s) vanished without reviewed withdrawal evidence (first: {unexplained_drops[:3]})'
                )

            conn.execute('DELETE FROM congress.cbo_cost_estimate WHERE congress = %s AND bill_type = %s', (congress, typ))
            with conn.cursor() as cursor:
                cursor.executemany(
                    f"INSERT INTO congress.cbo_cost_estimate ({', '.join(COLUMNS)}, observed_at, blob_sha256, derivation_id, locator)"
                    f" VALUES ({', '.join(['%s'] * (len(COLUMNS) + 4))})",
                    [
                        tuple(r[c] for c in COLUMNS) + (observed, doc['blob_sha256'], doc['derivation_id'], r['locator'])
                        for r in rows
                    ],
                )
            return {'estimates_loaded': ctx.counts.get('estimates_loaded', 0) + len(rows)}

        ctx.load_partition(
            f'{SOURCE}:{congress}-{typ}',
            [(f"{r['bill_id']}#{r['ordinal']}", r) for r in rows],
            write,
            scope=f'{congress}-{typ}',
            facet='estimates',
            known_gaps=KNOWN_GAPS,
            date_start=dates[0] if dates else None,
            date_end=dates[-1] if dates else None,
        )
    return dict(ctx.counts)
