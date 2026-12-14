"""Reduce docs/compatibility-evidence-update.json to what the player page needs.

The first version of the file (git history, PR #43) carried one record per log
section: hash keys, per-upload dates, microsecond upload times, crash signals,
resolutions and free-text notes. tools/compat_table.py only needs, per CUSA ID
and per console model and VCFG version, the aggregated status, counts, FG time,
crash and FG-off flags with their fixed reason words, FPS and the day of the
last upload. This script keeps exactly that and drops the rest.

The output is deterministic, and reducing an already reduced file changes
nothing. Python 3 standard library only.

Usage: python tools/reduce_compat_update.py [IN] [--out PATH]
  IN defaults to docs/compatibility-evidence-update.json; --out defaults to IN.
To rebuild from the original: git show 011e53c:docs/compatibility-evidence-update.json > full.json
                              python tools/reduce_compat_update.py full.json --out docs/compatibility-evidence-update.json
"""
import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_IN = ROOT / 'docs' / 'compatibility-evidence-update.json'

META_KEYS = ('kind', 'base_audit', 'evidence_after_utc', 'collected_through_utc', 'eligible_versions',
             'rules', 'sources', 'title_count', 'status_counts')
ENTRY_KEYS = ('hardware', 'version', 'status', 'observations', 'fg_active_s', 'crash', 'first_crash_s',
              'inert', 'inert_reasons', 'fps_game', 'fps_output')
REDUCED_NOTE = ('Reduced by tools/reduce_compat_update.py to the per CUSA, console and version '
                'aggregates that tools/compat_table.py uses.')


def reduce_entry(entry):
    out = {k: entry.get(k) for k in ENTRY_KEYS}
    out['inert_reasons'] = list(out['inert_reasons'] or [])
    day = entry.get('last_upload_date') or (entry.get('last_upload_utc') or '')[:10]
    out['last_upload_date'] = day or None
    return out


def reduce(data):
    meta = {k: data['meta'][k] for k in META_KEYS if k in data.get('meta', {})}
    meta['reduced'] = REDUCED_NOTE
    titles = [{'title_id': t['title_id'], 'status': t['status'],
               'entries': [reduce_entry(e) for e in t.get('entries', [])]}
              for t in data.get('titles', [])]
    return {'meta': meta, 'titles': titles}


def dump(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('src', nargs='?', default=str(DEFAULT_IN))
    parser.add_argument('--out')
    args = parser.parse_args(argv)
    src = pathlib.Path(args.src)
    text = dump(reduce(json.loads(src.read_text(encoding='utf-8'))))
    out = pathlib.Path(args.out or src)
    with open(out, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(text)
    print(f'wrote {out} ({text.count(chr(10))} lines)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
