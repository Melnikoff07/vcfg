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
TEMP = ROOT / 'build' / 'tests'
TEMP.mkdir(parents=True, exist_ok=True)


def title(cusa, status, hardware, versions=('2.36',)):
    return {'title_id': cusa, 'status': status, 'hardware': hardware,
            'evidence': [{'version': v} for v in versions]}


SAMPLE = {
    'meta': {'release': '2.36'},
    'titles': [
        title('CUSA00002', 'MIXED', 'Pro'),
        title('CUSA00001', 'FG OBSERVED', 'Base/Slim', ('2.9', '2.36')),
        title('CUSA00003', 'INSUFFICIENT', 'unknown'),
        title('CUSA00004', 'UNSUPPORTED', 'Base/Slim'),
        title('CUSA00005', 'CRASH LOGGED', 'Base/Slim/Pro'),
    ],
}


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

    def test_console_columns(self):
        rows = {t['title_id']: compat.console_columns(t) for t in SAMPLE['titles']}
        self.assertEqual(rows['CUSA00001'], ('Works', '-'))
        self.assertEqual(rows['CUSA00002'], ('-', 'Works with issues'))
        self.assertEqual(rows['CUSA00003'], ('Needs testing', 'Needs testing'))
        self.assertEqual(rows['CUSA00004'], ('Not supported', 'Not supported'))
        self.assertEqual(rows['CUSA00005'], ('Crashes', 'Crashes'))

    def test_last_version_is_numeric_max(self):
        self.assertEqual(compat.last_version(SAMPLE['titles'][1], '?'), '2.36')
        self.assertEqual(compat.last_version({'evidence': []}, '2.36'), '2.36')

    def test_render_sorted_without_name_column(self):
        text = compat.render(SAMPLE)
        self.assertIn('| CUSA | Base/Slim | Pro | Status | Last tested VCFG version |', text)
        self.assertNotIn('Name', text.split('## Games')[1])
        self.assertLess(text.index('| CUSA00001 '), text.index('| CUSA00002 '))
        self.assertIn('Not listed?', text)

    def test_name_column_only_with_titles_file(self):
        with tempfile.TemporaryDirectory(dir=TEMP) as d:
            missing = pathlib.Path(d) / 'cusa_titles.json'
            self.assertIsNone(compat.load_titles(missing))
            missing.write_text(json.dumps({'CUSA00001': 'Sample A|B'}), encoding='utf-8')
            text = compat.render(SAMPLE, compat.load_titles(missing))
            self.assertIn('| CUSA | Name | Base/Slim |', text)
            self.assertIn(r'| CUSA00001 | Sample A\|B | Works |', text)

    def test_committed_page_is_up_to_date(self):
        evidence = json.loads((ROOT / 'docs' / 'compatibility-evidence.json').read_text(encoding='utf-8'))
        names = compat.load_titles(ROOT / 'docs' / 'cusa_titles.json')
        page = (ROOT / 'docs' / 'COMPATIBILITY_PLAYERS.md').read_text(encoding='utf-8')
        self.assertEqual(page, compat.render(evidence, names),
                         'run: python tools/compat_table.py')


if __name__ == '__main__':
    unittest.main()
