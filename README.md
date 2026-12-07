# ChatDBT ver.2

AI 기반 대화형 데이터베이스 설계 및 관리 시스템.

프로젝트별 대화와 설계 초안, Responses API 도구 호출, ERD와 SQLite·MariaDB·MySQL DDL 복사·다운로드를 제공합니다. 데이터 탭에서 실제 SQLite 파일을 구축하고 행을 관리할 수 있습니다.

## 개발 실행

Python 3.13과 Node.js 22.12 이상 또는 24 이상을 사용합니다. 아래 명령은 Windows PowerShell 기준입니다.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
$env:CHATDBT_MODE = "development"
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --reload --port 8000
```

`.env`에 `OPENAI_API_KEY`를 설정하면 대화 호출을 사용할 수 있습니다. `OPENAI_MODEL`의 기본값은 `gpt-4.1-mini`입니다. 키가 없으면 프로젝트 관리는 가능하고 대화 요청은 설정 오류로 표시됩니다. 다른 터미널에서 프런트엔드를 실행합니다.

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

브라우저에서 `http://localhost:5173`으로 접속합니다. Vite가 상대 경로 `/api`를 FastAPI로 전달합니다. 다른 API 포트를 쓸 경우 Vite 실행 셸에 `CHATDBT_DEV_API`를 설정합니다.

## 실제 AI 호출 확인

`ChatDBT-v2/.env`에 키를 로컬에서 저장한 뒤 백엔드를 재시작합니다. 키는 채팅이나 브라우저에 입력하지 않습니다.

```powershell
.\.venv\Scripts\python.exe -m backend.check_openai
```

이 명령은 가상의 빈 설계로 실제 Responses API의 도구 요청과 후속 답변을 확인합니다. 프로젝트 데이터에 접근하지 않고, 오류 시 클래스와 HTTP 상태만 출력합니다.

## 설계 작업

새 프로젝트에서 “학교 출석부 데이터베이스를 만들어 줘”처럼 요청하세요. 도구가 검증한 작업은 채팅의 실행 결과에서 확인할 수 있습니다. 구조 변경은 버전 검사를 거쳐 함께 저장됩니다. 삭제·자료형 변경은 확인을 누르기 전까지 설계에 적용되지 않습니다. ERD에서 테이블을 선택하거나 좌측 목록을 클릭하면 제약조건을 볼 수 있습니다.

## 단일 서비스 및 Docker

로컬 통합 실행은 프런트엔드 폴더에서 `npm ci`, `npm run build`를 실행한 뒤 프로젝트 루트에서 개발 모드의 FastAPI를 시작합니다. `http://localhost:8000`에서 UI와 API를 함께 제공합니다.

```powershell
docker build -t chatdbt-v2 .
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env -e CHATDBT_MODE=development -e CHATDBT_DATA_DIR=/data -v chatdbt-v2-data:/data chatdbt-v2
```

이 Docker 실행 예시는 루프백 전용 개발 모드입니다. 운영 모드는 기본값이며 HTTPS와 필수 인증 설정을 요구합니다. 컨테이너는 시작 시 데이터 디렉터리의 쓰기 권한을 확인하고, 필요하면 마운트 루트의 소유권을 설정한 다음 `chatdbt` 사용자로 Uvicorn 워커 하나를 실행합니다.

## Render 배포

1. Render에서 **New → Web Service → Git Provider**로 기존 비공개 `sooeunk87/ChatDBT` 저장소를 연결합니다. Branch는 `main`, Runtime은 Docker, Dockerfile 경로는 `./Dockerfile`입니다. 별도 Start Command는 비워 둡니다.
2. Starter 인스턴스 1개를 선택하고 **1GB 영구 디스크**를 `/data`에 마운트합니다. 처음에는 빈 디스크를 사용하세요. 로컬 저장소와 HRSystem 데이터를 복제하지 않습니다.
3. 다음 환경변수를 설정하고 Health Check Path를 **`/healthz`**로 설정합니다. 공개 상태 응답은 `{"status":"ok"}`입니다.
4. Auto-Deploy는 **On Commit**으로 설정합니다. `main`에 푸시하면 Docker 이미지가 다시 빌드됩니다. 디스크가 연결된 서비스는 재배포 동안 잠깐 중단될 수 있습니다.

