"""시간대 유틸 — 서버/작업자 로케일과 무관하게 화면에는 항상 KST로 표시"""
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))


def to_kst(dt: datetime | None) -> datetime | None:
    """DB에 저장된 시각(UTC, naive 여도 UTC로 간주)을 KST로 변환해 반환.

    해외에서 업로드하더라도 저장은 UTC(_now())로 일관되게 하고, 화면 표시만
    KST로 통일한다 — 그래야 담당자 위치와 무관하게 "업로드 시각"이 한국 기준으로 맞는다.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KST)
