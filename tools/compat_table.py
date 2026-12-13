"""Generate the player-facing compatibility table.

Reads docs/compatibility-evidence.json and writes docs/COMPATIBILITY_PLAYERS.md.
If docs/cusa_titles.json exists ({"CUSA12345": "Name", ...}), a Name column is added.
Python 3 standard library only.

Usage: python tools/compat_table.py [--evidence PATH] [--titles PATH] [--out PATH]
"""
import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_EVIDENCE = ROOT / 'docs' / 'compatibility-evidence.json'
DEFAULT_TITLES = ROOT / 'docs' / 'cusa_titles.json'
DEFAULT_OUT = ROOT / 'docs' / 'COMPATIBILITY_PLAYERS.md'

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
    (NOT_TESTED, 'No report from this console model.'),
]


def plain_status(status):
    """Map an audit status to plain words. Unknown statuses are an error, not a guess."""
    try:
        return PLAIN_STATUS[status]
    except KeyError:
        raise ValueError(f'unknown compatibility status: {status!r}') from None


def _version_key(version):
    parts = []
    for part in str(version).split('.'):
        parts.append(int(part) if part.isdigit() else -1)
    return parts


def last_version(title, fallback):
    versions = [e.get('version') for e in title.get('evidence', []) if e.get('version')]
    if not versions:
        return fallback
    return max(versions, key=_version_key)


def console_columns(title):
    """Return (base_slim, pro) cells for one title."""
    status = plain_status(title['status'])
    if status == UNSUPPORTED:
        return status, status
    hardware = str(title.get('hardware', 'unknown'))
    models = {part.strip().lower() for part in hardware.split('/')}
    if 'unknown' in models or not models & {'base', 'slim', 'pro'}:
        # The console model was not recorded: the result may come from either model.
        return status, status
    base = status if models & {'base', 'slim'} else NOT_TESTED
    pro = status if 'pro' in models else NOT_TESTED
    return base, pro


def load_titles(path):
    path = pathlib.Path(path)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'{path}: expected an object that maps CUSA IDs to names')
    return {str(k): str(v) for k, v in data.items()}


def _cell(text):
    return str(text).replace('|', r'\|').replace('\n', ' ')


def render(evidence, names=None):
    meta = evidence.get('meta', {})
    release = str(meta.get('release', '?'))
    titles = sorted(evidence.get('titles', []), key=lambda t: t['title_id'])

    header = ['CUSA'] + (['Name'] if names is not None else []) + \
             ['Base/Slim', 'Pro', 'Status', 'Last tested VCFG version']
    lines = [
        '<!-- Generated file. Do not edit by hand. -->',
        '<!-- Regenerate: python tools/compat_table.py -->',
        '',
        f'# Game compatibility (VCFG v{release})',
        '',
        'This page lists the games with log reports for the current release, by CUSA ID.',
        'It is made from the [compatibility evidence](compatibility-evidence.json).',
        'For the full audit and the known limits, read [COMPATIBILITY.md](COMPATIBILITY.md).',
        '',
        'This file is generated. To update it, run `python tools/compat_table.py`.',
        '',
        '**Not listed? Test it and report in [Discord](https://discord.gg/ARjeXpZAk) '
        'or with the [issue form](https://github.com/Melnikoff07/vcfg/issues/new/choose).**',
        'A game that is not listed has no report for this release. This does not mean that it fails.',
        '',
        '## What the words mean',
        '',
    ]
    for word, meaning in LEGEND:
        lines.append(f'- **{word}**: {meaning}')
    lines += [
        '',
        'Each result is for the exact CUSA ID only, not for other regions of the same game.',
        'If the logs do not show the console model, the result is shown in both console columns.',
        '',
        '## Games',
        '',
        '| ' + ' | '.join(header) + ' |',
        '|' + '---|' * len(header),
    ]
    for title in titles:
        cusa = title['title_id']
        base, pro = console_columns(title)
        row = [cusa]
        if names is not None:
            row.append(names.get(cusa, ''))
        row += [base, pro, plain_status(title['status']), last_version(title, release)]
        lines.append('| ' + ' | '.join(_cell(c) for c in row) + ' |')
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--evidence', default=str(DEFAULT_EVIDENCE))
    parser.add_argument('--titles', default=str(DEFAULT_TITLES))
    parser.add_argument('--out', default=str(DEFAULT_OUT))
    args = parser.parse_args(argv)

    evidence = json.loads(pathlib.Path(args.evidence).read_text(encoding='utf-8'))
    names = load_titles(args.titles)
    text = render(evidence, names)
    out = pathlib.Path(args.out)
    with open(out, 'w', encoding='utf-8', newline='\n') as stream:
        stream.write(text)
    print(f'wrote {out} ({len(evidence.get("titles", []))} titles)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
