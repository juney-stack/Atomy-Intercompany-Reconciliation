# CLAUDE.md

이 파일은 이 저장소에서 작업하는 Claude Code(claude.ai/code)에게 방향을 제공한다.

## 이 프로젝트는 무엇인가

Atomy 그룹 전사 회계 대사를 위한 FastAPI + 서버렌더링 Jinja2 웹앱. 같은 Period/Company/COA 기반 위에서 서로 다른 두 워크플로우를 함께 다룬다:

1. **TB/FS 대사** ("본사 보고" vs "현지 감사" — 본사가 취합한 연결 수치와 각 자회사의 현지 감사 시산표를 FS01(B/S), FS02(P/L) 기준으로 비교).
2. **내부거래 대사(Intercompany Reconciliation)** — 각 법인이 입력한 내부거래를, 같은 관계에 대해 상대법인이 신고한 내용과 서로 맞춰본다.

이 저장소에는 테스트 스위트, 린터, 빌드 단계가 구성되어 있지 않다.

## 실행 명령

```bash
pip install -r requirements.txt
uvicorn main:app --reload      # http://localhost:8000
```

`ADMIN_PASSWORD` 기본값은 제공되지 않는다 — `.env.example`을 `.env`로 복사한 뒤 `SECRET_KEY`/`ADMIN_PASSWORD`를 설정해야 한다(`admin1234!` 같은 알려진 취약 비밀번호 소수는 `core/config.py`가 앱 시작 시점에 거부한다). 기본값은 SQLite(`ic_recon.db`)이며, 운영 환경에서는 `DATABASE_URL`을 Postgres로 바꿔 쓴다(Render 배포 설정은 `render.yaml` 참고).

자동화된 테스트는 없다. 변경 사항은 앱을 직접 실행해서 해당 화면(`/dashboard`, `/work/{period_id}/{company_id}?tab=...`, `/intercompany/{period_id}/{company_id}?tab=...`)을 조작해보며 검증한다.

## 아키텍처

### 계층 구조

- `routers/` — 화면/도메인별로 FastAPI 라우터 하나씩. 각 라우터가 자체적으로 `_check_access`(법인 단위 접근 권한 체크)와 `Jinja2Templates`용 `_tpl()` 헬퍼를 갖고 있다.
- `services/` — FastAPI에 의존하지 않는 순수 계산/파싱 로직: `fs_calculator.py`(FS01/FS02 차이 계산 엔진), `ic_calculator.py`(내부거래 4단계 대사 엔진), `ic_excel.py`(내부거래 업로드 파싱/내보내기), `excel_exporter.py`(TB/FS 내보내기), `diff_classifier.py`(소명 텍스트 → 차이분류 코드 추론).
- `models/models.py` — 모든 SQLAlchemy 모델을 한 파일에, 도메인별 섹션 주석으로 구분해서 관리.
- `core/` — 공통 기반: `auth.py`(bcrypt + 쿠키 기반 JWT), `deps.py`(`get_current_user`/`get_admin_user` FastAPI 의존성), `csrf.py`(이중 제출 쿠키 CSRF 미들웨어, 아래 참고), `database.py`(엔진 + 시작 시 마이그레이션), `config.py`(`pydantic-settings`), `timeutil.py`(저장은 UTC, 화면 표시는 KST).
- TB/FS 도메인에는 화면 진입점이 두 갈래로 병존한다: `routers/work.py`(`/work/{period_id}/{company_id}?tab=main|tb|fs01|fs02`, 메인 탭형 UI)와 독립된 `routers/trialbalance.py`(`/tb/...`) + `routers/fs_calc.py`(`/fs/{sheet}/...`). 둘 다 같은 `services/fs_calculator.calculate_fs()`를 호출하므로, 화면에 영향을 주는 FS 계산 로직(`requires_explanation()`, HQ 리뷰 카운트 등)을 바꿀 때는 두 쪽을 함께 맞춰야 한다.

### 인증 & 보안

