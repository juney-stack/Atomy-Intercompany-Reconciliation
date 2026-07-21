"""CSRF 보호 — 이중 제출 쿠키(double-submit cookie) 패턴.

fastapi-csrf-protect가 서명된 토큰을 HttpOnly 쿠키(`fastapi-csrf-token`)에 저장해
서버에서만 검증하고, 원본 토큰은 JS가 읽을 수 있는 별도 쿠키(`csrf_token_js`)로 노출한다.
모든 상태 변경 요청(POST/PUT/PATCH/DELETE)은 이 원본 토큰을 요청 본문(`csrf_token` 필드)에
담아 제출해야 하며, 서버는 서명된 쿠키와 대조해 위조 요청을 차단한다.
"""
from itsdangerous import BadData, SignatureExpired, URLSafeTimedSerializer
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from fastapi_csrf_protect import CsrfProtect

from core.config import get_settings

settings = get_settings()

SIGNED_COOKIE = "fastapi-csrf-token"
RAW_TOKEN_COOKIE = "csrf_token_js"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_IS_PROD = settings.ENVIRONMENT.lower() == "production"
_MAX_AGE = settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60  # 로그인 세션 길이와 동일하게 유지


class CsrfSettings(BaseModel):
    secret_key: str = settings.SECRET_KEY
    cookie_samesite: str = "lax"
    cookie_secure: bool = _IS_PROD
    httponly: bool = True
    max_age: int = _MAX_AGE
    token_location: str = "body"
    token_key: str = "csrf_token"


@CsrfProtect.load_config
def _get_csrf_config():
    return CsrfSettings()


def _existing_pair_valid(request: Request) -> bool:
    """서명 쿠키가 아직 유효한(서명 일치 + 만료 전) 상태인지 확인.

    쿠키가 '아예 없을 때'만 재발급하면, 8시간이 지나 서명은 만료됐지만 브라우저에
    쿠키 자체는 아직 남아있는 경우(탭을 오래 열어둔 경우) 새로고침해도 계속 같은 403이
    반복된다 — 그래서 존재 여부가 아니라 실제 유효성을 검사해 재발급 여부를 정한다.
    """
    signed = request.cookies.get(SIGNED_COOKIE)
    raw = request.cookies.get(RAW_TOKEN_COOKIE)
    if not signed or not raw:
        return False
    serializer = URLSafeTimedSerializer(settings.SECRET_KEY, salt="fastapi-csrf-token")
    try:
        decoded = serializer.loads(signed, max_age=_MAX_AGE)
    except (BadData, SignatureExpired):
        return False
    return decoded == raw


class CsrfMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        csrf_protect = CsrfProtect()

        if request.method not in SAFE_METHODS:
            content_type = request.headers.get("content-type", "")
            try:
                # 먼저 body()로 캐싱해야 한다 — BaseHTTPMiddleware에서 stream()을 직접
                # 소비(form() 내부 동작)하면 하위 라우트에는 빈 바디가 전달되는 Starlette 특성 때문.
                await request.body()
                if "application/json" in content_type:
                    await request.json()
                else:
                    await request.form()
                await csrf_protect.validate_csrf(request)
            except Exception:
                return JSONResponse(
                    {"detail": "CSRF 토큰이 없거나 유효하지 않습니다. 페이지를 새로고침한 뒤 다시 시도하세요."},
                    status_code=403,
                )

        response = await call_next(request)

        # 안전한(읽기 전용) 요청에서 토큰 쌍이 없거나 만료됐으면 새로 발급
        # — 로그인 전 /login GET 등에서도 동작해야 하고, 탭을 오래 열어둬 서명이
        # 만료된 경우에도 새로고침 한 번으로 항상 복구되어야 한다.
        if request.method in SAFE_METHODS and not _existing_pair_valid(request):
            raw_token, signed_token = csrf_protect.generate_csrf_tokens()
            csrf_protect.set_csrf_cookie(signed_token, response)
            response.set_cookie(
                RAW_TOKEN_COOKIE,
                raw_token,
                max_age=_MAX_AGE,
                path="/",
                samesite="lax",
                secure=_IS_PROD,
                httponly=False,  # JS가 폼에 채워 넣기 위해 읽어야 함
            )
        return response
