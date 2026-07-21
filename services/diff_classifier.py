"""차이 분류 코드 정의 및 자동 분류 로직"""
from __future__ import annotations

DIFF_CODES = {
    "GAAP_DIFF": "K-GAAP ↔ 현지GAAP 기준 차이",
    "AUDIT_ADJ": "감사조정 (현지 반영, 본사 미반영)",
    "EXPLAINED": "소명 완료 (기타)",
    "UNEXPLAINED": "미소명",
    "NONE": "차이 없음",
}

_GAAP_KEYWORDS = {"gaap", "ifrs", "기준", "회계처리", "k-gaap", "accounting standard"}
_AUDIT_KEYWORDS = {"감사조정", "audit adjustment", "audit adj", "감사", "조정"}


def classify_from_text(text: str) -> str:
    """소명 텍스트에서 차이 분류 코드 자동 추론"""
    if not text or not text.strip():
        return "UNEXPLAINED"
    lower = text.lower()
    if any(k in lower for k in _GAAP_KEYWORDS):
        return "GAAP_DIFF"
    if any(k in lower for k in _AUDIT_KEYWORDS):
        return "AUDIT_ADJ"
    return "EXPLAINED"
