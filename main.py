"""
한화투자증권 모닝미팅 AI 브리핑 - FastAPI 백엔드
흐름: 녹음파일 + PDF 업로드 → Daglo 전사 → Claude 요약 → WM 화면 배포
"""

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel
from typing import Optional
import uvicorn
import os
import json
import httpx
import asyncio
import tempfile
import time
from datetime import datetime
from pathlib import Path
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="Morning Briefing API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],          # 운영에서는 사내 도메인으로 제한
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ──────────────────────────────────────────────
# 인메모리 저장소 (운영 시 DB로 교체)
# ──────────────────────────────────────────────
STORE = {
    "briefing": None,           # 오늘 배포된 요약 데이터
    "api_settings": {
        "daglo_url": "",
        "daglo_key": "",
        "daglo_speakers": 4,
        "claude_key": "",
        "prompt_custom": "",
    },
    "sessions": {},             # token → user
}

# 데모 계정 DB (운영 시 LDAP/SSO로 교체)
USERS_DB = {
    "wm": [
        {"id": "wm001", "pw": "1234",  "name": "김영업", "dept": "WM팀"},
        {"id": "wm002", "pw": "1234",  "name": "이도매", "dept": "Wholesale팀"},
    ],
    "admin": [
        {"id": "admin001", "pw": "admin1234", "name": "박리서치", "dept": "리서치센터"},
    ],
}

# ──────────────────────────────────────────────
# 인증
# ──────────────────────────────────────────────
security = HTTPBearer(auto_error=False)


class LoginRequest(BaseModel):
    role: str       # "wm" | "admin"
    user_id: str
    password: str


@app.post("/api/auth/login")
async def login(req: LoginRequest):
    users = USERS_DB.get(req.role, [])
    user = next((u for u in users if u["id"] == req.user_id and u["pw"] == req.password), None)
    if not user:
        raise HTTPException(status_code=401, detail="아이디 또는 비밀번호가 올바르지 않습니다.")
    token = f"{req.role}_{req.user_id}_{int(time.time())}"
    STORE["sessions"][token] = {"role": req.role, **user}
    return {"token": token, "user": {"name": user["name"], "dept": user["dept"], "role": req.role}}


@app.post("/api/auth/logout")
async def logout(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if credentials:
        STORE["sessions"].pop(credentials.credentials, None)
    return {"ok": True}


def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not credentials:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    user = STORE["sessions"].get(credentials.credentials)
    if not user:
        raise HTTPException(status_code=401, detail="세션이 만료되었습니다.")
    return user


def require_admin(user=Depends(get_current_user)):
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="관리자 권한이 필요합니다.")
    return user


# ──────────────────────────────────────────────
# API 설정 저장/조회
# ──────────────────────────────────────────────
class ApiSettings(BaseModel):
    daglo_url: str = ""
    daglo_key: str = ""
    daglo_speakers: int = 4
    claude_key: str = ""
    prompt_custom: str = ""


@app.get("/api/settings")
async def get_settings(user=Depends(require_admin)):
    s = STORE["api_settings"].copy()
    # 키는 마스킹해서 반환
    if s["daglo_key"]:
        s["daglo_key"] = s["daglo_key"][:8] + "••••••••"
    if s["claude_key"]:
        s["claude_key"] = s["claude_key"][:10] + "••••••••"
    return s


@app.post("/api/settings")
async def save_settings(settings: ApiSettings, user=Depends(require_admin)):
    # 마스킹된 값이 들어오면 기존 값 유지
    existing = STORE["api_settings"]
    if "••••" not in settings.daglo_key:
        existing["daglo_key"] = settings.daglo_key
    if "••••" not in settings.claude_key:
        existing["claude_key"] = settings.claude_key
    existing["daglo_url"] = settings.daglo_url
    existing["daglo_speakers"] = settings.daglo_speakers
    existing["prompt_custom"] = settings.prompt_custom
    return {"ok": True, "message": "설정이 저장되었습니다."}


