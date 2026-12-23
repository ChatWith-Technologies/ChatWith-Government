"""Offline checks for the CBO cost estimate loader using the real open-source engine/runtime."""
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path

from domains.cbo.loader import cbo_reports as cbo
from engine.runtime.runner import LocalIngestContext, MemoryIngestConn

FIXTURES = Path(__file__).parent / 'fixtures' / 'cbo_reports'


def members(typ):
    return list(cbo.read_archive(FIXTURES / f'BILLSTATUS-119-{typ}.zip'))


class CboReports(unittest.TestCase):
    def test_parses_a_real_archive(self):
        rows = cbo.parse(119, 'hjres', members('hjres'))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row['bill_id'], row['ordinal'], row['bill_type'], row['bill_number']), ('119-hjres-1', 1, 'hjres', 1))
        self.assertEqual(row['url'], 'https://www.cbo.gov/publication/62597')
        self.assertEqual(row['published_at'], '2026-07-23T17:39:00Z')
        self.assertTrue(row['title'].startswith('H.J. Res. 1, a joint resolution'))
        self.assertEqual(row['description'], 'As ordered reported by the House Committee on the Judiciary on June 3, 2026')
        self.assertEqual(row['locator'], 'BILLSTATUS-119hjres1.xml#/billStatus/bill/cboCostEstimates/item[1]')

    def test_archive_without_estimates_is_an_empty_snapshot(self):
        self.assertEqual(cbo.parse(119, 'sres', members('sres')), [])

    def test_repeated_estimate_keeps_both_as_published(self):
        name, raw = members('hjres')[0]
        item = raw[raw.index(b'<cboCostEstimates>') + 18:raw.index(b'</cboCostEstimates>')]
        raw = raw.replace(b'</cboCostEstimates>', item.replace(b'H.J. Res. 1,', b'H.J.Res. 1,') + b'</cboCostEstimates>')
        rows = cbo.parse(119, 'hjres', [(name, raw)])
        self.assertEqual([r['ordinal'] for r in rows], [1, 2])
        self.assertEqual(len({r['url'] for r in rows}), 1)

    def test_member_naming_another_bill_or_format_drift_fails(self):
        data = members('hjres')
        data[1] = ('BILLSTATUS-119hjres9.xml', data[1][1])
        with self.assertRaisesRegex(ValueError, 'different bill'):
            cbo.parse(119, 'hjres', data)
        with self.assertRaisesRegex(ValueError, 'not a 119 s '):
            cbo.parse(119, 's', members('hjres'))
        # Format drift: upstream renames root element
        with self.assertRaisesRegex(ValueError, 'no billStatus/bill'):
            cbo.parse(119, 'hjres', [('BILLSTATUS-119hjres1.xml', b'<unexpectedRoot><bill/></unexpectedRoot>')])

    def test_estimate_without_cbo_link_or_date_fails(self):
        data = members('hjres')
        data[0] = (data[0][0], data[0][1].replace(b'https://www.cbo.gov/publication/62597', b'https://example.com/62597'))
        with self.assertRaisesRegex(ValueError, 'cbo.gov url'):
            cbo.parse(119, 'hjres', data)
        data[0] = (data[0][0], data[0][1].replace(b'<pubDate>2026-07-23T17:39:00Z</pubDate>', b''))
        with self.assertRaisesRegex(ValueError, 'pubDate'):
            cbo.parse(119, 'hjres', data)

    def test_short_archive_fails(self):
        data = members('hjres')
        name, raw = data[1]
        data.append(('BILLSTATUS-119hjres300.xml', raw.replace(b'<number>2</number>', b'<number>300</number>', 1)))
        with self.assertRaisesRegex(ValueError, 'missing'):
            cbo.parse(119, 'hjres', data)
        with self.assertRaisesRegex(ValueError, 'no bills'):
            cbo.parse(119, 'hjres', [])

    def test_congresses(self):
        self.assertEqual(cbo.congresses(None, today=date(2026, 11, 18)), [119])
        self.assertEqual(cbo.congresses('cbo_reports', today=date(2027, 1, 2)), [119])
        self.assertEqual(cbo.congresses(None, today=date(2027, 1, 3)), [120])
        self.assertEqual(cbo.congresses('116:118', today=date(2026, 11, 18)), [116, 117, 118])
        for bad in ('118:116', '107', '120', 'latest'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cbo.congresses(bad, today=date(2026, 11, 18))

    def test_runtime_load_holds_unexplained_bill_and_estimate_losses_and_rolls_back(self):
        """End-to-end test using the real open-source LocalIngestContext + MemoryIngestConn."""
        xml_1_scored = (
            b'<billStatus><bill><congress>119</congress><type>HR</type><number>1</number>'
            b'<cboCostEstimates><item><title>H.R. 1</title><url>https://www.cbo.gov/publication/1</url>'
            b'<pubDate>2026-11-01T00:00:00Z</pubDate></item></cboCostEstimates></bill></billStatus>'
        )
        xml_1_empty = b'<billStatus><bill><congress>119</congress><type>HR</type><number>1</number></bill></billStatus>'
        xml_2_scored = (
            b'<billStatus><bill><congress>119</congress><type>HR</type><number>2</number>'
            b'<cboCostEstimates><item><title>H.R. 2</title><url>https://www.cbo.gov/publication/2</url>'
            b'<pubDate>2026-11-01T00:00:00Z</pubDate></item></cboCostEstimates></bill></billStatus>'
        )

        conn = MemoryIngestConn()
        ctx = LocalIngestContext(
            source='cbo_reports',
            conn=conn,
            source_url='https://www.govinfo.gov/bulkdata/BILLSTATUS/119/hr/BILLSTATUS-119-hr.zip',
            retrieved_at='2026-11-02T00:00:00Z',
        )

        with tempfile.TemporaryDirectory() as td:
            z_initial = Path(td) / 'BILLSTATUS-119-hr.zip'
            with zipfile.ZipFile(z_initial, 'w') as zf:
                zf.writestr('BILLSTATUS-119hr1.xml', xml_1_scored)
                zf.writestr('BILLSTATUS-119hr2.xml', xml_2_scored)

            # 1. Initial clean load through real runtime
            cbo.load(ctx, conn, [z_initial])
            self.assertEqual(len(conn.cbo_rows), 2)
            self.assertEqual(len(conn.blobs), 1)

            # 2. Unexplained disappearance of bill 1's estimate MUST HOLD even though bill 1 XML is still present
            with zipfile.ZipFile(z_initial, 'w') as zf:
                zf.writestr('BILLSTATUS-119hr1.xml', xml_1_empty)
                zf.writestr('BILLSTATUS-119hr2.xml', xml_2_scored)

            with self.assertRaisesRegex(ValueError, 'reviewed withdrawal evidence'):
                cbo.load(ctx, conn, [z_initial])
            # Prior 2 rows stay intact via savepoint rollback!
            self.assertEqual(len(conn.cbo_rows), 2)
            self.assertEqual(list(conn.runs.values())[-1]['status'], 'held')

            # 3. With explicit reviewed withdrawal evidence, replacement succeeds cleanly
            cbo.load(
                ctx,
                conn,
                [z_initial],
                reviewed_withdrawals={
                    ('119-hr-1', 'https://www.cbo.gov/publication/1'): 'Confirmed withdrawn by CBO notice 2026-11-05'
                },
            )
            self.assertEqual(len(conn.cbo_rows), 1)
            self.assertEqual(conn.cbo_rows[0]['bill_id'], '119-hr-2')


if __name__ == '__main__':
    unittest.main()
