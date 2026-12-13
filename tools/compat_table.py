"""Generate the player-facing compatibility table.

Reads docs/compatibility-evidence.json (the v2.36 audit) and, if present,
docs/compatibility-evidence-update.json (reports after the audit), and writes
docs/COMPATIBILITY_PLAYERS.md. Game names come from docs/cusa_titles.json
({"CUSA12345": "Name" or null}). Python 3 standard library only.

For each console column the newest VCFG version with evidence wins. Older
evidence stays in the JSON files as history.

Usage: python tools/compat_table.py [--evidence PATH] [--update PATH] [--titles PATH] [--out PATH]
"""
import argparse
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_EVIDENCE = ROOT / 'docs' / 'compatibility-evidence.json'
DEFAULT_UPDATE = ROOT / 'docs' / 'compatibility-evidence-update.json'
DEFAULT_TITLES = ROOT / 'docs' / 'cusa_titles.json'
DEFAULT_OUT = ROOT / 'docs' / 'COMPATIBILITY_PLAYERS.md'

REPORT_FORM = 'https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml'
DISCORD = 'https://discord.gg/ARjeXpZAk'
FG_MIN_S = 120
BOOT_S = 30
GENERIC_OFF = 'FG turned off'

WORKS = 'Works'
ISSUES = 'Works with issues'
CRASHES = 'Crashes'
NEEDS_TESTING = 'Needs testing'
UNSUPPORTED = 'Not supported'
NOT_TESTED = '-'

PLAIN_STATUS = {
    'FG OBSERVED': WORKS,
    'MIXED': ISSUES,
    'CRASH LOGGED': CRASHES,
    'SHORT FG TRACE': NEEDS_TESTING,
    'FG INACTIVE': NEEDS_TESTING,
    'INSUFFICIENT': NEEDS_TESTING,
    'UNSUPPORTED': UNSUPPORTED,
}

EMOJI = {WORKS: '✅', ISSUES: '⚠️', CRASHES: '💥', NEEDS_TESTING: '❓', UNSUPPORTED: '⛔'}
ORDER = [WORKS, ISSUES, CRASHES, NEEDS_TESTING, UNSUPPORTED]
SUMMARY_WORDS = {WORKS: 'works', ISSUES: 'with issues', CRASHES: 'crash',
                 NEEDS_TESTING: 'need testing', UNSUPPORTED: 'not supported'}

LEGEND = [
    (WORKS, 'Frame generation ran for 2 minutes or more and no crash was logged. '
            'This does not guarantee picture quality, audio or a full playthrough.'),
    (ISSUES, 'Frame generation ran, but other reports show a crash, a stop or a problem. '
             'Settings and game versions can differ between reports.'),
    (CRASHES, 'A crash was logged and no working session was seen. '
              'The crash is not proven to come from VCFG.'),
    (NEEDS_TESTING, 'The reports are too short or too few to say if it works. '
                    'Frame generation may also have been off.'),
    (UNSUPPORTED, 'Known problem in this release. Turn VCFG off for this game.'),
]

COLUMNS = ('Base/Slim', 'Pro')
# Fan-made packages, not retail games: never listed on the player page.
NOT_LISTED = frozenset({'CUSA81396', 'CUSA90064'})


def plain_status(status):
    """Map an audit status to plain words. Unknown statuses are an error, not a guess."""
    try:
        return PLAIN_STATUS[status]
    except KeyError:
        raise ValueError(f'unknown compatibility status: {status!r}') from None


def version_key(version):
    """2.36 < 2.37-beta1 < 2.37-beta19 < 2.37. Unparseable versions sort first."""
    m = re.match(r'^(\d+)\.(\d+)(?:-beta(\d+))?$', str(version))
    if not m:
        return (-1, -1, -1, -1)
    beta = m.group(3)
    return (int(m.group(1)), int(m.group(2)), 0 if beta else 1, int(beta or 0))


def last_version(title, fallback):
    versions = [e.get('version') for e in title.get('evidence', []) if e.get('version')]
    if not versions:
        return fallback
    return max(versions, key=version_key)


def status_of(flags):
    """Same rules as the audit: FG plus any problem is MIXED."""
    if flags.get('unsupported'):
        return 'UNSUPPORTED'
    fg = flags.get('fg_long') or flags.get('fg_short')
    problem = flags.get('crash') or flags.get('inert')
    if fg and problem:
        return 'MIXED'
    if flags.get('fg_long'):
        return 'FG OBSERVED'
    if flags.get('fg_short'):
        return 'SHORT FG TRACE'
    if flags.get('crash'):
        return 'CRASH LOGGED'
    if flags.get('inert'):
        return 'FG INACTIVE'
    return 'INSUFFICIENT'


