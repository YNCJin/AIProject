# 마지막 등불 · StreamDirector

**LLM 기반 실시간 시청자 참여형 게임 상호작용 AX 시스템** (영남이공대학교 2026 AI 프로젝트)

해가 뜨지 않은 지 백 년, 마지막 등불을 지키는 서바이벌 웹 게임입니다. 방송 시청자가 치지직 채팅·후원을 하면 AI가 의도를 분석하고, 그 결과로 게임에 몹 소환, 아이템, 보스 같은 이벤트가 일어납니다.

▶ **플레이: https://yncjin.github.io/AIProject/**
(채팅 연동은 같은 PC에서 AI 서버를 켜 두어야 동작합니다. 아래 실행 방법 참고)

| 문서 | 내용 |
|---|---|
| [테스트 방법](YNCsurvival/docs/테스트방법.md) | 설치, 실행, 채팅·후원·보스 테스트, 자주 나오는 문제 |
| [패치노트](PATCHNOTES.md) | 날짜별 변경 기록 |
| [게임 디자인](YNCsurvival/docs/게임디자인.md) | 무기, 몬스터, 보스, 난이도 수치 |
| [AI 서버 설명](StreamDirector/README.md) | 검열·의도 분류·이벤트 파이프라인, 치지직 연동 |
| [게임 연동 규격](StreamDirector/docs/game_integration.md) | MCP 도구와 이벤트 JSON 규격 |

## 폴더 구성

| 폴더 | 내용 |
|---|---|
| `YNCsurvival/` | 웹 게임 (TypeScript + Phaser 3). `main` 에 push 하면 GitHub Pages 에 자동 배포 |
| `StreamDirector/` | AI 서버 (Python, MCP). 치지직 채팅·후원 수집 → 검열 → 의도 스택 → 이벤트 생성 |

## 실행 방법

자세한 내용과 문제 해결은 [테스트 방법](YNCsurvival/docs/테스트방법.md)을 참고하세요.

**처음 한 번 (새 PC)**
```powershell
cd StreamDirector
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env          # 치지직 CHZZK_CLIENT_ID / CHZZK_CLIENT_SECRET 입력
```

**매번**
```powershell
# 1) AI 서버 켜기 (창은 켜 둔 채로)
cd StreamDirector
.\.venv\Scripts\python -m streamdirector.server

# 2) 게임 열기: https://yncjin.github.io/AIProject/
#    (게임 코드를 고칠 때는 YNCsurvival 폴더에서 npm install 후 npm run dev-nolog -> http://localhost:8080)
```
처음 한 번은 AI 서버를 켠 상태에서 http://localhost:8765/chzzk/login 으로 방송 채널 계정을 연동합니다.

**조작**: 이동 WASD / 방향키, 공격 자동, **ESC** 일시정지, **M** 소리 켜기/끄기

## 채팅이 게임에 반영되는 방식

- **채팅**: 필터(욕설·광고 차단)와 의도 분류를 거쳐 이벤트별 **스택**에 쌓입니다. 첫 채팅부터 **30초 뒤** 스택이 가장 높은 이벤트 하나만 발동합니다.
  - 채팅창에 `▼ 게임 반영 시작` ~ `▲ 게임 반영됨` 구분선이 떠서, 어디까지의 채팅이 반영됐는지 보입니다.
  - 어떤 채팅이 반영됐는지는 `StreamDirector/logs/reflected_chats.jsonl`에 기록됩니다.
- **후원**: 메시지가 있으면 금액과 상관없이 **바로** 발동합니다.

## 최신 패치노트 (2026-12-03)

전체 기록은 [PATCHNOTES.md](PATCHNOTES.md)에 있습니다.

- **방송 화면 레이아웃**: 왼쪽 게임, 오른쪽 채팅창으로 나눴습니다. 채팅창은 표시 전용이며 항상 최신 채팅으로 스크롤됩니다.
- **화면**: 게임이 가로로 꽉 찹니다. 배포 직후 화면이 확대되어 잘려 보이던 문제도 고쳤습니다.
- **게임 플레이**: ESC로 일시정지할 수 있습니다. 5레벨마다 적 생성량이 +20%씩 누적됩니다.
- **AI 이벤트**: 채팅은 의도별 스택에 쌓였다가 30초마다 1위만 발동합니다. 후원은 바로 발동합니다.
