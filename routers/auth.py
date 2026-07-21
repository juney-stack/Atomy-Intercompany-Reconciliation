from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from pathlib import Path

from core.auth import create_access_token, verify_password
from core.config import get_settings
from core.deps import get_db
from models.models import User

router = APIRouter()
_tpl_dir = Path(__file__).parent.parent / "templates"
templates = Jinja2Templates(directory=str(_tpl_dir))
settings = get_settings()


def _tpl(request: Request, name: str, ctx: dict = None, status_code: int = 200):
    """TemplateResponse 래퍼 — Starlette 1.x API"""
    return templates.TemplateResponse(
        request=request,
        name=name,
        context=ctx or {},
        status_code=status_code,
    )


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return _tpl(request, "login.html")


@router.post("/login")
async def login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = db.query(User).filter(User.email == email, User.is_active == True).first()
    if not user or not verify_password(password, user.password_hash):
        return _tpl(request, "login.html",
                    {"error": "이메일 또는 비밀번호가 올바르지 않습니다."},
                    status_code=401)

    token = create_access_token({"sub": str(user.id)})
    resp = RedirectResponse(url="/dashboard", status_code=302)
    resp.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        samesite="lax",
        secure=(settings.ENVIRONMENT.lower() == "production"),   # HTTPS 배포 환경에서만 Secure
        max_age=60 * 60 * 8,
    )
    return resp


@router.post("/logout")
async def logout():
    resp = RedirectResponse(url="/login", status_code=302)
    resp.delete_cookie("access_token")
    return resp


@router.get("/set-lang/{code}")
async def set_lang(code: str, request: Request):
    from fastapi.responses import RedirectResponse
    safe = code if code in ("ko", "en") else "ko"
    resp = RedirectResponse(url=request.headers.get("referer", "/"), status_code=302)
    resp.set_cookie("lang", safe, max_age=365 * 86400, samesite="lax")
    return resp
