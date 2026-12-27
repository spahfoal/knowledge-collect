"""웹 조각을 이미 있는 노트에 붙인다.

노트 맨 아래에 표시로 감싼 칸 하나를 두고 그 칸만 다시 쓴다. 사람이 쓴 글은 바꾸지 않는다.
연결은 ledger.sqlite의 attach 표에 쌓인다.

  python collector.py "<주제>" nodes 낱말 ...   붙일 만한 노트 찾기
  python collector.py "<주제>" attach          matches.json의 연결을 더하고 모든 칸을 다시 쓴다
"""
import datetime as dt
import json
import os
import re
from pathlib import Path

from collector import ROOT, VAULT, WORK, ledger, write_map

BEGIN = '%% 웹 조각 시작: 지식수집기가 다시 쓰는 칸이에요 %%'
END = '%% 웹 조각 끝 %%'
BLOCK = re.compile(r'\n*' + re.escape(BEGIN) + r'.*?' + re.escape(END) + r'\n*', re.S)
PER_NOTE = 40


def read(path: Path) -> str:
    return path.read_bytes().decode('utf-8')


def notes():
    """Every note of the vault but the collected ones and hidden folders."""
    for f in sorted(VAULT.rglob('*.md')):
        parts = f.relative_to(VAULT).parts
        if parts[0] != ROOT.name and not any(p.startswith('.') for p in parts):
            yield f


def note_path(name: str) -> Path | None:
    """The note a match names by its path in the vault; None when there is none, or it lies outside."""
    f = (VAULT / (name if name.endswith('.md') else name + '.md')).resolve()
    inside = f.is_relative_to(VAULT.resolve()) and not f.is_relative_to(ROOT.resolve())
    return f if inside and f.is_file() else None


def put(path: Path, lines: list[str]) -> bool:
    """Replace only our block at the end of the note; returns whether the file changed."""
    old = read(path)
    text = old.replace('\r\n', '\n')
    if not lines and BEGIN not in text:
        return False
    new = BLOCK.sub('\n', text).rstrip() + ('\n\n' + '\n'.join([BEGIN, *lines, END]) if lines else '') + '\n'
    if '\r\n' in old:
        new = new.replace('\n', '\r\n')
    if new == old:
        return False
    tmp = path.with_suffix('.md.tmp')
    tmp.write_bytes(new.encode('utf-8'))
    os.replace(tmp, path)
    return True


def find(words: list[str]) -> None:
    """Notes that hold any of the words, best first; a word in the name counts three times."""
    rows = []
    for f in notes():
        try:
            text = BLOCK.sub('\n', read(f).replace('\r\n', '\n'))
        except UnicodeDecodeError:
            continue
        name, low = f.stem.casefold(), text.casefold()
        hit = [w for w in words if w.casefold() in name or w.casefold() in low]
        if hit:
            body = re.sub(r'\A---\n.*?\n---\n', '', text, flags=re.S)
            rows.append((sum(3 if w.casefold() in name else 1 for w in hit), f, hit, ' '.join(body.split())[:300]))
    for _, f, hit, first in sorted(rows, key=lambda r: -r[0])[:25]:
        print(f"{f.relative_to(VAULT).with_suffix('').as_posix()} | {' '.join(hit)}\n   {first}")
    print(f'{len(rows)}곳 가운데 {min(25, len(rows))}곳')


def main() -> None:
    con = ledger()
    pieces = {r[0]: Path(r[1]) for r in con.execute('SELECT name, path FROM pieces')}
    if (WORK / 'matches.json').is_file():
        # A16 → name of the written note; an older piece is given by its name
        stems = json.loads((WORK / 'stems.json').read_text(encoding='utf-8'))
        today = dt.date.today().isoformat()
        with con:
            for m in json.loads((WORK / 'matches.json').read_text(encoding='utf-8')):
                stem, note = stems.get(m['piece'], m['piece']), note_path(m['node'])
                if stem not in pieces or not note:
                    print('조각이나 노트가 없어 건너뜀', m['piece'], '→', m['node'])
                    continue
                con.execute('INSERT OR REPLACE INTO attach VALUES(?,?,?,?,?)', (
                    stem, note.relative_to(VAULT.resolve()).with_suffix('').as_posix(), m['kind'], ' '.join(m['why'].split()), today))
    want, homes, shown, over = {}, {}, {}, []
    for piece, node, kind, why in con.execute('SELECT piece,node,kind,why FROM attach ORDER BY made DESC, rowid'):
        note = note_path(node)
        if piece not in pieces or not note:
            continue
        topic = pieces[piece].parts[-3]
        if shown.get((node, topic), 0) >= PER_NOTE:  # per topic, so a new topic does not hide an older one's pieces
            over.append(f'{node} ← {piece}')
            continue
        shown[node, topic] = shown.get((node, topic), 0) + 1
        want.setdefault(note, ['### 바깥에서 들어온 것', '웹에서 모은 새 정보예요. 쓰기 전에 조각의 출처와 날짜를 봐요.']).append(
            f'- **{kind}** [[{ROOT.name}/{topic}/조각/{piece}|{piece}]] — {why}')
        homes.setdefault(piece, []).append(f'- [[{node}]] · {kind} — {why}')
    had = {f.resolve() for f in notes() if BEGIN.encode() in f.read_bytes()}
    changed = sum(put(f, want.get(f, [])) for f in set(want) | had)
    for piece, lines in homes.items():
        f = pieces[piece]
        if not f.is_file():
            continue
        t = re.sub(r'\n## 붙은 곳\n.*?(?=\n\[\[00 )', '', f.read_text(encoding='utf-8'), flags=re.S)
        f.write_text(re.sub(r'\n(?=\[\[00 )', lambda _: '\n## 붙은 곳\n' + '\n'.join(lines) + '\n\n', t, count=1), encoding='utf-8')
    for root in sorted({p.parents[1] for p in pieces.values() if p.is_file()}):
        write_map(root)
    if over:
        print(f'한 노트에 주제마다 {PER_NOTE}개를 넘어 안 보이는 연결:', *over, sep='\n  ')
    print(f'연결 {sum(map(len, homes.values()))}개 · 노트 {len(want)}곳 · 바뀐 노트 {changed}개')
