import importlib.util
import json
import pathlib
import tempfile
import unittest

TOOLS = pathlib.Path(__file__).resolve().parents[1]
ROOT = TOOLS.parents[0]
spec = importlib.util.spec_from_file_location('compat_table', TOOLS / 'compat_table.py')
compat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compat)
spec = importlib.util.spec_from_file_location('reduce_compat_update', TOOLS / 'reduce_compat_update.py')
reducer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reducer)
TEMP = ROOT / 'build' / 'tests'
TEMP.mkdir(parents=True, exist_ok=True)


def title(cusa, status, hardware, versions=('2.36',), **extra):
    return dict({'title_id': cusa, 'status': status, 'hardware': hardware,
                 'evidence': [{'version': v} for v in versions]}, **extra)


def entry(hardware, version, status, fg=0, crash=False, inert=False, **extra):
    return dict({'hardware': hardware, 'version': version, 'status': status, 'fg_active_s': fg or None,
                 'crash': crash, 'inert': inert, 'inert_reasons': [], 'first_crash_s': None,
                 'fps_game': None, 'fps_output': None, 'last_upload_date': '2026-12-10'}, **extra)


SAMPLE = {
    'meta': {'release': '2.36', 'audit_date_moscow': '2026-11-02'},
    'titles': [
        title('CUSA00002', 'MIXED', 'Pro', fg_trace_elapsed_s=300, notes='FG logged; crash marker'),
        title('CUSA00001', 'FG OBSERVED', 'Base/Slim', ('2.9', '2.36')),
        title('CUSA00003', 'INSUFFICIENT', 'unknown'),
        title('CUSA00004', 'UNSUPPORTED', 'Base/Slim'),
        title('CUSA00005', 'CRASH LOGGED', 'Base/Slim/Pro'),
    ],
}

UPDATE = {
    'meta': {},
    'titles': [
        # newer beta on Pro replaces the audit result; Base/Slim keeps the audit history
        {'title_id': 'CUSA00005', 'entries': [
            entry('Pro', '2.37-beta19', 'FG OBSERVED', fg=600, fps_game=30, fps_output=60)]},
        # older-numbered beta loses to a newer beta on the same console
        {'title_id': 'CUSA00006', 'entries': [
            entry('Base/Slim', '2.37-beta9', 'FG OBSERVED', fg=600),
            entry('Base/Slim', '2.37-beta19', 'CRASH LOGGED', crash=True, first_crash_s=5.0)]},
        # unknown console model counts for both columns only without a known one at that version
        {'title_id': 'CUSA00007', 'entries': [
            entry('unknown', '2.36', 'FG OBSERVED', fg=600),
            entry('Pro', '2.36', 'FG INACTIVE', inert=True, inert_reasons=['FG turned off', 'low memory'])]},
    ],
}

NAMES = {'CUSA00001': 'Zeta', 'CUSA00002': 'Alpha', 'CUSA00005': 'Beta', 'CUSA00006': None}


def rows_by_cusa(evidence, update=None):
    return {r['cusa']: r for r in compat.merge(evidence, update)}


