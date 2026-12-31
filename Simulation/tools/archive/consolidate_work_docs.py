"""One-time documentation migration; preserves old text and retargets local links."""
from pathlib import Path
import hashlib
import json
import os
import re
import shutil

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / 'Simulation/docs'
ARCHIVE = DOCS / 'archive'
if (ARCHIVE / 'migration-index.json').exists():
    raise SystemExit('Documentation migration already completed; do not run twice.')
NAMES = ['01_目標與已確認決策.md', '02_架構與資料規格.md', '03_操作驗收與故障處理.md']

def guarded(path):
    path.resolve().relative_to(ROOT.resolve())
    return path

mapping = {p: ARCHIVE / p.name for p in DOCS.glob('*.md') if p.name != 'SOURCE_CREDITS.md'}
for name in ['總架構與流程.md', '研究狀態與參考文件.md', '相關研究筆記.md']:
    p = ROOT / name
    if p.exists():
        mapping[p] = ARCHIVE / 'root' / name
snapshots = [ROOT / 'README.md', ROOT / 'CONTEXT.md', ROOT / 'Simulation/README.md']
records = []
for source in snapshots:
    if source.exists():
        dest = ARCHIVE / 'root' / ('Simulation_README.md' if source.parent.name == 'Simulation' else source.name)
        guarded(dest).parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            raise RuntimeError(f'Archive already exists: {dest}')
        shutil.copy2(source, dest)
        records.append({'source':str(source.relative_to(ROOT)), 'archive':str(dest.relative_to(ROOT)), 'sha256_before':hashlib.sha256(source.read_bytes()).hexdigest()})

# Resolve Markdown links at their old location, then rewrite relative to the new one.
link_re = re.compile(r'(?<!!)(\[[^\]\n]+\]\()([^\n)]+)(\))')
def rewrite(text, old, new):
    def replace(match):
        target = match.group(2)
        if target.startswith(('#', 'http:', 'https:', 'mailto:', 'app:', 'thread:', 'codex:', '/')):
            return match.group(0)
        bare = target.strip('<>')
        path, sep, fragment = bare.partition('#')
        resolved = (old.parent / path).resolve()
        destination = mapping.get(resolved, resolved)
        if destination == resolved and old.parent == new.parent:
            return match.group(0)
        relative = os.path.relpath(destination, new.parent).replace('\\', '/')
        return match.group(1) + relative + (sep + fragment if sep else '') + match.group(3)
    return link_re.sub(replace, text)

for source, dest in mapping.items():
    guarded(source); guarded(dest)
    content = source.read_text(encoding='utf-8-sig')
    records.append({'source':str(source.relative_to(ROOT)), 'archive':str(dest.relative_to(ROOT)), 'sha256_before':hashlib.sha256(source.read_bytes()).hexdigest()})
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise RuntimeError(f'Archive already exists: {dest}')
    shutil.move(str(source), str(dest))
    banner = '> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。\n\n'
    dest.write_text(banner + rewrite(content, source, dest), encoding='utf-8')

links = '\n'.join(f'{i}. [{name[3:-3]}]({name})' for i, name in enumerate(NAMES, 1))
(ROOT / 'README.md').write_text('# BASTION\n\n工作前只需依序讀三份現行文件：\n\n' + links + '\n\n歷史研究／版本報告在 `Simulation/docs/archive/`；授權來源與驗收 JSON 保留專用路徑，不是平行工作計畫。\n', encoding='utf-8')
(ROOT / 'Simulation/README.md').write_text('# Simulation 工作入口\n\n' + '\n'.join(f'{i}. [{name[3:-3]}](../{name})' for i, name in enumerate(NAMES,1)) + '\n\n執行命令與最新驗收見 03；舊專題只在需要追溯時查 `docs/archive/`。\n', encoding='utf-8')
(ROOT / 'CONTEXT.md').write_text('# Domain context\n\n現行術語、WorldState／Observation／Estimate、資訊權限、座標與資料契約已整合到 [02 架構與資料規格](02_架構與資料規格.md)。不再维护第二份領域定義。\n', encoding='utf-8')
agents = ROOT / 'AGENTS.md'
original = agents.read_text(encoding='utf-8-sig')
agents.write_text('# Required reading before work\n\nRead these three current documents in order before planning, implementation, or asking requirements questions:\n\n' + links + '\n\nThese are the only authoritative working-document entry points. Keep requirements in 01, architecture/data in 02, operations/verification/failure handling in 03. All 50 observer views are already confirmed; a single-view pilot does not change that requirement. Do not re-ask settled decisions. Archived plans are historical evidence, not active task lists. Consult source credits, schemas and detailed evidence only for the relevant work. Preserve the research router below.\n\n' + original, encoding='utf-8')

# Update current tracked Markdown and source references without touching generated assets.
import subprocess
tracked = subprocess.check_output(['git','ls-files','-z'], cwd=ROOT).decode('utf-8').split('\0')
changes = 0
for entry in tracked:
    p = ROOT / entry
    if not entry or not p.is_file() or p.suffix not in {'.md','.py','.ps1','.cpp','.h','.json','.toml'}:
        continue
    if 'archive' in p.parts or any(part in p.parts for part in ['outputs','dist','.setup-cache','validation']):
        continue
    try:
        old = p.read_text(encoding='utf-8-sig')
    except UnicodeError:
        continue
    new = rewrite(old, p, p) if p.suffix == '.md' else old
    for source, dest in mapping.items():
        # Explicit repo-relative prose/source paths (including runtime docstrings).
        source_rel = source.relative_to(ROOT).as_posix()
        dest_rel = dest.relative_to(ROOT).as_posix()
        new = new.replace(source_rel, dest_rel)
        if source.parent == DOCS:
            new = re.sub(r'(?<!archive/)docs/' + re.escape(source.name), 'docs/archive/' + source.name, new)
    if new != old:
        p.write_text(new, encoding='utf-8')
        changes += 1
audit = {'mandatory_documents':NAMES,'preserved_documents':records,'retargeted_current_files':changes,'source_credits_kept':(DOCS/'SOURCE_CREDITS.md').exists()}
(ARCHIVE / 'migration-index.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
print(json.dumps({'archived':len(mapping),'snapshots':len(snapshots),'retargeted':changes,'source_credits_kept':audit['source_credits_kept']},ensure_ascii=False))
