from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings

# 과거 소스코드 기본값·흔히 쓰이는 취약 비밀번호 — .env에 이 값이 그대로 있으면 앱 구동을 차단한다
_WEAK_ADMIN_PASSWORDS = {
    "admin1234!", "admin1234", "admin", "password", "changeme", "1234", "12345678",
}


class Settings(BaseSettings):
    SECRET_KEY: str = "dev-secret-key-change-in-production"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480  # 8시간

    DATABASE_URL: str = "sqlite:///./ic_recon.db"
    APP_NAME: str = "내부거래 대사 시스템"

    # "production"일 때만 인증 쿠키에 Secure 플래그 적용 (HTTPS 배포 환경, 예: Render)
    ENVIRONMENT: str = "development"

    # 최초 관리자 계정 자동 생성용 — 기본값 없이 .env에서 반드시 주입해야 하고,
    # 알려진 취약 비밀번호를 그대로 쓰면 앱이 아예 뜨지 않는다.
    ADMIN_EMAIL: str = "admin@yourcompany.com"
    ADMIN_PASSWORD: str
    ADMIN_NAME: str = "관리자"

    model_config = {"env_file": ".env", "extra": "ignore"}

    @field_validator("ADMIN_PASSWORD")
    @classmethod
    def _reject_weak_admin_password(cls, v: str) -> str:
        if not v or v.strip().lower() in _WEAK_ADMIN_PASSWORDS:
            raise ValueError(
                "ADMIN_PASSWORD가 비어있거나 알려진 취약 비밀번호입니다. "
                ".env 파일의 ADMIN_PASSWORD를 추측하기 어려운 값으로 설정하세요."
            )
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