def _models(hardware):
    parts = {p.strip().lower() for p in str(hardware or 'unknown').split('/')}
    out = set()
    if parts & {'base', 'slim'}:
        out.add('Base/Slim')
    if 'pro' in parts:
        out.add('Pro')
    return out


def _audit_candidates(title, release, audit_date):
    """One candidate per console column from a v2.36 audit title."""
    status = title['status']
    plain_status(status)
    long_fg = (title.get('fg_trace_elapsed_s') or 0) >= FG_MIN_S
    crash_seen = 'crash' in str(title.get('notes', '')).lower()
    flags = {
        'FG OBSERVED': {'fg_long': True},
        'SHORT FG TRACE': {'fg_short': True},
        'MIXED': {'fg_long': long_fg, 'fg_short': not long_fg,
                  'crash': crash_seen, 'inert': not crash_seen},
        'CRASH LOGGED': {'crash': True},
        'FG INACTIVE': {'inert': True},
        'INSUFFICIENT': {},
        'UNSUPPORTED': {'unsupported': True},
    }[status]
    models = _models(title.get('hardware'))
    base = {'version': last_version(title, release), 'date': audit_date, 'flags': flags,
            'fps': None, 'reasons': []}
    return [dict(base, column=c, known=bool(models)) for c in (models or COLUMNS)]


def _update_candidates(title):
    out = []
    for entry in title.get('entries', []):
        plain_status(entry['status'])
        fg_s = entry.get('fg_active_s') or 0
        first_crash = entry.get('first_crash_s')
        flags = {'fg_long': fg_s >= FG_MIN_S, 'fg_short': 0 < fg_s < FG_MIN_S,
                 'crash': bool(entry.get('crash')), 'inert': bool(entry.get('inert')),
                 'boot_crash': bool(entry.get('crash')) and first_crash is not None and first_crash <= BOOT_S}
        fps = None
        if entry.get('fps_game') and entry.get('fps_output'):
            fps = (entry['fps_game'], entry['fps_output'])
        models = _models(entry.get('hardware'))
        base = {'version': entry['version'], 'date': (entry.get('last_upload_utc') or '')[:10] or None,
                'flags': flags, 'fps': fps, 'reasons': list(entry.get('inert_reasons') or [])}
        out += [dict(base, column=c, known=bool(models)) for c in (models or COLUMNS)]
    return out


def column_note(flags, reasons):
    """Short plain note for one console column. Works without problems has no note."""
    if flags.get('unsupported'):
        return 'known problem, turn VCFG off'
    bits = []
    if flags.get('crash'):
        bits.append('crash on boot' if flags.get('boot_crash') else 'crash')
    if flags.get('inert'):
        specific = [r for r in reasons if r != GENERIC_OFF]
        bits.append(f'FG off ({specific[0]})' if specific else 'FG off')
    if not bits and not flags.get('fg_long'):
        bits.append('short FG run only' if flags.get('fg_short') else 'no FG output seen')
    return ', '.join(bits)


def _pick(cands):
    """Newest version wins. At that version, a known console model beats an unknown one."""
    if not cands:
        return None
    newest = max(version_key(c['version']) for c in cands)
    top = [c for c in cands if version_key(c['version']) == newest]
    if any(c['known'] for c in top):
        top = [c for c in top if c['known']]
    flags = {}
    for c in top:
        for k, v in c['flags'].items():
            flags[k] = flags.get(k) or v
    reasons = []
    for c in top:
        reasons += [r for r in c['reasons'] if r not in reasons]
    fps = next((c['fps'] for c in sorted(top, key=lambda c: c['date'] or '', reverse=True) if c['fps']), None)
    return {'version': top[0]['version'], 'date': max((c['date'] or '' for c in top)) or None,
            'flags': flags, 'status': status_of(flags), 'fps': fps, 'note': column_note(flags, reasons)}


def merge(evidence, update=None):
    """Return one row dict per CUSA: columns, title status, fps, last tested, notes."""
    release = str(evidence.get('meta', {}).get('release', '?'))
    audit_date = evidence.get('meta', {}).get('audit_date')
    cands = {}
    for title in evidence.get('titles', []):
        cands.setdefault(title['title_id'], []).extend(_audit_candidates(title, release, audit_date))
    for title in (update or {}).get('titles', []):
        cands.setdefault(title['title_id'], []).extend(_update_candidates(title))
    rows = []
    for cusa, cs in cands.items():
        if cusa in NOT_LISTED:
            continue
        cols = {col: _pick([c for c in cs if c['column'] == col]) for col in COLUMNS}
        picked = [p for p in cols.values() if p]
        flags = {}
        for p in picked:
            for k, v in p['flags'].items():
                flags[k] = flags.get(k) or v
        newest = max(picked, key=lambda p: (version_key(p['version']), p['date'] or ''))
        fps = newest['fps'] or next((p['fps'] for p in picked if p['fps']), None)
        notes = [p['note'] for p in picked]
        if len(picked) == 2 and notes[0] != notes[1]:
            note = '; '.join(f'{col}: {n}' for col, n in zip(COLUMNS, notes) if n)
        else:
            note = notes[0]
        rows.append({
            'cusa': cusa,
            'status': plain_status(status_of(flags)),
            'columns': {col: plain_status(p['status']) if p else NOT_TESTED for col, p in cols.items()},
            'fps': fps,
            'version': newest['version'],
            'date': newest['date'],
            'note': note,
        })
    return rows


