#!/usr/bin/env python3
"""Validate the portable repository, or update its manifest after validation."""
from pathlib import Path
import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'study-kit'
MANIFEST = ROOT / 'PACKAGE_MANIFEST.json'
TEXT_EXTENSIONS = {'.md', '.py', '.json', '.jsonl', '.yaml', '.yml', '.txt'}
SKIP_PARTS = {'.git', '__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache',
              '.venv', 'venv', '_env', '.idea', '.vscode'}
SKIP_ROOTS = {'validation', 'tmp', 'dist', 'build', '_deployment', '_compressed'}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def repository_files():
    paths = []
    for path in ROOT.rglob('*'):
        relative = path.relative_to(ROOT)
        if any(part in SKIP_PARTS for part in relative.parts) or relative.parts[0] in SKIP_ROOTS:
            continue
        if relative.parts[:2] == ('study-kit', 'validation'):
            continue
        if path.is_symlink():
            raise ValueError('Repository payload must not contain symlinks: ' + relative.as_posix())
        if not path.is_file() or path == MANIFEST:
            continue
        paths.append(path)
    return sorted(paths, key=lambda p: p.relative_to(ROOT).as_posix())


def validate_links(path):
    value = path.read_text(encoding='utf-8')
    # Code fences illustrate commands and do not contain navigable prose links.
    value = re.sub(r'(?ms)^```[^\n]*\n.*?^```\s*$', '', value)
    for destination in re.findall(r'\[[^\]\n]+\]\(([^)\n]+)\)', value):
        destination = destination.strip().strip('<>')
        if re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:', destination):
            continue
        filename, _, fragment = destination.partition('#')
        target = (path.parent / filename).resolve() if filename else path
        if not target.is_relative_to(ROOT):
            raise ValueError(f'Local link escapes repository: {path.relative_to(ROOT)}: {destination}')
        if not target.exists():
            raise ValueError(f'Missing local link: {path.relative_to(ROOT)}: {destination}')
        if fragment.startswith('source-'):
            if 'id="' + fragment + '"' not in target.read_text(encoding='utf-8'):
                raise ValueError('Missing generated document anchor: ' + destination)


def inspect_sources(paths):
    entry = (SKILL / 'SKILL.md').read_text(encoding='utf-8')
    if not re.match(r'\A---\nname: study-kit\ndescription: .+\nmetadata:\n', entry):
        raise ValueError('Missing expected skill frontmatter')
    version_match = re.search(r'^  version: "([^"\n]+)"$', entry, re.M)
    if not version_match:
        raise ValueError('Missing quoted metadata.version')
    private_patterns = {
        'absolute machine path': r'(?<![A-Za-z])[A-Za-z]:[\\/]',
        'WeChat identity': r'wxid_[A-Za-z0-9_]+|xwechat_files',
        'API credential': r'\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b',
        'private key': r'-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----',
    }
    prohibited_parts = {'.dsh', '.codex', '.agents', '.aws', 'sessions', 'storages', 'backup'}
    prohibited_names = {'.study_kit_profile.md', '.study_kit_profile.json',
                        '.credentials.yaml', 'deployment.json', 'LIB_ROOT.txt'}
    markdown_count = 0
    for path in paths:
        relative = path.relative_to(ROOT)
        if any(part in prohibited_parts for part in relative.parts) or path.name in prohibited_names:
            raise ValueError('Local user/configuration artifact in public payload: ' + relative.as_posix())
        if path.suffix.lower() not in TEXT_EXTENSIONS and path.name not in {'.gitignore', '.gitattributes', 'LICENSE'}:
            raise ValueError('Unexpected binary or artifact: ' + relative.as_posix())
        raw = path.read_bytes()
        if raw.startswith(b'\xef\xbb\xbf') or b'\r' in raw:
            raise ValueError('Use UTF-8 without BOM and LF newlines: ' + relative.as_posix())
        text = raw.decode('utf-8')
        # This validator necessarily contains its own detection examples.
        if path != Path(__file__).resolve():
            for label, pattern in private_patterns.items():
                if re.search(pattern, text):
                    raise ValueError(f'{label} in {relative.as_posix()}')
        if path.suffix == '.md':
            markdown_count += 1
            validate_links(path)
        elif path.suffix == '.py':
            ast.parse(text, filename=str(relative))
        elif path.suffix == '.json':
            json.loads(text)
        elif path.suffix == '.jsonl':
            for line in text.splitlines():
                if line.strip():
                    json.loads(line)

    card_template = json.loads((SKILL / 'assets/course/复习/卡片库.json').read_text(encoding='utf-8'))
    if card_template != [] or (SKILL / 'assets/course/复习/复习日志.jsonl').read_bytes() != b'':
        raise ValueError('Public card templates must be empty')
    library_template = json.loads((SKILL / 'assets/library/.study-kit.json').read_text(encoding='utf-8'))
    if library_template != {'schema': 'study-kit.library.v1', 'created_at': None}:
        raise ValueError('Public library marker must be a blank template')
    return version_match[1], markdown_count