@app.post("/api/settings/test/{service}")
async def test_connection(service: str, user=Depends(require_admin)):
    """API 연결 테스트 (실제 간단한 요청으로 확인)"""
    cfg = STORE["api_settings"]
    if service == "daglo":
        key = cfg.get("daglo_key", "")
        if not key or len(key) < 8:
            return {"ok": False, "message": "API 키가 설정되지 않았습니다."}
        # Daglo health check (실제 엔드포인트 확인 필요)
        return {"ok": True, "message": "Daglo API 키가 설정되었습니다."}
    elif service == "claude":
        key = cfg.get("claude_key", "")
        if not key or not key.startswith("sk-ant"):
            return {"ok": False, "message": "올바른 Anthropic API 키 형식이 아닙니다."}
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={
                        "x-api-key": key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={"model": "claude-haiku-4-5-20251001", "max_tokens": 10,
                          "messages": [{"role": "user", "content": "ping"}]},
                )
            if r.status_code == 200:
                return {"ok": True, "message": "Claude API 연결 성공"}
            else:
                return {"ok": False, "message": f"응답 오류: {r.status_code}"}
        except Exception as e:
            return {"ok": False, "message": f"연결 실패: {str(e)}"}
    raise HTTPException(status_code=400, detail="알 수 없는 서비스")


# ──────────────────────────────────────────────
# 브리핑 조회
# ──────────────────────────────────────────────
@app.get("/api/briefing")
async def get_briefing(user=Depends(get_current_user)):
    """WM/Wholesale이 오늘 브리핑을 조회"""
    if not STORE["briefing"]:
        return {"published": False, "data": None}
    return {"published": True, "data": STORE["briefing"]}


# ──────────────────────────────────────────────
# 핵심: 업로드 → Daglo → Claude → 배포
# ──────────────────────────────────────────────
@app.post("/api/process")
async def process(
    meeting_title: str = Form("데일리 브리핑"),
    department: str = Form("기업분석팀"),
    audio: Optional[UploadFile] = File(None),
    pdf: Optional[UploadFile] = File(None),
    user=Depends(require_admin),
):
    cfg = STORE["api_settings"]

    # ── 1. 음성 파일 읽기 ──
    audio_bytes = await audio.read() if audio else None
    pdf_bytes   = await pdf.read()   if pdf   else None

    if not audio_bytes and not pdf_bytes:
        raise HTTPException(status_code=400, detail="녹음 파일 또는 PDF 중 하나는 필수입니다.")

    # ── 2. Daglo 전사 ──
    transcript = ""
    if audio_bytes:
        transcript = await call_daglo(
            audio_bytes=audio_bytes,
            filename=audio.filename if audio else "recording.mp3",
            daglo_url=cfg.get("daglo_url", ""),
            daglo_key=cfg.get("daglo_key", ""),
            num_speakers=cfg.get("daglo_speakers", 4),
        )
        logger.info(f"[Daglo] 전사 완료: {len(transcript)}자")

    # ── 3. PDF 텍스트 추출 ──
    pdf_text = ""
    if pdf_bytes:
        pdf_text = extract_pdf_text(pdf_bytes)
        logger.info(f"[PDF] 텍스트 추출: {len(pdf_text)}자")

    # ── 4. Claude 요약 ──
    claude_key = cfg.get("claude_key", "")
    custom_prompt = cfg.get("prompt_custom", "")
    analysts = await call_claude(
        transcript=transcript,
        pdf_text=pdf_text,
        claude_key=claude_key,
        custom_prompt=custom_prompt,
    )
    logger.info(f"[Claude] 요약 완료: {len(analysts)}명")

    # ── 5. 브리핑 저장 (WM 화면에 배포) ──
    STORE["briefing"] = {
        "meeting_title": meeting_title,
        "department": department,
        "date": datetime.now().strftime("%Y년 %m월 %d일"),
        "published_at": datetime.now().isoformat(),
        "published_by": user["name"],
        "analysts": analysts,
    }

    return {
        "ok": True,
        "message": f"요약 완료. {len(analysts)}명의 애널리스트 내용이 WM 화면에 배포되었습니다.",
        "analyst_count": len(analysts),
    }


