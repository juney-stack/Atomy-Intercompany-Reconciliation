"""TB 차이분석 웹 애플리케이션 엔트리포인트

실행:
  cd tb_recon_app
  pip install -r requirements.txt
  uvicorn main:app --reload

접속: http://localhost:8000
"""
import html
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from core.csrf import CsrfMiddleware
from core.database import init_db
from routers import auth, admin, periods, trialbalance, fs_calc, export, dashboard, work, intercompany

logger = logging.getLogger("tb_recon")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 앱 시작: DB 테이블 생성 + 관리자 계정 초기화
    init_db()
    yield


app = FastAPI(
    title="ATOMY Intercompany Reconciliation",
    version="1.0.0",
    lifespan=lifespan,
)
app.add_middleware(CsrfMiddleware)

# 정적 파일
_static_dir = Path(__file__).parent / "static"
if _static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")

@app.get("/ping")
async def ping():
    return JSONResponse({"ok": True})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """처리되지 않은 모든 예외를 잡아 안내 페이지로 응답 (밋밋한 500 방지)

    - 서버 로그에는 전체 traceback 기록
    - 사용자에게는 오류 요약 + 돌아가기 링크 표시 (사내 도구라 오류 내용 노출 허용)
    """
    logger.exception("처리되지 않은 오류: %s %s", request.method, request.url.path)
    detail = html.escape(f"{type(exc).__name__}: {exc}")
    body = f"""
    <html lang="ko">
    <head><meta charset="utf-8"><title>오류 발생</title></head>
    <body style="font-family: sans-serif; max-width: 640px; margin: 80px auto; color: #1f2937;">
      <h1 style="color: #b91c1c; font-size: 22px;">⚠ 오류가 발생했습니다</h1>
      <p>요청을 처리하는 중 문제가 생겼습니다. 아래 내용과 함께 관리자에게 알려주세요.</p>
      <pre style="background: #f3f4f6; padding: 12px; border-radius: 8px; white-space: pre-wrap;">{detail}</pre>
      <p style="margin-top: 24px;">
        <a href="javascript:history.back()" style="color: #1d4ed8;">← 이전 페이지로</a> &nbsp;|&nbsp;
        <a href="/dashboard" style="color: #1d4ed8;">대시보드로</a>
      </p>
    </body>
    </html>
    """
    return HTMLResponse(body, status_code=500)


# 라우터 등록
app.include_router(dashboard.router)
app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(periods.router)
app.include_router(trialbalance.router)
app.include_router(fs_calc.router)
app.include_router(export.router)
app.include_router(work.router)
app.include_router(intercompany.router)