- 로그인 시 `httponly` 쿠키(`access_token`)에 JWT를 발급하고, `core/deps.get_current_user`가 매 요청마다 이를 디코딩한다. `get_admin_user`는 여기에 role 체크를 한 겹 더 얹은 것.
- `CsrfMiddleware`(`core/csrf.py`)가 GET/HEAD/OPTIONS를 제외한 모든 요청을 서명 쿠키 쌍과 대조 검증한다. POST/PUT/PATCH/DELETE의 폼/JSON 바디에는 반드시 `csrf_token` 필드가 있어야 한다. 클라이언트 JS는 `csrf_token_js` 쿠키에서 이 값을 읽어온다(템플릿 곳곳의 fetch 호출에 쓰이는 `getCsrfToken()` 참고) — 새로 추가하는 AJAX POST에 이 필드를 빠뜨리면 403이 난다.
- 법인 단위 권한 체크는 중앙화되어 있지 않고 라우터마다 반복된다: `_check_access(user, company_id, db)`(`admin.py`, `work.py`, `trialbalance.py`, `fs_calc.py`, `intercompany.py`, `export.py`에 각각 존재)가 `user.role == "admin"`이 아닌 한 `UserCompany` 소속 여부를 확인한다. 기간 쓰기 권한은 여기에 더해 `period.status == "closed"` 여부도 확인한다(마감된 기간은 관리자 외에는 읽기 전용).
- `core/database.init_db()`는 시작할 때마다 멱등한 `ALTER TABLE`/`CREATE TABLE` 마이그레이션 함수들을 순서대로 실행한다(Alembic 미사용) — 새 컬럼/테이블을 추가할 때도 같은 방식으로(try/except로 감싼 `_migrate_*` 함수를 만들어 `init_db`의 호출 체인에 추가)해야 한다.

### 본사(코드 `1000`) 다법인 합산 화면

일반 법인은 항상 자기 자신의 데이터만 본다. 본사(코드가 `"1000"`)만 유일한 예외로, 관리자가 이 법인 화면을 볼 때는 `entity_id` 쿼리 파라미터로 여러 법인의 데이터를 한 화면에 합쳐 볼 수 있다(`work.py`/`intercompany.py` 둘 다 `user.role == "admin" and company.code == "1000"` 조건으로 분기). 그 외의 법인/사용자 조합은 항상 `entity_ids = [company_id]`로 고정되어야 한다 — 이건 실수가 아니라 의도된 데이터 격리 경계다.

### FS01/FS02 차이 계산 엔진 (`services/fs_calculator.py`)

- COA 계층은 5단계이며 `COAItem`에 평평하게 저장된다(`level1`~`level5` 중 값이 있는 필드가 그 행의 레벨을 결정하고, `is_total`이 소계 행을 표시).
- `Reported`는 `HQReported`에서 바로 조회한다(`/admin/periods/{id}/data/{company_id}`에서 셀 단위로 입력되며, 모델 주석과 달리 현재 코드에는 패키지 일괄 업로드 경로가 없다). `Audited`는 `TBEntry`의 차/대변에서 산출하며 FS01은 `_bs_sign`(계정코드 첫 자리 기준), FS02는 `_pl_sign`으로 부호를 보정한다. 소계 행은 직접 조회하지 않고 리프(하위 상세 계정)를 합산해서 구한다.
- FS01 리프 `33101025`(이익잉여금·당기순이익)는 자체 TB 데이터 대신 FS02의 `A99`(당기순이익) 계산값에 `Audited`를 연동한다 — `FS01_AUDITED_FROM_FS02` 참고.
- `requires_explanation()`이 "이 리프에 소명/HQ 리뷰 입력란이 있는가"를 판정하는 유일한 기준이다 — 대시보드·메인탭의 소명완료/미소명 카운트도 반드시 이 기준을 통과시켜야 하며, 그렇지 않으면 입력란 자체가 없는 리프(변동 미미, FS02 연동 계정)까지 잘못 집계된다.
- KRW 환산 컬럼(`attach_krw`)은 관리자 전용이며 FS01은 기말환율, FS02는 평균환율을 적용한다. 자본(Equity) 리프는 자동 환율환산 대신 수기 입력한 `EquityKrwOverride` 값을 쓴다.