| 환경변수 | 운영 설정 및 역할 |
| --- | --- |
| `CHATDBT_MODE` | `production`. 로컬에서만 `development`로 명시해 인증 없이 실행합니다. |
| `PORT` | `8000`. Docker entrypoint가 Uvicorn 바인딩에 사용합니다. |
| `CHATDBT_DATA_DIR` | `/data`. 볼륨 아래에 관리 DB와 프로젝트 DB를 모두 저장합니다. |
| `CHATDBT_PUBLIC_ORIGIN` | 실제 HTTPS 원점. 값이 없으면 Render의 `RENDER_EXTERNAL_URL`을 사용합니다. 경로나 쿼리는 넣지 않습니다. |
| `CHATDBT_PASSWORD_HASH` | 공통 비밀번호의 PBKDF2-SHA256 해시. 운영에서 필수입니다. |
| `CHATDBT_SESSION_KEY` | 세션 서명용 무작위 32바이트를 64자리 16진수로 입력합니다. 운영에서 필수입니다. |
| `OPENAI_API_KEY` | Render에만 입력하는 제출용 서버 키. |
| `OPENAI_MODEL` | 기본 `gpt-4.1-mini`. |
| `CHATDBT_SESSION_SECONDS` | 세션 만료, 기본 28,800초(8시간). |
| `CHATDBT_LOGIN_ATTEMPTS`, `CHATDBT_LOGIN_WINDOW_SECONDS` | 서비스 전체 로그인 실패 창 기본 10회/300초. 진행 중인 검사도 슬롯을 사용합니다. |
| `CHATDBT_AI_CONCURRENCY`, `CHATDBT_AI_WINDOW_SECONDS` | AI 동시 요청 기본 2개, 계산 창 기본 600초. |
| `CHATDBT_AI_REQUEST_LIMIT`, `CHATDBT_AI_CALL_LIMIT` | 기본 600초에 AI 작업 요청 20건, 실제 OpenAI 호출 100회. 한 요청의 여러 모델 호출을 각각 계산합니다. |

비밀번호는 입력 시 화면에 표시되지 않습니다. 생성된 해시와 서명 키는 Render에만 입력하고 교수님께는 공통 비밀번호를 별도 채널로 전달합니다.

```powershell
.\.venv\Scripts\python.exe -c 'from getpass import getpass; from backend.production import password_hash; p=getpass("Access password: "); assert len(p)>=16, "Use at least 16 characters"; print(password_hash(p))'
.\.venv\Scripts\python.exe -c 'import secrets; print(secrets.token_hex(32))'
```

부하 제한과 로그인 세션은 한 프로세스의 메모리에 유지되므로 재시작 시 초기화됩니다. 진행 중인 동일 AI 경로는 중복 실행을 막고, 기존 채팅 요청 ID와 데이터 승인 영수증에 의한 중복 방지 기능도 유지합니다. 요청과 호출 건수 제한은 토큰 수나 달러 기준 예산을 보장하지 않습니다. OpenAI 프로젝트에서 별도의 사용량 알림·지출 한도를 설정하세요.

### 배포 후 확인과 백업

- 시크릿 창에서 루트가 로그인으로 이동하고 익명 API·DB 다운로드가 401인지, 인증 후에도 API 문서가 비활성화됐는지 확인합니다. 로그인·로그아웃, 잘못된 비밀번호, 만료, HTTPS 세션 및 동일 원점 변경 요청을 확인합니다.
- 합성 데이터로 프로젝트 생성, AI 설계·조회, 승인, 외부 파일 가져오기, DB 다운로드를 실행합니다. 8 MiB에 가까운 분석과 긴 AI 요청이 Starter에서 정상 처리되는지 확인합니다.
- 같은 디스크에서 재시작과 한 차례 재배포를 거친 뒤 프로젝트·대화·설계·실제 DB를 비교합니다. 로그인과 진행 중 가져오기 분석은 다시 시작해야 할 수 있습니다.
- 관리 DB `/data/workspace.sqlite3`와 모든 `/data/project-databases/*.db`를 같은 시점으로 백업합니다. 쓰기를 멈추고 SQLite 백업 기능 등 일관된 방법을 사용하세요. 실행 중인 WAL DB에서 본체 파일만 복사하면 최근 변경이 빠질 수 있습니다. 복원은 운영 디스크에 적용하기 전에 별도 환경에서 확인하고 사용자 계정의 파일 소유권도 확인합니다.
- 공통 비밀번호를 아는 사람은 같은 작업 공간에서 프로젝트를 조회·변경·삭제할 수 있습니다. 계정별 데이터 분리는 제공되지 않습니다.