class CompatTableTest(unittest.TestCase):
    def test_status_words(self):
        self.assertEqual(compat.plain_status('FG OBSERVED'), 'Works')
        self.assertEqual(compat.plain_status('MIXED'), 'Works with issues')
        self.assertEqual(compat.plain_status('CRASH LOGGED'), 'Crashes')
        for s in ('SHORT FG TRACE', 'FG INACTIVE', 'INSUFFICIENT'):
            self.assertEqual(compat.plain_status(s), 'Needs testing')
        self.assertEqual(compat.plain_status('UNSUPPORTED'), 'Not supported')
        with self.assertRaises(ValueError):
            compat.plain_status('SOMETHING NEW')

    def test_unknown_status_in_any_file_is_an_error(self):
        with self.assertRaises(ValueError):
            compat.merge({'titles': [title('CUSA00009', 'NEW WORD', 'Pro')]})
        bad = {'titles': [{'title_id': 'CUSA00009', 'entries': [entry('Pro', '2.36', 'NEW WORD')]}]}
        with self.assertRaises(ValueError):
            compat.merge({'titles': []}, bad)

    def test_version_order_handles_betas(self):
        versions = ['2.37-beta19', '2.36', '2.37', '2.37-beta9', '2.9']
        self.assertEqual(sorted(versions, key=compat.version_key),
                         ['2.9', '2.36', '2.37-beta9', '2.37-beta19', '2.37'])
        self.assertEqual(compat.last_version(SAMPLE['titles'][1], '?'), '2.36')
        self.assertEqual(compat.last_version({'evidence': []}, '2.36'), '2.36')

    def test_audit_only_columns(self):
        rows = rows_by_cusa(SAMPLE)
        cols = {c: (r['columns']['Base/Slim'], r['columns']['Pro']) for c, r in rows.items()}
        self.assertEqual(cols['CUSA00001'], ('Works', '-'))
        self.assertEqual(cols['CUSA00002'], ('-', 'Works with issues'))
        self.assertEqual(cols['CUSA00003'], ('Needs testing', 'Needs testing'))
        self.assertEqual(cols['CUSA00004'], ('Not supported', '-'))
        self.assertEqual(cols['CUSA00005'], ('Crashes', 'Crashes'))
        self.assertEqual(rows['CUSA00004']['status'], 'Not supported')
        self.assertEqual(rows['CUSA00001']['version'], '2.36')
        self.assertEqual(rows['CUSA00001']['date'], '2026-11-02')

    def test_newer_version_wins_per_console(self):
        rows = rows_by_cusa(SAMPLE, UPDATE)
        r5 = rows['CUSA00005']
        self.assertEqual((r5['columns']['Base/Slim'], r5['columns']['Pro']), ('Crashes', 'Works'))
        # one console works, the other crashes: works with issues
        self.assertEqual(r5['status'], 'Works with issues')
        self.assertEqual(r5['version'], '2.37-beta19')
        self.assertEqual(r5['fps'], (30, 60))
        self.assertEqual(r5['note'], 'Base/Slim: crash')
        r6 = rows['CUSA00006']
        self.assertEqual(r6['columns']['Base/Slim'], 'Crashes')
        self.assertEqual(r6['note'], 'crash on boot')

    def test_unknown_model_does_not_override_known_model(self):
        r7 = rows_by_cusa({'titles': []}, UPDATE)['CUSA00007']
        self.assertEqual((r7['columns']['Base/Slim'], r7['columns']['Pro']), ('Works', 'Needs testing'))
        # FG on one console plus FG off on the other follows the audit MIXED rule
        self.assertEqual(r7['status'], 'Works with issues')
        self.assertEqual(r7['note'], 'Pro: FG off (low memory)')

    def test_render_layout_summary_and_sorting(self):
        text = compat.render(SAMPLE, NAMES, UPDATE)
        self.assertTrue(text.startswith('<!-- Generated file. Do not edit by hand. -->\n'
                                        '<!-- Regenerate: python tools/compat_table.py -->\n'))
        self.assertIn('| Game | CUSA | Base/Slim | Pro | FPS (before -> after) | Last tested | Notes |', text)
        self.assertIn('**1 works / 3 with issues / 1 crash / 1 need testing / 1 not supported** (7 games)', text)
        self.assertIn(compat.REPORT_FORM, text)
        self.assertIn(compat.DISCORD, text)
        table = text.split('## Games')[1]
        order = [line.split(' | ')[1] for line in table.splitlines() if line.startswith('| ') and 'CUSA0' in line]
        # by status, then by name; unnamed games go last within their status
        self.assertEqual(order, ['CUSA00001', 'CUSA00002', 'CUSA00005', 'CUSA00007',
                                 'CUSA00006', 'CUSA00003', 'CUSA00004'])
        self.assertIn('| Beta | CUSA00005 | 💥 Crashes | ✅ Works | 30 -> 60 | 2.37-beta19 (2026-12-10) |', text)
        self.assertIn('| - | CUSA00006 |', text)
        self.assertIn('| Zeta | CUSA00001 | ✅ Works | - | - | 2.36 (2026-11-02) | - |', text)

    def test_titles_file_allows_missing_names_and_escapes(self):
        with tempfile.TemporaryDirectory(dir=TEMP) as d:
            path = pathlib.Path(d) / 'cusa_titles.json'
            self.assertIsNone(compat.load_titles(path))
            path.write_text(json.dumps({'CUSA00001': 'Sample A|B', 'CUSA00002': None}), encoding='utf-8')
            names = compat.load_titles(path)
            self.assertIsNone(names['CUSA00002'])
            text = compat.render(SAMPLE, names)
            self.assertIn(r'| Sample A\|B | CUSA00001 | ✅ Works |', text)
            self.assertIn('| - | CUSA00002 |', text)

    def test_names_cover_every_listed_cusa(self):
        names = compat.load_titles(ROOT / 'docs' / 'cusa_titles.json')
        evidence = json.loads((ROOT / 'docs' / 'compatibility-evidence.json').read_text(encoding='utf-8'))
        update = compat.load_json(ROOT / 'docs' / 'compatibility-evidence-update.json', required=False)
        listed = {r['cusa'] for r in compat.merge(evidence, update)}
        self.assertEqual(listed - set(names), set())
        for name in filter(None, names.values()):
            self.assertNotRegex(name, '[™®]')

    def test_committed_page_is_up_to_date(self):
        evidence = json.loads((ROOT / 'docs' / 'compatibility-evidence.json').read_text(encoding='utf-8'))
        update = compat.load_json(ROOT / 'docs' / 'compatibility-evidence-update.json', required=False)
        names = compat.load_titles(ROOT / 'docs' / 'cusa_titles.json')
        page = (ROOT / 'docs' / 'COMPATIBILITY_PLAYERS.md').read_text(encoding='utf-8')
        self.assertEqual(page, compat.render(evidence, names, update),
                         'run: python tools/compat_table.py')

    def test_committed_update_is_reduced(self):
        path = ROOT / 'docs' / 'compatibility-evidence-update.json'
        text = path.read_text(encoding='utf-8')
        self.assertEqual(text, reducer.dump(reducer.reduce(json.loads(text))),
                         'run: python tools/reduce_compat_update.py')
        for t in json.loads(text)['titles']:
            self.assertEqual(set(t), {'title_id', 'status', 'entries'})


class NotListedTest(unittest.TestCase):
    def test_fan_made_packages_are_skipped(self):
        ev = {'meta': {'release': '2.36'}, 'titles': [
            {'title_id': 'CUSA81396', 'status': 'FG OBSERVED', 'hardware': 'Base/Slim', 'evidence': []}]}
        self.assertNotIn('CUSA81396', [r['cusa'] for r in compat.merge(ev)])


if __name__ == '__main__':
    unittest.main()
