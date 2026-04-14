# 한화투자증권 모닝미팅 AI 브리핑 - PoC

## 프로젝트 구조

```
morning-briefing/
├── backend/
│   ├── main.py          ← FastAPI 서버 (핵심 로직)
│   └── requirements.txt
└── frontend/
    └── index.html       ← 단일 HTML (로그인 + WM + 관리자)
```

## 빠른 시작

### 1. 의존성 설치
```bash
cd backend
pip install -r requirements.txt
```

### 2. 서버 실행
```bash
python main.py
# → http://localhost:8000 에서 실행
```

### 3. 브라우저 접속
```
http://localhost:8000
```

---

## API 흐름

```
관리자 업로드 버튼 클릭
  └→ POST /api/process (FormData: audio + pdf)
       │
       ├─ [STEP 1] Daglo API 호출
       │    ├─ 음성 파일 전송
       │    ├─ 전사(STT) + 화자 분리
       │    └─ "[김민준] 발언..." 형태 스크립트 반환
       │
       ├─ [STEP 2] PDF 텍스트 추출 (PyMuPDF)
       │
       ├─ [STEP 3] Claude API 호출
       │    ├─ 스크립트 + PDF 텍스트 입력
       │    ├─ "애널리스트별 3불렛 요약, JSON 반환" 프롬프트
       │    └─ JSON 구조 반환
       │
       └─ [STEP 4] 인메모리 저장 → WM 화면 배포
```

---

## 주요 엔드포인트

| 메서드 | 경로 | 설명 |
|--------|------|------|
| POST | `/api/auth/login` | 로그인 (토큰 반환) |
| POST | `/api/auth/logout` | 로그아웃 |
| GET | `/api/briefing` | WM용 오늘 브리핑 조회 |
| POST | `/api/process` | 파일 업로드 → 전사 → 요약 → 배포 |
| GET | `/api/settings` | API 설정 조회 (관리자) |
| POST | `/api/settings` | API 설정 저장 (관리자) |
| POST | `/api/settings/test/{service}` | API 연결 테스트 |

---

## 데모 계정

| 역할 | ID | PW |
|------|----|----|
| WM | wm001 | 1234 |
| WM | wm002 | 1234 |
| 관리자 | admin001 | admin1234 |

---

## API 키 설정

### Daglo API
- 관리자 로그인 → API 설정 탭에서 입력
- `daglo_url`: Daglo 엔드포인트 (기본: https://api.daglo.ai)
- `daglo_key`: 발급받은 API 키
- `daglo_speakers`: 화자 수 (애널리스트 인원)

### Claude API
- `claude_key`: Anthropic API 키 (sk-ant-...)
- API 키가 없으면 **더미 데이터**로 동작 (개발/테스트용)

---

## 운영 환경 전환 시 수정 사항

| 항목 | 현재 (PoC) | 운영 권장 |
|------|-----------|---------|
| 사용자 DB | 코드 내 dict | LDAP / SSO |
| 데이터 저장 | 인메모리 | PostgreSQL / Redis |
| 파일 저장 | 임시 처리 | S3 / NAS |
| 인증 토큰 | 단순 문자열 | JWT |
| CORS | 전체 허용 | 사내 도메인만 허용 |
| 비밀키 | 코드 내 저장 | 환경변수 (.env) |