### 내부거래 대사 (`services/ic_calculator.py`)

`IcEntry` 행은 단방향이다: A법인이 `counterparty_id = B`로 거래를 입력하면, B법인은 `counterparty_id = A`로 대응 거래를 입력해야 한다. `calculate_compare()`는 양쪽을 `(상대법인, 계정코드, 통화)` 단위로 집계하고, 진짜 불일치로 판정하기 전에 점점 느슨해지는 4단계 매칭을 순서대로 시도한다:

1. **EXACT_MATCH** — `IntercompanyMapping`에 등록된 1:1 reference↔compare 계정 짝의 금액이 일치.
2. **BUCKET_MATCH** — 같은 `account_type`(예: 양쪽 다 AR/AP 계열 어딘가에 잡음) 총액이 일치 — 구체적 계정과목은 달라도 됨.
3. **GROUP_MATCH** — `account_type`은 달라도 더 큰 성격군(`GROUP_OF_TYPE`: 채권/채무/수익/비용) 총액이 일치(예: 한쪽은 AR, 상대는 OTHER_PAYABLES).
4. **TOTAL_MATCH** — 분류 자체를 무시하고 상대법인+통화 기준 전체 총액만 일치.
5. 그래도 안 맞으면 **MISMATCH**, 상대법인이 해당 기간 아무것도 신고하지 않았으면 **NO_DATA**.

`IntercompanyMapping.coa_type`은 **파생된 표시용 필드**이지 관리자가 직접 입력하는 값이 아니다 — `routers/admin.py`의 `admin_mapping_save()`가 저장 시점마다 reference 계정의 현재 `COAItem.account_type`을 그대로 복사한다. 매칭 엔진 자체는 이 필드를 읽지 않고 `type_map`을 통해 `COAItem.account_type`을 직접 읽으므로, 매핑을 저장한 뒤에 계정의 TYPE이 바뀌면 이 필드는 낡은 값으로 남을 수 있다 — 다만 이는 매핑 목록의 표시 라벨에만 영향을 주고, 대사 계산 자체에는 영향이 없다.

업로드/입력 행에는 `upload_scope`("goods" | "others", IT01/IT02 업로드 시트 및 Upload(Goods)/Upload(Others) 탭에 대응)가 별도로 저장되며, 이는 계정의 `account_type`과 독립적이다 — `GOODS_TYPES`에 속하는 계정이라도 Others 시트로 정상 업로드될 수 있다. 따라서 어느 탭에 속하는 행인지 판단할 때는 `upload_scope`를 기준으로 해야 하며(값이 `NULL`인 과거 데이터에 한해서만 `account_type` 기반 추정으로 대체).

대시보드의 "Entries" 건수 = 해당 법인의 원본 `IcEntry` 전체(양쪽 upload_scope 합계)이고, 각 탭은 그중 자기 scope에 해당하는 부분집합만 보여주며, Compare 탭의 요약/세부 행은 그 위에 다시 한번 집계를 얹은 결과다 — 이 세 숫자가 서로 다른 건 정상이며, 그 자체로 "버그"를 의미하지 않는다.

### 템플릿

서버렌더링 Jinja2 + CDN Tailwind(빌드 단계 없음) + 프레임워크 없는 바닐라 JS로 인터랙션을 구현한다: 열 드래그 리사이즈(`.col-resize-handle` + `wireColumnResize()`), 엑셀 스타일 열 정렬/필터 팝업(`openColFilter()`, 테이블별 id를 `_TABLE_META`로 관리), 멀티셀렉트 드롭다운. 대부분의 템플릿 상단에서 쿠키(`ko`/`en`)로 `lang`을 읽어와 거의 모든 사용자 노출 문자열을 인라인으로 분기한다(`{% if lang == 'en' %}...{% else %}...{% endif %}`) — 별도의 i18n 카탈로그가 없으므로, 새 UI 문구는 나타나는 모든 곳(쿼리 파라미터나 JSON으로 전달되는 서버 측 에러 메시지 포함)에서 두 언어 분기를 함께 추가해야 한다.
