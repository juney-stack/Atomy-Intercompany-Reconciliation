from datetime import datetime, timezone
from sqlalchemy import (
    Boolean, Column, Date, DateTime, Float, ForeignKey,
    Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import relationship

from core.database import Base


def _now():
    return datetime.now(timezone.utc)


# ──────────────────────────────────────────────
# 사용자 & 권한
# ──────────────────────────────────────────────

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    name = Column(String(100), nullable=False)
    password_hash = Column(String(255), nullable=False)
    role = Column(String(20), default="user", nullable=False)  # admin | user
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=_now)

    companies = relationship("UserCompany", back_populates="user", cascade="all, delete-orphan")


class Company(Base):
    __tablename__ = "companies"

    id = Column(Integer, primary_key=True)
    code = Column(String(10), unique=True, nullable=False, index=True)
    name = Column(String(200), nullable=False)
    currency = Column(String(10), default="KRW")
    is_active = Column(Boolean, default=True)

    user_assignments = relationship("UserCompany", back_populates="company")
    hq_reported = relationship("HQReported", back_populates="company", cascade="all, delete-orphan")
    tb_entries = relationship("TBEntry", back_populates="company", cascade="all, delete-orphan")
    remarks = relationship("Remark", back_populates="company", cascade="all, delete-orphan")
    exchange_rates = relationship("ExchangeRate", back_populates="company", cascade="all, delete-orphan")


class UserCompany(Base):
    """담당자 ↔ 법인 다대다"""
    __tablename__ = "user_companies"

    user_id = Column(Integer, ForeignKey("users.id"), primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), primary_key=True)

    user = relationship("User", back_populates="companies")
    company = relationship("Company", back_populates="user_assignments")


# ──────────────────────────────────────────────
# 기간 관리
# ──────────────────────────────────────────────

class Period(Base):
    __tablename__ = "periods"

    id = Column(Integer, primary_key=True)
    year = Column(Integer, nullable=False)
    quarter = Column(Integer, nullable=False, default=1)   # 1 | 2 | 3 | 4
    label = Column(String(50), nullable=False)    # "2024 FY", "2024 Q4" 등
    end_date = Column(DateTime, nullable=False)
    status = Column(String(20), default="open")   # open | closed
    created_at = Column(DateTime, default=_now)

    __table_args__ = (
        UniqueConstraint("year", "quarter", name="uq_period_year_quarter"),
    )

    hq_reported = relationship("HQReported", back_populates="period", cascade="all, delete-orphan")
    tb_entries = relationship("TBEntry", back_populates="period", cascade="all, delete-orphan")
    remarks = relationship("Remark", back_populates="period", cascade="all, delete-orphan")
    exchange_rates = relationship("ExchangeRate", back_populates="period", cascade="all, delete-orphan")


# ──────────────────────────────────────────────
# 계정과목 체계 (COA) — 본사 표준, 전사 공통
# ──────────────────────────────────────────────

class COAItem(Base):
    """FS01/FS02 계정 구조 (업로드된 템플릿 파일에서 파싱)"""
    __tablename__ = "coa_items"

    id = Column(Integer, primary_key=True)
    account_code = Column(String(20), nullable=True)    # 소계행은 None
    account_name = Column(String(200), nullable=False)
    name_ko = Column(String(200))        # 한국어 계정명
    name_en = Column(String(200))        # 영어 계정명
    sheet = Column(String(10), nullable=False)           # "FS01" | "FS02"
    # 내부거래 대사 거래유형 — SALES|PURCHASES|AR|AP|OTHER_RECEIVABLES|OTHER_PAYABLES|INCOME|EXPENSES|OTHERS (미분류는 None)
    account_type = Column(String(30), nullable=True)
    level1 = Column(String(150))
    level2 = Column(String(150))
    level3 = Column(String(150))
    level4 = Column(String(150))
    level5 = Column(String(150))
    sort_order = Column(Integer, nullable=False)
    is_total = Column(Boolean, default=False)            # 소계·합계 행 여부


