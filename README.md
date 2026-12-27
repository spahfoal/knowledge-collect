# knowledge-collect (지식수집)

주제 하나를 주면 AI 에이전트가 바깥 글을 넓게 읽고, **사실 하나씩 조각내어** 내 마크다운 노트에 쌓는 스킬입니다. 채팅에 요약을 남기고 끝내지 않고, 조각마다 근거 문장·출처·날짜를 붙여 노트로 남긴 뒤 이미 있는 노트와 이어 줍니다.

> An agent skill that researches a topic on the web, splits what it reads into one-fact notes with verbatim quotes and sources, checks them against the original pages, and links them into your Markdown/Obsidian vault. The instructions and notes are in Korean.

## 하는 일

1. 주제를 갈래 6~9개로 나눠 웹, Hacker News, arXiv, GitHub에서 후보를 모읍니다.
2. 읽을 글을 골라 본문을 받습니다.
3. 사실 하나에 노트 하나씩 조각냅니다. 근거 문장이 본문에 그대로 없으면 그 조각은 떨어집니다.
4. 조각을 만든 쪽이 아닌 다른 모델이 본문과 다시 대조합니다.
5. 조각 노트와 주제 지도를 쓰고, 예전에 모은 조각과 내 노트에 이유를 적어 잇습니다.

남는 노트는 이렇게 생겼습니다.

```markdown
# 조각의 내용을 그대로 말하는 제목

누가, 무엇을, 얼마나, 어떤 조건에서 했는지 2~5문장.

**쓸모** 어떤 일을 할 때 떠올리면 좋은지 한 문장

> 원문에서 그대로 옮긴 근거 문장

출처: [글 제목](https://example.com) · 출처 이름 · 날짜

## 이어지는 조각
- [[다른 조각]] — 왜 이어지는지
```

## 준비

- Python 3.10 이상
- 스킬(`SKILL.md`)을 읽고 웹 검색을 할 수 있는 에이전트(Claude Code, Codex 등)
- 마크다운 노트 폴더(Obsidian 보관함이면 링크가 바로 열립니다)
- 있으면 좋은 것: `agy`(다른 모델로 대조. 없으면 하위 에이전트가 대신합니다), `pdftotext`(PDF 본문)

## 설치

```bash
git clone https://github.com/spahfoal/knowledge-collect.git
cd knowledge-collect
pip install -r requirements.txt
mkdir -p ~/.claude/skills
cp -r skills/knowledge-collect ~/.claude/skills/
```

Codex에서 쓰려면 마지막 두 줄의 `~/.claude`를 `~/.codex`로 바꿉니다.

노트를 쌓을 폴더를 환경 변수로 정합니다.

```bash
export KNOWLEDGE_VAULT="$HOME/notes"
```

윈도우 PowerShell에서는 이렇게 합니다. 새로 여는 창부터 적용됩니다.

```powershell
[Environment]::SetEnvironmentVariable('KNOWLEDGE_VAULT', "$HOME\notes", 'User')
```

| 환경 변수 | 뜻 | 기본값 |
|---|---|---|
| `KNOWLEDGE_VAULT` | 노트 폴더. 그 안의 `웹 조사/<주제>/`에 씁니다 | 없음(꼭 정해야 함) |
| `KNOWLEDGE_HOME` | 작업 파일과 기록을 두는 곳 | `~/.knowledge-collect` |

## 쓰기

에이전트에게 말하면 됩니다.

- "에이전트 기억 구조를 주제로 지식수집해"
- "가볍게 수집해" (글 10~15편) / "대량으로 수집해" (100편 이상)
- "기다리는 조각들 다시 맞춰 봐"

따로 말이 없으면 글 40~60편을 읽고 조각 100~170개를 남깁니다.

## 내 노트에서 바뀌는 곳

- 새 노트는 `웹 조사/` 안에만 만듭니다.
- 이미 있는 노트에는 맨 아래에 `%% 웹 조각 시작 … %%`과 `%% 웹 조각 끝 %%`으로 감싼 칸 하나를 더하고, 그 뒤로는 그 칸만 고칩니다.

## 파일

| 파일 | 하는 일 |
|---|---|
| `skills/knowledge-collect/SKILL.md` | 에이전트가 따르는 순서 |
| `skills/knowledge-collect/piece-guide.md` | 조각 하나를 만드는 법 |
| `skills/knowledge-collect/scripts/collector.py` | 모으기, 본문 받기, 근거 검사, 노트 쓰기 |
| `skills/knowledge-collect/scripts/verify.py` | 다른 모델로 대조 |
| `skills/knowledge-collect/scripts/relate.py` | 조각끼리 잇기 |
| `skills/knowledge-collect/scripts/attach.py` | 이미 있는 노트에 붙이기 |

## 라이선스

[MIT](LICENSE)