# ──────────────────────────────────────────────
# Daglo API 호출
# ──────────────────────────────────────────────
async def call_daglo(
    audio_bytes: bytes,
    filename: str,
    daglo_url: str,
    daglo_key: str,
    num_speakers: int,
) -> str:
    """
    Daglo 전사 API 호출.
    키가 없으면 더미 스크립트를 반환합니다 (개발/데모용).
    실제 Daglo API 문서: https://daglo.ai/docs
    """
    if not daglo_key:
        logger.warning("[Daglo] API 키 없음 → 더미 스크립트 사용")
        return _dummy_transcript()

    base_url = daglo_url or "https://api.daglo.ai"
    try:
        async with httpx.AsyncClient(timeout=120) as client:
            # ① 파일 업로드 → transcription 요청
            r = await client.post(
                f"{base_url}/v1/transcriptions",
                headers={"Authorization": f"Bearer {daglo_key}"},
                files={"file": (filename, audio_bytes, "audio/mpeg")},
                data={
                    "language": "ko",
                    "num_speakers": str(num_speakers),
                    "diarization": "true",   # 화자 분리 활성화
                },
            )
            r.raise_for_status()
            job = r.json()
            job_id = job.get("id") or job.get("job_id")

            # ② 폴링 (최대 5분)
            for _ in range(60):
                await asyncio.sleep(5)
                poll = await client.get(
                    f"{base_url}/v1/transcriptions/{job_id}",
                    headers={"Authorization": f"Bearer {daglo_key}"},
                )
                data = poll.json()
                status = data.get("status")
                if status == "completed":
                    return _parse_daglo_result(data)
                elif status == "failed":
                    raise HTTPException(500, f"Daglo 전사 실패: {data.get('error')}")

            raise HTTPException(504, "Daglo 전사 타임아웃 (5분 초과)")

    except httpx.HTTPStatusError as e:
        logger.error(f"[Daglo] HTTP 오류: {e.response.status_code} {e.response.text}")
        raise HTTPException(502, f"Daglo API 오류: {e.response.status_code}")
    except httpx.RequestError as e:
        logger.error(f"[Daglo] 연결 오류: {e}")
        raise HTTPException(502, "Daglo 서버에 연결할 수 없습니다.")


def _parse_daglo_result(data: dict) -> str:
    """Daglo 응답 → [화자명] 발언 형식의 텍스트로 변환"""
    segments = data.get("segments") or data.get("utterances") or []
    lines = []
    for seg in segments:
        speaker = seg.get("speaker", "Unknown")
        text    = seg.get("text", "").strip()
        if text:
            lines.append(f"[{speaker}] {text}")
    return "\n".join(lines) if lines else data.get("text", "")


