#!/usr/bin/env python3
"""Build the human skill book and flat prompt from the current skill sources."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import re

ROOT = Path(__file__).resolve().parents[1]
REFS = ['user_profile','onboarding','library','teach','quiz','review','exam','quickref','notes','note_refine','weekly','video_course','academic_integrity','papers','research','thesis','connections','tools']

def sha(data):
    return hashlib.sha256(data).hexdigest()

def body(path):
    text = path.read_text(encoding='utf-8-sig')
    if path.name == 'SKILL.md':
        text = re.sub(r'\A---\n.*?\n---\n', '', text, count=1, flags=re.S)
    return text.strip()

def anchor(path):
    return 'source-' + sha(path.relative_to(ROOT).as_posix().encode('utf-8'))[:12]

def render(path, included, output_directory):
    text = body(path)
    def change(match):
        label, destination = match.groups()
        if re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*:', destination) or destination.startswith('#'):
            return match.group(0)
        raw = destination.split('#', 1)[0]
        target = (path.parent / raw).resolve()
        if target in included:
            destination = '#' + anchor(target)
        elif target.exists():
            destination = os.path.relpath(target, output_directory).replace('\\','/')
            if ' ' in destination:
                destination = '<' + destination + '>'
        return '[' + label + '](' + destination + ')'
    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', change, text)
    lines, fence = [], None
    for line in text.splitlines():
        mark = re.match(r'^\s*(`{3,}|~{3,})', line)
        if mark:
            token = mark.group(1)[0]
            if fence is None:
                fence = token
            elif fence == token:
                fence = None
            lines.append(line)
        elif fence is None and re.match(r'^#{1,6} ', line):
            count = len(line) - len(line.lstrip('#'))
            lines.append('#' * min(6,count+2) + line[count:])
        else:
            lines.append(line)
    return '\n'.join(lines)

def compose(paths, output_directory, title, intro):
    included = {p.resolve() for p in paths}
    toc = '\n'.join('- [' + p.relative_to(ROOT).as_posix() + '](#' + anchor(p) + ')' for p in paths)
    pieces = [title, intro, '## 内容索引\n\n' + toc]
    for path in paths:
        pieces.append('<a id="' + anchor(path) + '"></a>\n\n## ' + path.relative_to(ROOT).as_posix() + '\n\n' + render(path,included,output_directory))
    return '\n\n'.join(pieces).rstrip() + '\n'

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-directory', required=True)
    parser.add_argument('--flat-output')
    parser.add_argument('--date', default='2026-11-15')
    parser.add_argument('--overwrite', action='store_true', help='Explicitly replace previously generated outputs')
    args = parser.parse_args()
    output = Path(args.output_directory).expanduser().resolve()
    flat = Path(args.flat_output).expanduser().resolve() if args.flat_output else output/'study-kit.flat.md'
    book = output/'技能书.md'
    manifest = output/'book_manifest.json'
    entry = ROOT/'SKILL.md'
    version_match = re.search(r'^  version: "([^"\n]+)"$',entry.read_text(encoding='utf-8'),re.M)
    if not version_match:
        raise SystemExit('Missing quoted metadata.version in SKILL.md')
    version = version_match.group(1)
    paths = [entry]+[ROOT/'references'/(name+'.md') for name in REFS]+sorted((ROOT/'assets').rglob('*.md'))
    book_paths = [ROOT/'用户简明说明.md',ROOT/'IMPORT.md']+paths
    missing = [str(p) for p in book_paths if not p.is_file()]
    if missing:
        raise SystemExit('Missing source files: '+', '.join(missing))
    if len({book,flat,manifest}) != 3:
        raise SystemExit('Generated outputs must have different paths')
    source_paths = {p.resolve() for p in book_paths}
    if any(p in source_paths for p in (book,flat,manifest)):
        raise SystemExit('Output cannot overwrite skill source')
    for path in (book,flat,manifest):
        if path.exists() and not args.overwrite:
            raise SystemExit('Output exists; choose a new directory or explicitly pass --overwrite: '+str(path))
    header = f'版本：{version}。发布日期：{args.date}。'
    book_text = compose(book_paths,output,'# study-kit 技能书',header+'\n\n由用户简明说明、使用指南、技能入口、按需细则与全部 Markdown 模板生成。首次使用先看简明说明，详细场景见IMPORT。模板是格式资源，空白或“待补”不表示用户已完成学习。工具脚本在技能包 scripts/，测试与使用记录另见验证报告。')
    flat_text = compose(paths,flat.parent,'# study-kit 单文件技能 · '+version,header+'\n\n这是入口、细则与模板的合并提示词。按当前任务使用必要部分，不因全文已加载而运行所有流程。宿主没有文件/执行能力时，在当前对话帮助并给接续摘要；下列脚本命令只有真实提供相应脚本和执行工具时才可使用。')
    book_bytes, flat_bytes = book_text.encode('utf-8'), flat_text.encode('utf-8')
    data = {'version':version,'release_date':args.date,'source_files':[{'path':p.relative_to(ROOT).as_posix(),'sha256':sha(p.read_bytes())} for p in book_paths],'book_sha256':sha(book_bytes),'flat_sha256':sha(flat_bytes)}
    for path,content in ((book,book_bytes),(flat,flat_bytes),(manifest,(json.dumps(data,ensure_ascii=False,indent=2)+'\n').encode('utf-8'))):
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open('wb' if args.overwrite else 'xb') as stream:
            stream.write(content)
    print(json.dumps({'version':version,'book':str(book),'flat':str(flat),'manifest':str(manifest),'source_count':len(book_paths)},ensure_ascii=False,indent=2))

if __name__ == '__main__':
    main()