def inspect_generated(version):
    record = json.loads((ROOT / 'docs/book_manifest.json').read_text(encoding='utf-8'))
    if record['version'] != version:
        raise ValueError('Merged document version differs from SKILL.md')
    for source in record['source_files']:
        path = (SKILL / source['path']).resolve()
        if not path.is_relative_to(SKILL) or digest(path) != source['sha256']:
            raise ValueError('Stale or unsafe merged source: ' + source['path'])
    for field, path in [('book_sha256', ROOT / 'docs/技能书.md'),
                        ('flat_sha256', SKILL / 'study-kit.flat.md')]:
        if digest(path) != record[field]:
            raise ValueError('Stale generated output: ' + field)
    # Build outside the repository to prove that generation is reproducible.
    with tempfile.TemporaryDirectory(prefix='study-kit-build-') as folder:
        target = Path(folder)
        result = subprocess.run([sys.executable, '-X', 'utf8', '-B',
            str(SKILL / 'scripts/build_book.py'), '--output-directory', str(target),
            '--date', record['release_date']], capture_output=True, text=True, encoding='utf-8')
        if result.returncode:
            raise ValueError('Independent document build failed: ' + result.stdout + result.stderr)
        for source, rebuilt in [(ROOT / 'docs/技能书.md', target / '技能书.md'),
                                 (ROOT / 'docs/book_manifest.json', target / 'book_manifest.json'),
                                 (SKILL / 'study-kit.flat.md', target / 'study-kit.flat.md')]:
            if source.read_bytes() != rebuilt.read_bytes():
                raise ValueError('Independent build differs: ' + source.relative_to(ROOT).as_posix())
    return record['release_date'], len(record['source_files'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--update-manifest', action='store_true',
                        help='Update the public file manifest only after source/build checks pass')
    args = parser.parse_args()
    paths = repository_files()
    version, markdown_count = inspect_sources(paths)
    date, source_count = inspect_generated(version)
    expected_files = [{'path': p.relative_to(ROOT).as_posix(), 'sha256': digest(p),
                       'bytes': p.stat().st_size} for p in paths]
    data = {'name': 'study-kit', 'version': version, 'release_date': date,
            'manifest_scope': 'All public repository files except this manifest and ignored runtime files.',
            'files': expected_files}
    if args.update_manifest:
        MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    else:
        actual = json.loads(MANIFEST.read_text(encoding='utf-8'))
        if actual != data:
            raise ValueError('Repository manifest is stale; review changes and use --update-manifest')
    print(json.dumps({'version': version, 'repository_files': len(paths) + 1,
                      'markdown_documents': markdown_count, 'book_sources': source_count,
                      'local_links': 'passed', 'python_syntax': 'passed',
                      'template_data': 'blank', 'public_payload_scan': 'passed',
                      'independent_build_byte_identical': True, 'manifest': 'updated' if args.update_manifest else 'passed'},
                     ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, UnicodeError, KeyError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