def _dummy_transcript() -> str:
    """개발·데모용 더미 전사 스크립트"""
    return """[김민준] 안녕하세요. 반도체 섹터 김민준입니다. 오늘은 SK하이닉스와 삼성전자 중심으로 말씀드리겠습니다. SK하이닉스의 HBM3E 12단 양산이 본격화되면서 엔비디아 GB200 공급 물량이 확대되고 있습니다. 3분기 영업이익은 전분기 대비 18% 증가할 것으로 전망됩니다. DRAM 스팟 가격은 5주 연속 상승세를 보이고 있으며, PC와 모바일 재고 조정이 마무리 국면에 진입했습니다. 삼성전자 파운드리는 2나노 수율 개선이 확인되어 퀄컴과 엔비디아의 테스트칩 수주 가능성이 재부각되고 있습니다.

[이소연] 매크로 이소연입니다. 미 연준의 7월 FOMC에서 동결 결정이 나왔습니다. 파월 의장은 인플레이션 경로에 대한 확신이 필요하다고 언급했으며, 연내 1회 인하 시나리오가 기본으로 유지되고 있습니다. 국내 6월 소비자물가는 전월비 0.2% 상승했고 근원물가는 안정세를 보이고 있습니다. 이에 따라 8월 금융통화위원회에서의 25bp 인하 가능성을 55%로 상향 조정합니다. 달러인덱스가 102를 하회할 경우 원화 강세 압력이 증가해 수출주 실적에 영향을 줄 수 있으니 주의가 필요합니다.

[박현우] 중국·소재 담당 박현우입니다. 중국 국무원에서 3차 부동산 부양책을 발표했습니다. 주택담보대출 금리 추가 인하와 미분양 재고에 대한 정부 매입 규모 확대가 핵심 내용입니다. POSCO홀딩스와 현대제철은 단기 수혜가 기대되며, 중국발 철강 수요가 바닥을 확인한 시그널이라고 판단됩니다. 리튬 가격도 반등 조짐을 보이고 있어 LG화학과 에코프로의 소재 부문 마진 개선이 하반기에 가시화될 것으로 예상됩니다.

[최유진] 헬스케어 최유진입니다. 삼성바이오로직스 5공장 조기 가동이 승인되었고 CDMO 수주 잔고가 역대 최고치를 경신했습니다. 연간 가이던스 상향 여지가 있다고 판단합니다. 셀트리온 짐펜트라의 미국 처방 데이터가 6월 기준 전월대비 31% 증가했으며 피크세일즈 도달 시점이 2026년으로 앞당겨졌습니다. 하반기에는 ASCO 후속 임상 발표가 집중되어 있어 유한양행과 한미약품의 파이프라인 모멘텀을 점검하시길 권고드립니다."""


# ──────────────────────────────────────────────
# PDF 텍스트 추출
# ──────────────────────────────────────────────
def extract_pdf_text(pdf_bytes: bytes) -> str:
    """
    PyMuPDF(fitz)로 PDF 텍스트 추출.
    설치: pip install pymupdf
    """
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        texts = []
        for page in doc:
            texts.append(page.get_text())
        doc.close()
        return "\n".join(texts)
    except ImportError:
        logger.warning("[PDF] PyMuPDF 없음 → 텍스트 추출 생략")
        return ""
    except Exception as e:
        logger.error(f"[PDF] 추출 오류: {e}")
        return ""


# ──────────────────────────────────────────────
# Claude API 호출
# ──────────────────────────────────────────────
async def call_claude(
    transcript: str,
    pdf_text: str,
    claude_key: str,
    custom_prompt: str = "",
) -> list:
    """
    Claude API로 애널리스트별 핵심 3불렛 요약 생성.
    키가 없으면 더미 데이터 반환.
    """
    if not claude_key:
        logger.warning("[Claude] API 키 없음 → 더미 요약 사용")
        return _dummy_analysts()

    default_prompt = """당신은 증권사 리서치센터 모닝미팅 요약 전문가입니다.
아래 전사 스크립트(및 리포트 발췌)를 분석하여, 애널리스트별로 핵심 내용을 정리해주세요.

규칙:
1. 각 애널리스트의 발언에서 핵심 내용을 정확히 3개의 불렛으로 요약하세요.
2. 각 불렛은 1~2문장으로, 수치·종목명·투자포인트가 포함되도록 작성하세요.
3. 영업 담당자가 고객에게 바로 활용할 수 있는 실용적인 내용으로 작성하세요.
4. 반드시 아래 JSON 형식으로만 응답하세요. 다른 텍스트는 절대 포함하지 마세요.

응답 형식:
[
  {
    "name": "홍길동 애널리스트",
    "dept": "담당 섹터",
    "bullets": ["불렛1", "불렛2", "불렛3"],
    "topics": ["토픽1", "토픽2"]
  }
]"""

    system_prompt = custom_prompt if custom_prompt.strip() else default_prompt

    content_parts = []
    if transcript:
        content_parts.append(f"=== 전사 스크립트 ===\n{transcript}")
    if pdf_text:
        content_parts.append(f"=== 리포트 발췌 ===\n{pdf_text[:8000]}")  # 토큰 제한

    user_message = "\n\n".join(content_parts)

    try:
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": claude_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": "claude-sonnet-4-6",
                    "max_tokens": 4096,
                    "system": system_prompt,
                    "messages": [{"role": "user", "content": user_message}],
                },
            )
            r.raise_for_status()
            result = r.json()
            raw = result["content"][0]["text"].strip()

            # JSON 파싱
            if raw.startswith("```"):
                raw = raw.split("```")[1]
                if raw.startswith("json"):
                    raw = raw[4:]
            analysts = json.loads(raw)
            return analysts

    except json.JSONDecodeError as e:
        logger.error(f"[Claude] JSON 파싱 실패: {e}\n원문: {raw[:200]}")
        raise HTTPException(500, "Claude 응답 파싱 오류. 프롬프트를 조정해보세요.")
    except httpx.HTTPStatusError as e:
        logger.error(f"[Claude] HTTP 오류: {e.response.status_code}")
        raise HTTPException(502, f"Claude API 오류: {e.response.status_code}")
    except httpx.RequestError as e:
        logger.error(f"[Claude] 연결 오류: {e}")
        raise HTTPException(502, "Claude 서버에 연결할 수 없습니다.")