class IntercompanyMapping(Base):
    """내부거래 대사 계정 매핑 — 내 계정과목(reference)이 상대법인 쪽에서는 어떤 계정과목(compare)으로
    잡혀야 페어링되는지 정의한다. 방향성이 있어 A→B, B→A 두 행을 관리자가 각각 등록한다
    (예: Sales 41101020→51101010, Purchases 51101010→41101020).
    1차(정밀) 대사는 이 표의 reference_code/compare_code 1:1 매칭으로 수행하고,
    실패 시 coa_type이 같은 계정끼리 묶은 2차(성격군) 총액 비교로 넘어간다."""
    __tablename__ = "intercompany_mappings"

    id = Column(Integer, primary_key=True)
    coa_type = Column(String(30), nullable=False)   # 표시용 분류명 — 저장 시 reference_code 계정의 실제 COAItem.account_type을 그대로 복사(자유 입력 아님)
    reference_code = Column(String(20), unique=True, nullable=False, index=True)   # 내 계정과목 코드
    compare_code = Column(String(20), nullable=False)   # 상대법인 쪽 대응 계정과목 코드
    updated_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class EquityKrwOverride(Base):
    """FS01 자본(Equity) 리프 계정의 KRW 환산 수기 입력값 (환율 자동환산 대상 제외)"""
    __tablename__ = "equity_krw_overrides"
    __table_args__ = (
        UniqueConstraint("period_id", "company_id", "account_code", name="uq_equity_krw"),
    )

    id = Column(Integer, primary_key=True)
    period_id = Column(Integer, ForeignKey("periods.id"), nullable=False)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    account_code = Column(String(20), nullable=False)
    reported_krw = Column(Float)
    audited_krw = Column(Float)
    updated_at = Column(DateTime, default=_now, onupdate=_now)


class COAConfirmation(Base):
    """연도·분기별 CoA 확정 이력"""
    __tablename__ = "coa_confirmations"
    __table_args__ = (
        UniqueConstraint("year", "quarter", name="uq_coa_confirmation_year_quarter"),
    )

    id = Column(Integer, primary_key=True)
    year = Column(Integer, nullable=False)
    quarter = Column(Integer, nullable=False, default=1)   # 1 | 2 | 3 | 4
    fs01_count = Column(Integer, default=0)
    fs02_count = Column(Integer, default=0)
    confirmed_at = Column(DateTime, default=_now)
    confirmed_by = Column(Integer, ForeignKey("users.id"), nullable=True)


# ──────────────────────────────────────────────
# 본사 보고 수치 (연결패키지 → DATA 시트)
# ──────────────────────────────────────────────

class HQReported(Base):
    __tablename__ = "hq_reported"
    __table_args__ = (
        UniqueConstraint("period_id", "company_id", "account_code", name="uq_hq_reported"),
    )

    id = Column(Integer, primary_key=True)
    period_id = Column(Integer, ForeignKey("periods.id"), nullable=False)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    account_code = Column(String(20), nullable=False, index=True)
    account_name = Column(String(200))
    amount = Column(Float, default=0.0)

    period = relationship("Period", back_populates="hq_reported")
    company = relationship("Company", back_populates="hq_reported")


# ──────────────────────────────────────────────
# 현지 감사 시산표 (자회사 담당자 입력)
# ──────────────────────────────────────────────

class TBEntry(Base):
    __tablename__ = "tb_entries"

    id = Column(Integer, primary_key=True)
    period_id = Column(Integer, ForeignKey("periods.id"), nullable=False)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    account_code = Column(String(20), nullable=False, index=True)
    account_name = Column(String(200))
    debit = Column(Float, default=0.0)
    credit = Column(Float, default=0.0)
    comment = Column(Text)
    created_by = Column(Integer, ForeignKey("users.id"))
    updated_at = Column(DateTime, default=_now, onupdate=_now)

    period = relationship("Period", back_populates="tb_entries")
    company = relationship("Company", back_populates="tb_entries")


# ──────────────────────────────────────────────
# 차이 소명
# ──────────────────────────────────────────────

