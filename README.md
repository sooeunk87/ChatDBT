# ChatDBT

ChatDBT는 AI와 대화하며 데이터베이스를 설계하고 실제 SQLite 데이터베이스를 구축·관리하는 웹 애플리케이션입니다. 프로젝트별로 대화와 설계 초안을 저장하며, ERD에서 구조를 검토한 뒤 설계를 데이터베이스에 반영할 수 있습니다.

## 주요 기능

- **대화형 설계** · 자연어로 테이블, 컬럼, 관계를 제안받고 ERD에서 편집합니다. 설계 진단 결과를 확인하고 삭제나 자료형 변경이 포함된 설계 변경은 적용 전에 검토합니다.
- **DDL 출력** · 설계를 SQLite, MariaDB, MySQL용 DDL로 복사하거나 내려받습니다.
- **데이터 관리** · SQLite DB를 생성하고 행을 조회·추가·수정·삭제합니다. SQL 조회는 읽기 전용이며, 변경 SQL은 미리보기와 확인을 거쳐 실행합니다. 프로젝트 DB를 파일로 내려받을 수 있습니다.
- **데이터 가져오기** · SQLite 파일, 지원 범위 내의 SQLite·MySQL·MariaDB SQL 덤프, Excel(`.xlsx`)·CSV 파일을 검증해 가져옵니다. 기존 테이블에는 Excel·CSV 데이터를 일괄 등록할 수 있습니다.

## 기술 스택

| 영역 | 기술 |
| --- | --- |
| 프런트엔드 | React, TypeScript, Vite, React Flow, CodeMirror |
| 백엔드 | Python 3.13, FastAPI, Uvicorn |
| 데이터 저장 | SQLite |
| AI 연동 | OpenAI Responses API |
| 배포 | Docker, Render |

## 시스템 구성

```mermaid
flowchart LR
    Browser["브라우저 · React"] -->|"/api"| API["FastAPI · Uvicorn"]
    API -->|"관리 정보 저장"| Workspace[("관리 SQLite DB")]
    API -->|"프로젝트별 데이터 저장"| Project[("프로젝트 SQLite DB")]
    API -->|"AI 요청"| OpenAI["OpenAI Responses API"]
```

로컬 개발에서는 Vite가 `/api` 요청을 FastAPI로 전달합니다. Docker 배포에서는 FastAPI가 빌드된 프런트엔드와 API를 같은 주소에서 제공합니다. 운영 모드는 공통 비밀번호로 접근을 제어하며, 로그인한 사용자는 하나의 작업공간을 공유합니다.

AI 기능에 필요한 정보는 서버를 통해 OpenAI로 전송됩니다. 실제 DB 조회를 AI에 요청하면 DB 구조와 조회 결과가 전송될 수 있습니다.

## 디렉터리 구조

```text
ChatDBT/
├── backend/                  # FastAPI, AI 연동, 설계·DB 처리, 테스트
│   ├── main.py               # API 진입점 및 작업공간 관리
│   ├── production.py         # 운영 인증 및 요청 제한
│   └── requirements.txt      # Python 의존성
├── frontend/
│   ├── src/                  # React 화면, 컴포넌트, API 클라이언트
│   ├── package.json          # 프런트엔드 의존성 및 실행 명령
│   └── vite.config.ts        # Vite 및 개발 API 프록시 설정
├── .env.example              # 환경변수 예시
├── Dockerfile                # 프런트엔드 빌드 및 백엔드 이미지 구성
└── docker-entrypoint.sh      # 컨테이너 시작 스크립트
```

## 로컬 실행

Python 3.13과 Node.js 22.12 이상의 22.x 또는 Node.js 24 이상이 필요합니다. 아래 명령은 Windows PowerShell 기준입니다.

### 1. 환경변수 준비

저장소 루트에서 `.env.example`을 복사합니다.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

| 환경변수 | 로컬 설정 |
| --- | --- |
| `CHATDBT_MODE` | `development`. 로컬 개발에서만 사용합니다. |
| `OPENAI_API_KEY` | AI 기능을 사용하려면 로컬 `.env`에 설정합니다. 프로젝트 관리와 파일 가져오기는 키 없이 사용할 수 있습니다. |
| `OPENAI_MODEL` | 선택 사항이며 기본값은 `gpt-4.1-mini`입니다. |
| `CHATDBT_DATA_DIR` | 선택 사항이며 기본 저장 경로는 `./storage`입니다. |

### 2. 백엔드 실행

저장소 루트에서 실행합니다.

```powershell
$env:CHATDBT_MODE = "development"
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --reload --port 8000
```

### 3. 프런트엔드 실행

새 터미널을 저장소 루트에서 열고 실행합니다.

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

브라우저에서 <http://localhost:5173>으로 접속합니다.
