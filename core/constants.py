"""내부거래 대사 도메인 상수 — 거래유형(계정타입) 목록, 역방향 매핑, 통화 마스터"""

# (코드, 한국어 라벨, 영어 라벨)
ACCOUNT_TYPES = [
    ("SALES", "매출", "Sales"),
    ("PURCHASES", "매입", "Purchases"),
    ("AR", "매출채권", "Accounts Receivable"),
    ("AP", "매입채무", "Accounts Payable"),
    ("OTHER_RECEIVABLES", "기타채권", "Other Receivables"),
    ("OTHER_PAYABLES", "기타채무", "Other Payables"),
    ("INCOME", "수익", "Income"),
    ("EXPENSES", "비용", "Expenses"),
    ("OTHERS", "기타", "Others"),
]

ACCOUNT_TYPE_LABEL_KO = {code: ko for code, ko, en in ACCOUNT_TYPES}
ACCOUNT_TYPE_LABEL_EN = {code: en for code, ko, en in ACCOUNT_TYPES}

# Upload 탭 분리 기준 — 상품/재화 관련 내부거래(Goods) vs 그 외(Others)
GOODS_TYPES = ["SALES", "PURCHASES", "AR", "AP"]
OTHERS_TYPES = ["OTHER_RECEIVABLES", "OTHER_PAYABLES", "INCOME", "EXPENSES", "OTHERS"]

# 내 계정유형 -> 상대법인이 반대편에서 신고해야 할 계정유형 (Compare 탭 대사 로직용, 1차/정밀 대사)
RECIPROCAL = {
    "SALES": "PURCHASES",
    "PURCHASES": "SALES",
    "AR": "AP",
    "AP": "AR",
    "OTHER_RECEIVABLES": "OTHER_PAYABLES",
    "OTHER_PAYABLES": "OTHER_RECEIVABLES",
    "INCOME": "EXPENSES",
    "EXPENSES": "INCOME",
    "OTHERS": "OTHERS",
}

# 성격군(claim/obligation/revenue/cost) — 계정과목(coa_type)이 서로 달라도 채권끼리, 채무끼리,
# 수익끼리, 비용끼리 총액만 맞으면 단순 분류 차이로 인정하는 3차(최종) 대사 그룹핑.
# 예: 한쪽은 AR(매출채권)로, 상대는 OTHER_PAYABLES(기타채무)로 잡아도 두 계정의 성격상
# "내 채권 = 상대 채무"이므로 총액이 맞으면 실제 차이(MISMATCH)가 아니라 분류 차이로 본다.
GROUP_OF_TYPE = {
    "AR": "CLAIM", "OTHER_RECEIVABLES": "CLAIM",
    "AP": "OBLIGATION", "OTHER_PAYABLES": "OBLIGATION",
    "SALES": "REVENUE", "INCOME": "REVENUE",
    "PURCHASES": "COST", "EXPENSES": "COST",
    "OTHERS": "OTHERS",
}
GROUP_RECIPROCAL = {
    "CLAIM": "OBLIGATION",
    "OBLIGATION": "CLAIM",
    "REVENUE": "COST",
    "COST": "REVENUE",
    "OTHERS": "OTHERS",
}
GROUP_LABEL_KO = {"CLAIM": "채권성", "OBLIGATION": "채무성", "REVENUE": "수익성", "COST": "비용성", "OTHERS": "기타"}
GROUP_LABEL_EN = {"CLAIM": "Claim", "OBLIGATION": "Obligation", "REVENUE": "Revenue", "COST": "Cost", "OTHERS": "Others"}

# 마스터 통화 코드 (엑셀 업로드/수기입력 유효성 검사 기준)
CURRENCIES = [
    "KRW", "USD", "EUR", "CNY", "JPY", "VND", "THB", "MYR", "IDR", "PHP",
    "MXN", "BRL", "TWD", "HKD", "SGD", "KZT", "UZS", "KGS", "MNT", "TRY",
    "AUD", "CAD", "GBP", "INR", "COP", "NZD", "RUB",
]