class Remark(Base):
    __tablename__ = "remarks"
    __table_args__ = (
        UniqueConstraint("period_id", "company_id", "account_code", "sheet", name="uq_remark"),
    )

    id = Column(Integer, primary_key=True)
    period_id = Column(Integer, ForeignKey("periods.id"), nullable=False)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    account_code = Column(String(20), nullable=False)
    sheet = Column(String(10), nullable=False)    # "FS01" | "FS02"
    text = Column(Text)
    # GAAP_DIFF | AUDIT_ADJ | EXPLAINED | UNEXPLAINED
    diff_code = Column(String(20), default="UNEXPLAINED")
    updated_by = Column(Integer, ForeignKey("users.id"))
    updated_at = Column(DateTime, default=_now, onupdate=_now)
    hq_reviewed = Column(Boolean, default=False)
    hq_reviewed_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    hq_reviewed_at = Column(DateTime, nullable=True)

    period = relationship("Period", back_populates="remarks")
    company = relationship("Company", back_populates="remarks")


# ──────────────────────────────────────────────
# 환율
# ──────────────────────────────────────────────

class ExchangeRate(Base):
    __tablename__ = "exchange_rates"
    __table_args__ = (
        UniqueConstraint("period_id", "company_id", name="uq_exchange_rate"),
    )

    id = Column(Integer, primary_key=True)
    period_id = Column(Integer, ForeignKey("periods.id"), nullable=False)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    closing_rate = Column(Float)   # B/S용 기말환율
    avg_rate = Column(Float)       # P/L용 평균환율

    period = relationship("Period", back_populates="exchange_rates")
    company = relationship("Company", back_populates="exchange_rates")


class CurrencyRate(Base):
    """연도별 통화 환율 마스터 (관리자 수동 입력)"""
    __tablename__ = "currency_rates"
    __table_args__ = (
        UniqueConstraint("year", "currency", name="uq_currency_rate"),
    )

    id = Column(Integer, primary_key=True)
    year = Column(Integer, nullable=False, index=True)
    currency = Column(String(10), nullable=False)
    closing_rate = Column(Float)   # 기말환율
    avg_rate = Column(Float)       # 평균환율
    updated_at = Column(DateTime, default=_now, onupdate=_now)


# ──────────────────────────────────────────────
# 내부거래 대사 (Intercompany Reconciliation) — Upload/Compare
# ──────────────────────────────────────────────

class IcEntry(Base):
    """법인이 특정 상대법인(CounterParty)을 상대로 입력한 내부거래 라인.

    account_code는 COAItem.account_code를 참조 — 거래유형(Transaction Type)은
    이 항목에 별도로 저장하지 않고, 계정에 매핑된 COAItem.account_type을
    조회 시점에 조인해서 사용한다(계정 하나가 유형 하나를 대표).
    """
    __tablename__ = "ic_entries"

    id = Column(Integer, primary_key=True)
    period_id = Column(Integer, ForeignKey("periods.id"), nullable=False)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)         # 업체(Entity)
    counterparty_id = Column(Integer, ForeignKey("companies.id"), nullable=False)    # CounterParty
    txn_date = Column(Date, nullable=True)              # 엑셀 "Date" — Recognition(인식일자)
    account_code = Column(String(20), nullable=False, index=True)   # 엑셀 "COA_CODE"
    # 실제 업로드된 시트/탭 — "goods"(IT01) | "others"(IT02). 계정과목의 account_type과는 무관하다.
    # Upload(Others)/IT02는 모든 계정을 허용하므로, 우연히 GOODS 계열 계정이 IT02로 들어와도
    # 이 값 기준으로 Upload(Others)에만 표시되어야 한다(과거 데이터는 NULL — 조회 시 account_type로 대체 추정).
    upload_scope = Column(String(10), nullable=True)
    gl_name = Column(String(200), nullable=True)         # 엑셀 "G/L name" (참고용)
    currency = Column(String(10), nullable=False, default="KRW")    # 엑셀 "CURRENCY_CODE"
    amount = Column(Float, default=0.0)                  # 엑셀 "AMOUNT_TC"
    local_currency = Column(String(10), nullable=True)   # 엑셀 "LC(local currency)"
    local_amount = Column(Float, nullable=True)          # 엑셀 "LC amount"
    description = Column(String(300))                    # 엑셀 "Text" — Memo
    created_by = Column(Integer, ForeignKey("users.id"))
    created_at = Column(DateTime, default=_now)
    updated_at = Column(DateTime, default=_now, onupdate=_now)

    period = relationship("Period")
    company = relationship("Company", foreign_keys=[company_id])
    counterparty = relationship("Company", foreign_keys=[counterparty_id])
