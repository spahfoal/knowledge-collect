"""웹 지식수집기. 주제마다 작업 폴더와 지도를 따로 둔다.

  KNOWLEDGE_VAULT  조각 노트를 쓸 마크다운 폴더(Obsidian 보관함 등). 꼭 정해야 한다. 노트는 그 안 "웹 조사/<주제>"에 쓴다
  KNOWLEDGE_HOME   작업 폴더(work/<주제>)와 기록(ledger.sqlite)을 두는 곳. 기본은 ~/.knowledge-collect

  python collector.py "<주제>" search          work/<주제>/plan.json의 검색어와 주소로 후보를 모은다
  python collector.py "<주제>" gather --days 7  AI 소식 피드에서 새 글 후보를 모은다(주제 "AI 도구")
  python collector.py "<주제>" body ids.txt    고른 후보의 본문을 받는다
  python collector.py "<주제>" check           pieces_*.json을 합치고 근거 문장이 본문에 있는지 본다 → pieces.json
  python collector.py "<주제>" verify          Gemini가 조각과 본문을 맞춰 본다 → verdict.json
  python collector.py "<주제>" fix             fixes.json을 반영한다 → final.json
  python collector.py "<주제>" write           조각 노트와 지도를 쓴다
  python collector.py "<주제>" relate          다른 주제까지 모든 조각에서 닮은 짝을 뽑는다 → relate.json
  python collector.py "<주제>" link            links.json대로 조각끼리 양쪽으로 잇는다
  python collector.py "<주제>" nodes 낱말 ...   붙일 만한 노트를 찾는다
  python collector.py "<주제>" attach          matches.json대로 노트에 붙인다

모으기와 본문 받기에는 AI를 쓰지 않는다. 한 번 본 주소와 남긴 조각은 ledger.sqlite에 적는다.
웹에서 받은 글은 자료일 뿐이며, 이 프로그램은 그 안의 무엇도 실행하지 않는다.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup
from lxml import etree

if not os.environ.get('KNOWLEDGE_VAULT'):
    raise SystemExit('KNOWLEDGE_VAULT에 조각 노트를 쓸 폴더를 정해 주세요. 예: export KNOWLEDGE_VAULT="$HOME/notes"')
VAULT = Path(os.environ['KNOWLEDGE_VAULT']).expanduser().resolve()
ROOT = VAULT / '웹 조사'
HOME = Path(os.environ.get('KNOWLEDGE_HOME') or '~/.knowledge-collect').expanduser().resolve()
TOPIC = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith('-') else ''
WORK = HOME / 'work' / TOPIC
UA = {'User-Agent': 'Mozilla/5.0 (compatible; feed-reader)'}
MAX_BYTES = 4_000_000

FEEDS = {
    'GeekNews': 'https://news.hada.io/rss/news',
    'OpenAI': 'https://openai.com/news/rss.xml',
    'DeepMind': 'https://deepmind.google/blog/rss.xml',
    'Google AI': 'https://blog.google/technology/ai/rss/',
    'Hugging Face': 'https://huggingface.co/blog/feed.xml',
    'Simon Willison': 'https://simonwillison.net/atom/everything/',
    'Latent Space': 'https://www.latent.space/feed',
    'GitHub Blog': 'https://github.blog/ai-and-ml/feed/',
    'Lobsters': 'https://lobste.rs/t/ai.rss',
    'TechCrunch': 'https://techcrunch.com/category/artificial-intelligence/feed/',
    'Import AI': 'https://importai.substack.com/feed',
    'Interconnects': 'https://www.interconnects.ai/feed',
    'AI타임스': 'https://www.aitimes.com/rss/allArticle.xml',
    'PyTorch KR': 'https://discuss.pytorch.kr/c/news/14.rss',
}
ANTHROPIC = ('https://www.anthropic.com/news', 'https://www.anthropic.com/engineering')
HN_QUERIES = ('AI agent', 'LLM', 'Claude', 'GPT', 'Gemini', 'MCP', 'RAG', 'coding agent', 'local model', 'automation')
GITHUB_TOPICS = ('ai-agents', 'llm', 'mcp', 'claude-code', 'rag', 'automation')


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def canon(url: str) -> str:
    """Same page, same key: drop tracking parameters, the fragment, www. and a trailing slash."""
    s = urlsplit(url.strip())
    q = [(k, v) for k, v in parse_qsl(s.query) if not k.lower().startswith(('utm_', 'ref', 'fbclid', 'gclid'))]
    host = s.netloc.lower().removeprefix('www.')
    return urlunsplit(('https', host, s.path.rstrip('/'), urlencode(q), ''))


def ident(url: str) -> str:
    return hashlib.sha1(canon(url).encode()).hexdigest()[:10]


def ledger() -> sqlite3.Connection:
    HOME.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(HOME / 'ledger.sqlite')
    con.execute('CREATE TABLE IF NOT EXISTS seen(id TEXT PRIMARY KEY, url TEXT, title TEXT, first_seen TEXT, state TEXT)')
    con.execute('CREATE TABLE IF NOT EXISTS pieces(name TEXT PRIMARY KEY, source TEXT, made TEXT, path TEXT)')
    con.execute('CREATE TABLE IF NOT EXISTS attach(piece TEXT, node TEXT, kind TEXT, why TEXT, made TEXT, PRIMARY KEY(piece, node))')
    return con


def plain(markup: str, limit: int = 400) -> str:
    text = BeautifulSoup(html.unescape(markup or ''), 'lxml').get_text(' ')
    return re.sub(r'\s+', ' ', text).strip()[:limit]


def when(text: str | None) -> dt.datetime | None:
    if not text:
        return None
    try:
        d = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        try:
            d = dt.datetime.fromisoformat(text.strip().replace('Z', '+00:00'))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def get(url: str, **kw) -> requests.Response:
    r = requests.get(url, headers=UA, timeout=30, **kw)
    r.raise_for_status()
    return r


def read_feed(name: str, url: str, since: dt.datetime) -> list[dict]:
    root = etree.fromstring(get(url).content, etree.XMLParser(recover=True, resolve_entities=False, no_network=True))
    out = []
    for e in root.iter('{*}item', '{*}entry'):
        def first(*tags):
            for t in tags:
                n = e.find('{*}' + t)
                if n is not None and (n.text or len(n)):
                    return ''.join(n.itertext())
            return ''
        link = first('link').strip()
        if not link:
            links = e.findall('{*}link')
            link = next((n.get('href') for n in links if n.get('rel') in (None, 'alternate')), '') or ''
        d = when(first('pubDate', 'published', 'updated', 'date'))
        if link and d and d >= since:
            out.append({'source': name, 'title': plain(first('title'), 200), 'url': link, 'date': d.date().isoformat(),
                        'summary': plain(first('description', 'summary', 'content', 'encoded'))})
    return out


def read_hn(query: str, since: dt.datetime) -> list[dict]:
    r = get('https://hn.algolia.com/api/v1/search', params={
        'query': query, 'tags': 'story', 'hitsPerPage': 30,
        'numericFilters': f'created_at_i>{int(since.timestamp())},points>60'}).json()
    return [{'source': 'Hacker News', 'title': h['title'], 'url': h.get('url') or
             f"https://news.ycombinator.com/item?id={h['objectID']}", 'date': h['created_at'][:10], 'score': h['points'],
             'summary': plain(h.get('story_text') or '')} for h in r['hits']]


def read_github(topic: str) -> list[dict]:
    born = (now() - dt.timedelta(days=30)).date().isoformat()
    r = get('https://api.github.com/search/repositories', params={
        'q': f'topic:{topic} created:>{born} stars:>150', 'sort': 'stars', 'per_page': 15}).json()
    return [{'source': 'GitHub 새 저장소', 'title': x['full_name'], 'url': x['html_url'], 'date': x['created_at'][:10],
             'score': x['stargazers_count'], 'summary': (x['description'] or '')[:400]} for x in r['items']]


def read_papers(since: dt.datetime) -> list[dict]:
    r = get('https://huggingface.co/api/daily_papers', params={'limit': 100}).json()
    out = []
    for x in r:
        p = x['paper']
        d = when(x.get('publishedAt') or p.get('publishedAt'))
        if d and d >= since and p.get('upvotes', 0) >= 15:
            out.append({'source': '논문(HF Daily)', 'title': p['title'], 'url': f"https://arxiv.org/abs/{p['id']}",
                        'date': d.date().isoformat(), 'score': p['upvotes'], 'summary': plain(p.get('summary', ''))})
    return out


def read_anthropic(url: str, since: dt.datetime) -> list[dict]:
    """The list page has no feed: each post is a card with a <time> and a link to /news/ or /engineering/."""
    soup = BeautifulSoup(get(url).text, 'lxml')
    out = {}
    for t in soup.find_all('time'):
        try:
            d = dt.datetime.strptime(t.get_text(strip=True), '%b %d, %Y').replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
        card, links = t, []
        while card.parent is not None and not links:
            card = card.parent
            links = [x for x in card.find_all('a', href=re.compile(r'^/(news|engineering|research)/(?!announcements$)[\w-]{12,}$'))]
        if d < since or not links or len({x['href'] for x in links}) > 1:
            continue
        title = max((x.get_text(' ', strip=True) for x in links), key=len) or links[0]['href'].rsplit('/', 1)[1]
        out[links[0]['href']] = {'source': 'Anthropic', 'title': title[:200], 'url': 'https://www.anthropic.com' +
                                 links[0]['href'], 'date': d.date().isoformat(), 'summary': ''}
    return list(out.values())


def gather(days: int) -> None:
    since = now() - dt.timedelta(days=days)
    jobs = {n: (read_feed, n, u, since) for n, u in FEEDS.items()}
    jobs |= {f'HN {q}': (read_hn, q, since) for q in HN_QUERIES}
    jobs |= {f'GitHub {t}': (read_github, t) for t in GITHUB_TOPICS}
    jobs |= {'논문': (read_papers, since)} | {u: (read_anthropic, u, since) for u in ANTHROPIC}
    found, failed = [], []
    with cf.ThreadPoolExecutor(8) as ex:
        futures = {ex.submit(f, *a): n for n, (f, *a) in jobs.items()}
        for fut in cf.as_completed(futures):
            try:
                found += fut.result()
            except Exception as e:  # one dead source must not stop the others; it is reported below
                failed.append(f'{futures[fut]}: {type(e).__name__} {str(e)[:120]}')
    con, fresh = ledger(), {}
    old = {r[0] for r in con.execute("SELECT id FROM seen WHERE state<>'candidate'")}
    for c in sorted(found, key=lambda c: -(c.get('score') or 0)):
        i = ident(c['url'])
        if i in old:
            continue
        if i in fresh:
            fresh[i]['also'] = sorted(set(fresh[i].get('also', [])) | {c['source']} - {fresh[i]['source']})
        else:
            fresh[i] = {'id': i, **c}
    rows = sorted(fresh.values(), key=lambda c: (c['source'], c['date']), reverse=True)
    save(rows)
    by = {}
    for c in rows:
        by[c['source']] = by.get(c['source'], 0) + 1
    print(f'후보 {len(rows)}건 (겹친 것 빼기 전 {len(found)}건)', json.dumps(by, ensure_ascii=False))
    for f in failed:
        print('못 받음', f)


def read_arxiv(query: str = '', ids: str = '') -> list[dict]:
    root = etree.fromstring(get('https://export.arxiv.org/api/query', params={'id_list': ids, 'max_results': 100} if ids else {
        'search_query': query, 'max_results': 60, 'sortBy': 'submittedDate', 'sortOrder': 'descending'}).content)
    one = lambda e, tag: re.sub(r'\s+', ' ', e.findtext('{*}' + tag) or '').strip()
    return [{'source': 'arXiv', 'title': one(e, 'title'), 'date': one(e, 'published')[:10], 'summary': one(e, 'summary')[:400],
             'url': re.sub(r'v\d+$', '', one(e, 'id')).replace('http:', 'https:')} for e in root.iter('{*}entry')]


def read_repos(query: str) -> list[dict]:
    r = get('https://api.github.com/search/repositories', params={'q': query, 'sort': 'stars', 'per_page': 15}).json()
    return [{'source': 'GitHub', 'title': x['full_name'], 'url': x['html_url'], 'date': x['created_at'][:10],
             'score': x['stargazers_count'], 'summary': (x['description'] or '')[:400]} for x in r['items']]


def search() -> None:
    """plan.json: {"groups": [...], "days": 730, "hn": [...], "arxiv": [...], "github": [...],
    "urls": [[source, title, url], ...]}  Dates come from arXiv or from the page itself, never from a guess."""
    plan = json.loads((WORK / 'plan.json').read_text(encoding='utf-8'))
    since = now() - dt.timedelta(days=plan.get('days', 730))
    found = [dict(zip(('source', 'title', 'url'), u), date='', summary='') for u in plan.get('urls', [])]
    if ids := [m[1] for c in found if (m := re.match(r'https://arxiv\.org/abs/([\w.]+)$', c['url']))]:
        found = read_arxiv(ids=','.join(ids)) + found
    for key, read, pause in (('hn', lambda q: read_hn(q, since), 1), ('arxiv', read_arxiv, 3), ('github', read_repos, 7)):
        for q in plan.get(key, []):
            try:
                got = read(q)
                print(f'{key} {q!r}: {len(got)}건')
                found += got
            except Exception as e:  # report and go on with the other queries
                print('못 받음', key, q, type(e).__name__, str(e)[:100])
            time.sleep(pause)
    kept = {r[0] for r in ledger().execute("SELECT id FROM seen WHERE state='kept'")}
    rows, again = {}, set()
    for c in found:
        i = ident(c['url'])
        again |= {i} & kept
        if i not in kept and (not c['date'] or c['date'] >= since.date().isoformat()):
            rows.setdefault(i, {'id': i, **c})
    save(list(rows.values()))
    print(f'후보 {len(rows)}건 · 이미 조각으로 남긴 글 {len(again)}건은 뺌')


def save(rows: list[dict]) -> None:
    with ledger() as con:
        con.executemany("INSERT OR IGNORE INTO seen VALUES(?,?,?,?,'candidate')",
                        [(c['id'], c['url'], c['title'], now().date().isoformat()) for c in rows])
    (WORK / 'candidates.json').write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')
    (WORK / 'candidates.md').write_text('\n'.join(
        f"{c['id']} {c['date']} {c['source']} {c.get('score') or ''} | {c['title']} | {c['summary'][:220]}" for c in rows), encoding='utf-8')


def pdf_text(raw: bytes) -> str:
    with tempfile.TemporaryDirectory(prefix='web-pdf-') as d:  # this pdftotext cannot read from a pipe
        (Path(d) / 'a.pdf').write_bytes(raw)
        subprocess.run(['pdftotext', '-enc', 'UTF-8', f'{d}/a.pdf', f'{d}/a.txt'], capture_output=True, timeout=120, check=True)
        return (Path(d) / 'a.txt').read_text(encoding='utf-8', errors='replace')


def page_date(soup: BeautifulSoup, url: str) -> str:
    """The day the page says it was published; '' when it does not say."""
    found = [n.get('content') for n in soup.find_all('meta') if (n.get('property') or n.get('name') or n.get('itemprop') or '').lower()
             in ('article:published_time', 'datepublished', 'date', 'pubdate', 'publish_date', 'og:regdate', 'dc.date', 'citation_publication_date')]
    found += [m for s in soup.find_all('script', type='application/ld+json') for m in re.findall(r'"datePublished"\s*:\s*"([^"]+)"', s.string or '')]
    found += [t.get('datetime') for t in soup.find_all('time')[:1]]
    for x in found + ['-'.join(m.groups()) if (m := re.search(r'/(20\d\d)[/-](\d\d)[/-](\d\d)', url)) else '']:
        if m := re.match(r'(20\d\d)[-./]?(\d\d)[-./]?(\d\d)', (x or '').strip()):
            return '-'.join(m.groups())
    return ''


DATES: dict[str, str] = {}


def page_text(url: str) -> str:
    asked = url
    m = re.match(r'https://github\.com/([^/]+/[^/?#]+)/?$', url)
    if m:
        return get(f'https://api.github.com/repos/{m[1]}/readme', stream=False).json()['content'] and requests.get(
            f'https://raw.githubusercontent.com/{m[1]}/HEAD/README.md', headers=UA, timeout=30).text
    m = re.match(r'https://arxiv\.org/abs/([\w.]+)$', url)
    if m:
        r = requests.get(f'https://arxiv.org/html/{m[1]}', headers=UA, timeout=40)
        url = r.url if r.ok else f'https://arxiv.org/pdf/{m[1]}'
    with requests.get(url, headers=UA, timeout=40, stream=True) as r:
        r.raise_for_status()
        kind = r.headers.get('content-type', '')
        if 'pdf' in kind:
            return pdf_text(r.raw.read(30_000_000, decode_content=True))
        if 'html' not in kind and 'text' not in kind:
            raise ValueError(f'글이 아닌 형식 {kind}')
        raw = r.raw.read(MAX_BYTES, decode_content=True)
        soup = BeautifulSoup(raw, 'lxml', from_encoding=r.encoding if 'charset' in kind else None)
    DATES[asked] = page_date(soup, url)
    for t in soup(['script', 'style', 'nav', 'header', 'footer', 'aside', 'form', 'noscript', 'svg', 'button']):
        t.decompose()
    blocks = [n for n in soup.select('article, main, [role=main], .post, .entry-content, #article-view-content-div')]
    node = max(blocks, key=lambda n: len(n.get_text()), default=soup.body or soup)
    lines = [re.sub(r'[ \t\xa0]+', ' ', x).strip() for x in node.get_text('\n').splitlines()]
    out, para = [], []
    for x in lines:  # inline tags split sentences over lines; join them again until a blank line
        if x:
            para.append(x)
        elif para:
            out.append(' '.join(para))
            para = []
    if para:
        out.append(' '.join(para))
    return '\n\n'.join(out)


def body(ids_file: str) -> None:
    ids = re.findall(r'\b[0-9a-f]{10}\b', (WORK / ids_file).read_text(encoding='utf-8'))
    cands = {c['id']: c for c in json.loads((WORK / 'candidates.json').read_text(encoding='utf-8'))}
    (WORK / 'body').mkdir(exist_ok=True)

    def one(i):
        c = cands[i]
        text = page_text(c['url'])
        if len(text) < 600:
            raise ValueError(f'본문이 너무 짧음({len(text)}자)')
        c['date'] = c['date'] or DATES.get(c['url'], '')
        head = f"제목: {c['title']}\n주소: {c['url']}\n출처: {c['source']}\n날짜: {c['date'] or '모름'}\n\n"
        (WORK / 'body' / f'{i}.txt').write_text(head + text[:60_000], encoding='utf-8')
        return len(text)

    ok = 0
    with cf.ThreadPoolExecutor(6) as ex:
        futures = {ex.submit(one, i): i for i in dict.fromkeys(ids) if i in cands}
        for fut in cf.as_completed(futures):
            i = futures[fut]
            try:
                fut.result()
                ok += 1
            except Exception as e:  # report and go on with the rest
                print('못 받음', i, cands[i]['url'][:90], type(e).__name__, str(e)[:100])
    save(list(cands.values()))
    print(f'본문 {ok}/{len(futures)}건 · 날짜를 모르는 글', [c['title'][:40] for i, c in cands.items() if i in ids and not c['date']])


def squash(s: str) -> str:
    return re.sub(r'\s+', '', s).replace('’', "'").replace('‘', "'").replace('“', '"').replace('”', '"').casefold()


KEYS = ('source_id', 'name', 'group', 'tags', 'nature', 'text', 'use', 'quote', 'links')
NATURES = ('사실', '측정', '방법', '주장', '사건')


def check() -> None:
    """Joins pieces_*.json into pieces.json. A piece stays only if its quote stands in the page as it is."""
    plan = WORK / 'plan.json'
    groups = json.loads(plan.read_text(encoding='utf-8')).get('groups', []) if plan.is_file() else []
    good, total = [], 0
    for path in sorted(WORK.glob('pieces_*.json')):
        for n, p in enumerate(json.loads(path.read_text(encoding='utf-8'))):
            total += 1
            f, why = WORK / 'body' / f"{p.get('source_id')}.txt", None
            if missing := [k for k in KEYS if k not in p]:
                why = f'빠진 칸 {missing}'
            elif not f.is_file():
                why = '본문 없음'
            elif len(p['quote']) < 15 or squash(p['quote']) not in squash(f.read_text(encoding='utf-8')):
                why = '근거 문장이 본문에 없음'
            elif not (5 <= len(p['name']) <= 70) or len(p['text']) < 60:
                why = '제목이나 내용 길이'
            elif p['nature'] not in NATURES or (groups and p['group'] not in groups):
                why = f"갈래나 성격이 정한 것과 다름: {p['group']} · {p['nature']}"
            elif any(g['name'] == p['name'] for g in good):
                why = '같은 제목이 이미 있음'
            if why:
                print('탈락', path.name, n, str(p.get('name'))[:50], '→', why)
            else:
                good.append(p | {'key': f"{path.stem.removeprefix('pieces_')}{n}"})
    (WORK / 'pieces.json').write_text(json.dumps(good, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'통과 {len(good)}/{total}')


def fix() -> None:
    """Gemini's objections are used only after the agent has read them: fixes.json gives every objected key a decision.
    {"A3": {"name": "...", "text": "..."}, "A7": {"gemini": true}, "B2": {"keep": true}, "B5": {"drop": true}}"""
    load = lambda n: json.loads((WORK / n).read_text(encoding='utf-8'))
    num = lambda s: {x.replace(',', '').rstrip('.') for x in re.findall(r'\d[\d,]*(?:\.\d+)?', s)}
    pieces, verdict = load('pieces.json'), {g['key']: g for g in load('verdict.json')}
    fixes = load('fixes.json') if (WORK / 'fixes.json').is_file() else {}
    left = [p['key'] for p in pieces if verdict[p['key']]['ok'] is not True and p['key'] not in fixes]
    if left:
        raise SystemExit(f'아직 정하지 않은 조각: {left}')
    out, renamed = [], {}
    for p in pieces:
        d, g, old = fixes.get(p['key'], {}), verdict[p['key']], p['name']
        if d.get('drop'):
            continue
        if d.get('gemini'):
            d = {k: g[k] for k in ('name', 'text') if g.get(k)} | d
        p['name'], p['text'] = d.get('name', p['name']), d.get('text', p['text'])
        renamed[old] = p['name']
        if p['key'] in fixes and (miss := num(p['name'] + p['text']) - num((WORK / 'body' / f"{p['source_id']}.txt").read_text(encoding='utf-8'))):
            print('본문에 없는 숫자(표기 차이인지 볼 것)', p['key'], p['name'][:40], sorted(miss))
        out.append(p)
    links = {p['name']: [] for p in out}
    for p in out:  # links run both ways; a name that is no piece here may be a piece of an earlier round
        for x in p['links']:
            x = renamed.get(x, x)
            for a, b in ((p['name'], x), (x, p['name'])):
                if a in links and a != b and b not in links[a]:
                    links[a].append(b)
    for p in out:
        p['links'] = links[p['name']]
    (WORK / 'final.json').write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'남은 조각 {len(out)} · 뺀 것 {len(pieces) - len(out)} · 이어진 데 없는 조각 {sum(not p["links"] for p in out)}')


def safe(name: str) -> str:
    name = re.sub(r'[\\/:*?<>|#^\[\]]+', ' ', name.replace('"', "'"))
    return re.sub(r' {2,}', ' ', name).strip(' .')  # a leading dot would hide the note from Obsidian and the index


def write() -> None:
    good = json.loads((WORK / 'final.json').read_text(encoding='utf-8'))
    cands = {c['id']: c for c in json.loads((WORK / 'candidates.json').read_text(encoding='utf-8'))}
    con, today = ledger(), dt.date.today().isoformat()
    root = ROOT / TOPIC
    (root / '조각').mkdir(parents=True, exist_ok=True)
    names = {p['name']: safe(p['name']) for p in good}
    known = {r[0] for r in con.execute('SELECT name FROM pieces')} | set(names.values())
    made = 0
    for p in good:
        c, stem = cands[p['source_id']], names[p['name']]
        target = root / '조각' / f'{stem}.md'
        if target.exists():
            print('이미 있음', stem)
            continue
        links = [names.get(x, safe(x)) for x in p.get('links', [])]
        links = [x for x in dict.fromkeys(links) if x in known and x != stem]
        tags = ''.join(f'\n  - "{t}"' for t in p['tags'])
        rel = '\n'.join(f'- [[{x}]]' for x in links) or '- 아직 없음'
        target.write_text(f'''---
종류: "웹 조각"
프로젝트: "{TOPIC} 소식"
갈래: "{p['group']}"
tags:{tags}
출처: "{c['url']}"
출처 이름: "{c['source']}"
발행: {c['date'] or '모름'}
모은 날: {today}
성격: "{p['nature']}"
---
# {p['name']}

{p['text']}

**쓸모** {p['use']}

> {p['quote']}

출처: [{c['title'].replace('[', '(').replace(']', ')')}]({c['url']}) · {c['source']} · {c['date'] or '날짜 모름'}

## 이어지는 조각
{rel}

[[00 {TOPIC} 웹 지도|{TOPIC} 웹 지도]]
''', encoding='utf-8')
        with con:
            con.execute('INSERT OR REPLACE INTO pieces VALUES(?,?,?,?)', (stem, c['url'], today, str(target)))
            con.execute("UPDATE seen SET state='kept' WHERE id=?", (c['id'],))
        made += 1
    with con:  # what was not picked this time must not come back as new
        con.executemany("UPDATE seen SET state='passed' WHERE id=? AND state='candidate'", [(i,) for i in cands])
    (WORK / 'stems.json').write_text(json.dumps({p['key']: names[p['name']] for p in good},
                                                ensure_ascii=False), encoding='utf-8')
    write_map(root)
    print(f'조각 {made}개를 남김')


def write_map(root: Path) -> None:
    """The map is rebuilt from the piece notes, so it always matches what is in the folder."""
    groups: dict[str, list[tuple[str, str, str]]] = {}
    for f in (root / '조각').glob('*.md'):
        t = f.read_text(encoding='utf-8')
        g = re.search(r'(?m)^갈래: "(.+)"$', t)
        d = re.search(r'(?m)^발행: (\S+)$', t)
        body_ = t.split('\n# ', 1)[1].split('\n\n', 2)[1]
        first = re.split(r'(?<=[.다요])\s', body_, maxsplit=1)[0]
        groups.setdefault(g[1] if g else '기타', []).append((d[1] if d else '', f.stem, first))
    total = sum(map(len, groups.values()))
    con, homes = ledger(), {}
    for piece, node in con.execute('SELECT piece, node FROM attach ORDER BY rowid'):
        homes.setdefault(piece, []).append(Path(node).name)
    waiting = sorted(s for rows in groups.values() for _, s, _ in rows if s not in homes)
    out = ['---', '종류: "웹 지도"', f'프로젝트: "{root.name} 소식"', f'갱신: {dt.date.today().isoformat()}', '---',
           f'# {root.name} 웹 지도', '', f'바깥에서 모은 새 정보를 사실 하나씩 조각낸 기억이에요. 지금 {total}개예요. '
           '내가 쓴 노트와 섞이지 않게 따로 두고, 조각마다 출처와 날짜를 적어요.', '']
    for g, rows in sorted(groups.items(), key=lambda x: -len(x[1])):
        out += [f'## {g} ({len(rows)})', *[f'- [[{s}]] · {d} · ' + (f"붙은 곳: {', '.join(homes[s])}" if s in homes else '기다리는 중')
                                          for d, s, _ in sorted(rows, reverse=True)], '']
    if homes:
        out += [f'## 붙을 곳을 기다리는 조각 ({len(waiting)})', '지금은 맞는 노트가 없는 조각이에요. 버리지 않고 두었다가, '
                '새 조각을 모을 때 새로 생긴 노트와 다시 맞춰 봐요.', *[f'- [[{s}]]' for s in waiting], '']
    (root / f'00 {root.name} 웹 지도.md').write_text('\n'.join(out), encoding='utf-8')


def main() -> None:
    sys.stdout.reconfigure(encoding='utf-8')
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('topic')
    s = a.add_subparsers(dest='cmd', required=True)
    s.add_parser('gather').add_argument('--days', type=int, default=7)
    s.add_parser('body').add_argument('file')
    s.add_parser('nodes').add_argument('words', nargs='+')
    for n in ('search', 'check', 'verify', 'fix', 'write', 'attach', 'relate', 'link'):
        s.add_parser(n)
    x = a.parse_args()
    if safe(x.topic) != x.topic:
        raise SystemExit(f'주제 이름에 쓸 수 없는 글자가 있음: {x.topic}')
    WORK.mkdir(parents=True, exist_ok=True)
    if x.cmd == 'gather':
        gather(x.days)
    elif x.cmd == 'body':
        body(x.file)
    elif x.cmd == 'verify':
        import verify
        verify.main()
    elif x.cmd in ('relate', 'link'):
        import relate
        getattr(relate, x.cmd)()
    elif x.cmd in ('nodes', 'attach'):
        import attach
        attach.find(x.words) if x.cmd == 'nodes' else attach.main()
    else:
        {'search': search, 'check': check, 'fix': fix, 'write': write}[x.cmd]()


if __name__ == '__main__':
    main()