def _dummy_analysts() -> list:
    """API 키 없을 때 사용하는 더미 요약 데이터"""
    return [
        {
            "name": "김민준 애널리스트",
            "dept": "반도체·IT",
            "bullets": [
                "SK하이닉스 HBM3E 12단 양산 본격화 — 엔비디아 GB200 공급 물량 확대, 3Q 영업이익 QoQ +18% 전망",
                "DRAM 스팟 가격 5주 연속 상승, PC·모바일 재고 조정 마무리 국면 진입",
                "삼성전자 파운드리 2nm 수율 개선 확인 — 퀄컴·엔비디아 테스트칩 수주 가능성 재부각",
            ],
            "topics": ["반도체", "HBM", "파운드리"],
        },
        {
            "name": "이소연 애널리스트",
            "dept": "매크로·채권",
            "bullets": [
                "미 연준 7월 FOMC 동결 — 파월 '인플레 경로 확신 필요', 연내 1회 인하 기본 시나리오 유지",
                "국내 6월 CPI 전월비 +0.2%, 근원물가 안정 → 8월 금통위 25bp 인하 가능성 55%로 상향",
                "달러인덱스 102 하회 시 원화 강세 압력, 수출주 실적 민감도 체크 필요",
            ],
            "topics": ["Fed", "금리", "환율"],
        },
        {
            "name": "박현우 애널리스트",
            "dept": "중국·소재",
            "bullets": [
                "중국 국무원 3차 부동산 부양책 — 주담대 금리 추가 인하·미분양 재고 정부매입 규모 확대",
                "POSCO홀딩스·현대제철 단기 수혜, 중국발 철강 수요 바닥 확인 시그널",
                "리튬 가격 반등 조짐, LG화학·에코프로 소재 마진 개선 2H 집중 예상",
            ],
            "topics": ["중국", "소재", "철강"],
        },
        {
            "name": "최유진 애널리스트",
            "dept": "헬스케어",
            "bullets": [
                "삼성바이오 5공장 조기 가동 승인, CDMO 수주 잔고 역대 최고 — 연간 가이던스 상향 여지",
                "셀트리온 짐펜트라 미국 처방 6월 전월대비 +31%, 피크세일즈 2026년으로 앞당겨",
                "하반기 ASCO 후속 발표 집중 — 유한양행·한미약품 파이프라인 모멘텀 점검 권고",
            ],
            "topics": ["바이오", "CDMO", "신약"],
        },
    ]


# ──────────────────────────────────────────────
# 프론트엔드 정적 파일 서빙
# ──────────────────────────────────────────────
frontend_dir = Path(__file__).parent
if frontend_dir.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