def load_titles(path):
    path = pathlib.Path(path)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'{path}: expected an object that maps CUSA IDs to names')
    return {str(k): (str(v) if v else None) for k, v in data.items()}


def _cell(text):
    return str(text).replace('|', r'\|').replace('\n', ' ')


def _label(status):
    return status if status == NOT_TESTED else f'{EMOJI[status]} {status}'


def sort_key(row, names):
    name = (names or {}).get(row['cusa'])
    return (ORDER.index(row['status']), name is None, (name or '').casefold(), row['cusa'])


def render(evidence, names=None, update=None):
    rows = merge(evidence, update)
    rows.sort(key=lambda r: sort_key(r, names))
    counts = {s: sum(r['status'] == s for r in rows) for s in ORDER}
    summary = ' / '.join(f'{counts[s]} {SUMMARY_WORDS[s]}' for s in ORDER)
    release = str(evidence.get('meta', {}).get('release', '?'))
    header = ['Game', 'CUSA', 'Base/Slim', 'Pro', 'FPS (before -> after)', 'Last tested', 'Notes']
    lines = [
        '<!-- Generated file. Do not edit by hand. -->',
        '<!-- Regenerate: python tools/compat_table.py -->',
        '',
        '# Game compatibility',
        '',
        f'**{summary}** ({len(rows)} games)',
        '',
        f'**Not listed or wrong? Report it with the [game report form]({REPORT_FORM}) '
        f'or in [Discord]({DISCORD}).**',
        '',
        f'This page lists the games with log reports, by CUSA ID. It combines the v{release} audit '
        '([compatibility evidence](compatibility-evidence.json)) and later reports, including 2.37 beta builds '
        '([update](compatibility-evidence-update.json)). For each console the newest VCFG version wins.',
        'For the full audit and the known limits, read [COMPATIBILITY.md](COMPATIBILITY.md).',
        'A game that is not listed has no report. This does not mean that it fails.',
        '',
        'This file is generated. To update it, run `python tools/compat_table.py`.',
        '',
        '## What the symbols mean',
        '',
    ]
    for word, meaning in LEGEND:
        lines.append(f'- {EMOJI[word]} **{word}**: {meaning}')
    lines += [
        f'- **{NOT_TESTED}**: No report from this console model.',
        '',
        'Each result is for the exact CUSA ID only, not for other regions of the same game.',
        'If the logs do not show the console model, the result is shown in both console columns.',
        'FPS is the game frame rate before and the output frame rate with frame generation, '
        'from the logs. "-" means not measured.',
        '',
        '## Games',
        '',
        '| ' + ' | '.join(header) + ' |',
        '|' + '---|' * len(header),
    ]
    for r in rows:
        fps = f"{r['fps'][0]} -> {r['fps'][1]}" if r['fps'] else '-'
        tested = r['version'] + (f" ({r['date']})" if r['date'] else '')
        row = [(names or {}).get(r['cusa']) or '-', r['cusa'],
               _label(r['columns']['Base/Slim']), _label(r['columns']['Pro']),
               fps, tested, r['note'] or '-']
        lines.append('| ' + ' | '.join(_cell(c) for c in row) + ' |')
    return '\n'.join(lines) + '\n'


def load_json(path, required=True):
    path = pathlib.Path(path)
    if not required and not path.is_file():
        return None
    return json.loads(path.read_text(encoding='utf-8'))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--evidence', default=str(DEFAULT_EVIDENCE))
    parser.add_argument('--update', default=str(DEFAULT_UPDATE))
    parser.add_argument('--titles', default=str(DEFAULT_TITLES))
    parser.add_argument('--out', default=str(DEFAULT_OUT))
    args = parser.parse_args(argv)

    evidence = load_json(args.evidence)
    update = load_json(args.update, required=False)
    names = load_titles(args.titles)
    text = render(evidence, names, update)
    out = pathlib.Path(args.out)
    with open(out, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(text)
    count = sum(1 for line in text.splitlines() if re.search(r'\| CUSA\d{5} \|', line))
    print(f'wrote {out} ({count} games)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