공식 안내 · [Render Web Services](https://render.com/docs/web-services) · [Persistent Disks](https://render.com/docs/disks) · [Automatic Deploys](https://render.com/docs/deploys)

## 실제 데이터 작업

- 데이터 탭에서 **DB 구축**을 누르거나 채팅에서 실제 SQLite DB 구축을 요청하세요. 실제 DB가 생성되면 데이터 탭에서 행을 조회하고 직접 추가·수정·삭제할 수 있습니다. DB 다운로드에는 사용자 테이블과 데이터가 포함됩니다.
- ERD 탭에서 **편집**을 누르면 테이블과 컬럼을 추가하거나 노드에서 구조를 편집할 수 있습니다. **저장**으로 초안을 일괄 검증하고, 삭제·자료형 변경 등 추가 확인이 필요한 변경을 검토합니다. 실제 SQLite 구조 반영은 데이터 탭에서 별도로 진행합니다.
- 데이터 탭의 **안전한 설계 변경 적용**은 새 테이블, 제약을 만족하는 컬럼 추가, 테이블·컬럼 이름 변경을 하나의 SQLite 트랜잭션으로 처리합니다. 기존 컬럼과 기존 테이블의 삭제, 자료형·키·CHECK 변경, 새 UNIQUE 컬럼, 기본값 없는 새 NOT NULL 컬럼은 실제 DB 반영을 차단합니다.
- SQL 탭의 조회 실행은 읽기 전용이고, 변경 SQL은 미리보기와 확인을 거쳐 실행합니다. 조회 한도는 최대 100행이며 AI 조회는 최대 30행입니다. 쿼리 실행 시간과 반환 크기에도 제한이 적용됩니다. 직접 행 편집과 AI 행 변경은 기본키(복합키 포함)를 사용합니다. BLOB은 SQL에서 관리할 수 있고 행 편집기에는 바이트 수만 표시합니다.
- AI에게 조회를 요청하면 실제 DB 구조와 조회 결과가 OpenAI에 전달될 수 있습니다. 로컬 환경에서 테스트용 데이터로 연동을 확인하세요. AI가 제안한 단일 행·일괄 변경은 채팅에서 확인해야 실행됩니다. 일괄 작업은 연쇄 변경을 포함해 최대 100행이며, 가상 데이터는 미리보기에 별도로 표시됩니다.
- 외부 SQLite 파일을 가져올 수 있습니다. 지원하는 구조와 검사 방식은 아래 가져오기 안내를 참고하세요.

## 접근 범위

현재 앱은 단일 사용자의 로컬 작업공간입니다. 프로젝트 ID로 대화와 요청을 분리하고 프로젝트당 동시에 하나의 AI 호출만 처리합니다. 공개 서비스에는 인증과 프로젝트별 권한 확인, 요청률 제한 및 API 사용량 상한을 적용해야 합니다. `/api/health`는 키의 설정 여부만 반환합니다.

### 외부 데이터베이스 가져오기

탐색기에서 **데이터베이스 가져오기**를 선택하고 파일을 분석한 뒤 호환성 결과를 확인합니다. 프로젝트 이름과 확인을 입력하면 새 프로젝트를 생성합니다. 가져오기 자체는 OpenAI API 키 없이 작동합니다.

- SQLite 단일 파일(`.db`, `.sqlite`, `.sqlite3`)과 UTF-8 SQLite·MySQL·MariaDB `.sql` 덤프의 지원 구문을 읽습니다. 파일당 최대 8 MiB, 전체 50,000행 및 300,000셀까지 분석합니다. 분석 토큰은 서버 재시작 시 사라지며, 최대 10분 동안 사용할 수 있습니다. 동시에 유지하는 분석 결과는 최대 두 개입니다.
- 덤프의 CREATE TABLE, 제한된 CREATE INDEX, 값 리터럴을 사용하는 INSERT를 구조화해 처리합니다. PK, 복합키, 외래키, UNIQUE, NOT NULL, 리터럴 DEFAULT, 단일 컬럼 비교·IN CHECK, 단순 인덱스, 정수 자동 증가를 지원합니다. INSERT에서 누락된 컬럼과 외부 DB 식별자는 지원하지 않습니다.
- MySQL·MariaDB의 정수(UNSIGNED 포함), DECIMAL, 근사 실수, CHAR/VARCHAR, TEXT, 날짜·시간,
  ENUM/SET, JSON 및 바이너리를 지원 범위 내에서 가져옵니다. 바이너리 덤프에는
  `--hex-blob`을 사용하세요. PK, FK, UNIQUE, 단일 컬럼 CHECK 및 일반·복합 인덱스를 반영합니다.
- DECIMAL과 SQLite 정수 범위를 넘는 BIGINT UNSIGNED를 정밀한 TEXT로 저장합니다. 수치 문자열의
  일반 정렬과 SQLite CAST·집계 결과는 원본 숫자 연산과 다를 수 있습니다. DECIMAL 편집 값은
  문자열로 전달합니다. VARCHAR 길이와 ENUM/SET 값은 SQLite CHECK로 검사합니다.
- 단일 정수 기본키의 AUTO_INCREMENT와 다음 번호를 복원합니다. 증가 값이 SQLite의 부호 있는
  64비트 범위를 넘으면 차단합니다. 동적 날짜·시간 기본값은 SQLite UTC 기준으로 적용합니다.
  ON UPDATE CURRENT_TIMESTAMP는 원본 설정과 외부 출력 DDL에 보존되며 SQLite에서는 자동 갱신되지 않습니다.
- 원본 문자셋·COLLATE 이름을 설계와 보고서에 기록합니다. UTF-8 덤프의 문자열은 유지되며,
  대소문자·악센트·후행 공백의 비교, 고유성 및 정렬은 SQLite BINARY 규칙을 따릅니다.
  그 차이로 기존 행의 외래키를 재현할 수 없으면 이유를 표시하고 차단합니다.
- 원본 덤프 SQL을 실행하는 대신 검증한 모델로 DDL을 만들고 값은 바인딩으로 복원합니다.
  기존 행 전체와 변환된 저장 타입·값을 대조하고 무결성과 외래키를 검사합니다. 단순 읽기용
  MySQL 계열 VIEW는 지원되는 덤프 표현에 한해 호환성 결과에 표시하고 가져오기에서 제외합니다.
  단일 데이터베이스 선언과 알려진 UTF-8·UTC 덤프 세션 설정은 구문만 검사합니다. 변환에 영향을 줄 수 있는 알 수 없는 설정은 차단합니다.
  제한된 복합 CHECK(비교, AND/OR, BETWEEN, IN, NULL, 일부 날짜·JSON과 고정 길이 숫자 패턴)와
  NULL 여부로 기존 컬럼 값을 선택하는 STORED 생성 컬럼을 지원합니다. 임의 표현식, 트리거, 저장 프로시저,
  그 밖의 생성 컬럼과 인덱스는 안전하게 변환할 수 없는 경우 차단합니다.
  기존 소수초 저장값은 유지합니다. SQLite의 새 동적 기본값 시계는 밀리초까지이며 초과 자리는 0으로 채웁니다.
  WAL 모드 원본은 SQLite 백업으로 내보낸 단일 파일을 사용하세요. 일반 SQLite 파일 가져오기는
  지원하는 DDL 구문 범위에서 동작하므로 변환기가 생성한 복합 도메인 CHECK가 있는 SQLite 파일은
  재가져오기에서 차단될 수 있습니다. 원본 덤프를 별도로 보관하세요.

### SQL 출력

SQL 탭에서 SQLite, MariaDB 또는 MySQL을 선택해 설계 DDL을 복사하거나 다운로드합니다.
출력 선택은 설계와 실행 DB를 변경하지 않습니다. DDL에는 행 데이터가 포함되지 않습니다.
SQLite TEXT 키·NUMERIC 등 대상 DBMS에서 의미가 달라지는 매핑은 출력 화면에 표시합니다.
앱의 관리 DB와 프로젝트 실행 DB는 모두 SQLite이며, 서버 접속 프로필 구성이 필요하지 않습니다.
이전 MariaDB 모드로 작성한 설계 초안은 SQLite 표현으로 읽습니다. 외부 서버에 남은 데이터는
해당 서버에서 읽기 전용으로 덤프를 만든 뒤 SQL 파일 가져오기를 사용하세요.

### Excel·CSV 가져오기

- 탐색기의 **데이터베이스 가져오기**에서 .xlsx 또는 .csv를 선택합니다. Excel에서 시트를
  선택하고 CSV에서는 인코딩과 구분자 확인 결과를 필요에 따라 수정합니다. 파일 분석 후
  테이블·컬럼 이름, 자료형, 기본키를 검토하고 검증 후 가져옵니다. 기본키 후보와 외래키
  후보는 적용 버튼을 눌러 확정합니다. AI 추천 요청에는 시트·컬럼 이름, 행 수와 검증된 후보
  정보만 보내며, 데이터 셀은 보내지 않습니다. AI 설정 없이 데이터 기반 후보를 사용할 수 있습니다.
- 기존 테이블은 **데이터 → Excel·CSV 일괄 등록**에서 진행합니다. Excel은 한 시트를
  선택합니다. 이름을 기준으로 제안된 매핑을 수정하고 사용하지 않을 컬럼을 제외합니다.
  제외한 컬럼에는 SQLite 기본값을 적용합니다. 자동 증가 키를 제외하면 번호를 생성합니다.
  연결한 빈 필드는 NULL 또는 빈 문자열로 등록합니다. 오류를 수정한 뒤 다시 검증하세요.
  기존 데이터가 미리보기 뒤 변경되면 새 검증이 필요합니다.
- CSV는 UTF-8(BOM 포함)을 먼저 검사하고 CP949로 재시도합니다. 쉼표·세미콜론·탭은 앞의
  레코드들을 비교해 제안합니다. 기본값은 빈 필드와 따옴표로 감싼 빈 필드 모두 NULL이며,
  빈 문자열로 바꿀 수 있습니다. 줄바꿈이 있는 필드의 오류 위치는 레코드의 시작 줄입니다.
- Excel은 숫자 셀의 원본 XML 값과 기본 0 채우기 서식을 참고합니다. 문자열로 입력된
  학번·전화번호·우편번호는 그대로 유지합니다. 날짜·시간은 ISO 문자열, 논리값은 기본적으로
  SQLite의 0/1로 변환합니다. Excel에서 이미 잃은 정밀도는 복구할 수 없습니다. 복잡한
  표시 형식은 재현하지 않습니다. 병합 영역은 좌상단 값만 유지하고, 숨겨진 시트는 기본 선택에서
  제외합니다. 빈 헤더와 중복 헤더에는 편집 가능한 고유 이름을 제안합니다.
- 수식은 저장된 계산 결과만 읽습니다. 계산 결과가 없거나 Excel 오류가 들어 있는 시트는
  해당 위치를 표시하고 가져오기를 차단합니다. 셀 색상, 이미지, 차트, .xls와 매크로는
  지원하지 않습니다. 빈 셀은 NULL입니다.
- 파일은 최대 8 MiB, XLSX 압축 해제 크기는 총 32 MiB, 시트 수는 최대 12개, 열 수는 최대
  100개, 데이터 행 수는 최대 10,000개, 전체 200,000셀입니다. 미리보기는 테이블당 10행을
  보여줍니다. 앞자리 0, 큰 정수와 손실 위험이 있는 소수는 TEXT를 제안합니다.
  REAL과 NUMERIC 변환은 이진 실수로 정확히 표현 가능한 경우에만 허용합니다.
- 새 프로젝트는 임시 SQLite에 검증한 뒤 등록합니다. 기존 테이블 일괄 등록은 INSERT만
  사용하며, 전체 롤백과 재시도 방지를 위해 행·리비전·등록 영수증을 같은 트랜잭션에 씁니다.
  미리보기는 롤백하고 확정 시 SQLite 제약을 재검사합니다. 기존 테이블의 외래키는
  파일 순서대로 검사합니다. 분석·검증 토큰은 최대 10분 동안 유지됩니다.
