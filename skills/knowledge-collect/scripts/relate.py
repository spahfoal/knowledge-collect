"""웹 조각끼리 잇는다. 주제가 달라도 잇는다.

  python collector.py "<주제>" relate   이 주제의 조각마다 모든 주제에서 닮은 조각을 뽑는다 → relate.json
  python collector.py "<주제>" link     links.json([{"a": 조각, "b": 조각, "why": "왜 이어지는지"}])을 양쪽 노트에 쓴다

연결은 ledger.sqlite의 links 표에 쌓이고, 노트에서는 "## 이어지는 조각" 칸만 바뀐다. 이미 있던 연결은 지우지 않는다.
"""
import collections
import datetime as dt
import json
import math
import os
import re
import time
from pathlib import Path

from collector import TOPIC, WORK, ledger

HEAD = '## 이어지는 조각\n'
NEAR, OWN = 7, 4  # candidates per piece: from the other topics, from this topic


def notes() -> dict[str, dict]:
    out = {}
    for name, path in ledger().execute('SELECT name, path FROM pieces'):
        f = Path(path)
        if not f.is_file():
            continue
        t = f.read_text(encoding='utf-8')
        if HEAD not in t:
            continue
        tags = re.findall(r'(?m)^  - "(.+)"$', t.split('\n---\n', 1)[0])
        body = t.split('\n# ', 1)[1].split('\n> ', 1)[0]
        out[name] = {'topic': f.parts[-3], 'path': f, 'body': body, 'blob': f"{name} {name} {' '.join(tags)} {' '.join(tags)} {body}",
                     'links': set(re.findall(r'(?m)^- \[\[([^\]|]+)', t.split(HEAD, 1)[1].split('\n\n', 1)[0]))}
    return out


def grams(s: str) -> collections.Counter:
    """Two-letter pieces of Hangul words and whole words of other letters: no word splitter is needed for Korean."""
    out = collections.Counter()
    for w in re.findall(r'[가-힣]+|[a-z]+|\d+(?:\.\d+)?', s.casefold()):
        out.update([w[i:i + 2] for i in range(len(w) - 1)] if '가' <= w[0] <= '힣' else [w])
    return out


def relate() -> None:
    all_ = notes()
    tf = {n: grams(p['blob']) for n, p in all_.items()}
    df = collections.Counter(g for c in tf.values() for g in c)
    vec, where = {}, collections.defaultdict(list)
    for n, c in tf.items():
        v = {g: (1 + math.log(k)) * math.log(len(tf) / df[g]) for g, k in c.items() if df[g] > 1}
        size = math.sqrt(sum(x * x for x in v.values())) or 1
        vec[n] = {g: x / size for g, x in v.items()}
        for g, x in vec[n].items():
            where[g].append((n, x))
    out, seen = [], set()
    for n, p in all_.items():
        if p['topic'] != TOPIC:
            continue
        score = collections.Counter()
        for g, x in vec[n].items():
            for m, y in where[g]:
                score[m] += x * y
        left = {True: OWN, False: NEAR}
        rows = []
        for m, s in score.most_common():
            own = all_[m]['topic'] == TOPIC
            if m == n or s < .1 or not left[own] or (m in p['links'] and n in all_[m]['links']) or frozenset((n, m)) in seen:
                continue
            left[own] -= 1
            seen.add(frozenset((n, m)))
            rows.append({'name': m, 'topic': all_[m]['topic'], 'score': round(s, 2)})
        if rows:
            out.append({'piece': n, 'body': p['body'], 'near': rows})
    (WORK / 'relate.json').write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f"살펴볼 조각 {len(out)}개 · 짝 {sum(len(r['near']) for r in out)}개",
          dict(collections.Counter(x['topic'] for r in out for x in r['near'])))


def link() -> None:
    all_, today, con = notes(), dt.date.today().isoformat(), ledger()
    with con:
        con.execute('CREATE TABLE IF NOT EXISTS links(a TEXT, b TEXT, why TEXT, made TEXT, PRIMARY KEY(a, b))')
        if (WORK / 'links.json').is_file():
            for x in json.loads((WORK / 'links.json').read_text(encoding='utf-8')):
                a, b = sorted((x['a'], x['b']))
                if a == b or a not in all_ or b not in all_:
                    print('없는 조각이라 건너뜀', x['a'][:40], '↔', x['b'][:40])
                    continue
                con.execute('INSERT OR REPLACE INTO links VALUES(?,?,?,?)', (a, b, ' '.join(x['why'].split()), today))
    why = collections.defaultdict(dict)
    for a, b, w in con.execute('SELECT a, b, why FROM links ORDER BY made, rowid'):
        if a in all_ and b in all_:
            why[a][b] = why[b][a] = w
    for n, p in all_.items():  # links the writers of pieces chose; they had no reason written, and some ran one way only
        for m in sorted(p['links']):
            if m in all_ and m != n:
                why[n].setdefault(m, '')
                why[m].setdefault(n, '')
    changed = 0
    for n, p in all_.items():
        t = p['path'].read_text(encoding='utf-8')
        head, rest = t.split(HEAD, 1)
        lines = [f'- [[{m}]]' + (f" ({all_[m]['topic']})" if all_[m]['topic'] != p['topic'] else '') + (f' — {w}' if w else '')
                 for m, w in sorted(why[n].items(), key=lambda x: (not x[1], all_[x[0]]['topic'] != p['topic'], x[0]))] or ['- 아직 없음']
        new = head + HEAD + '\n'.join(lines) + '\n\n' + rest.split('\n\n', 1)[1]
        if new != t:
            tmp = p['path'].with_suffix('.md.tmp')
            tmp.write_text(new, encoding='utf-8')
            for wait in (.2, .5, 1, 2, 0):  # Windows refuses for a moment while the indexer or Obsidian reads the note
                try:
                    os.replace(tmp, p['path'])
                    break
                except PermissionError:
                    if not wait:
                        raise
                    time.sleep(wait)
            changed += 1
    pairs = {frozenset((a, b)) for a, d in why.items() for b in d}
    far = sum(len({all_[x]['topic'] for x in q}) == 2 for q in pairs)
    print(f'조각끼리 연결 {len(pairs)}쌍(다른 주제끼리 {far}쌍) · 바뀐 노트 {changed}개 · 이 주제에서 이어진 데 없는 조각 '
          f"{sum(not why[n] for n, p in all_.items() if p['topic'] == TOPIC)}개")
