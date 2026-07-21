"""DB 데이터 → Excel 파일 생성 (Main·TrialBalance·FS01·FS02 시트)"""
from __future__ import annotations

from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy.orm import Session

from models.models import Company, ExchangeRate, HQReported, Period, TBEntry
from services.fs_calculator import calculate_fs

# ─── 색상 정의 ────────────────────────────────────────────────
_HEADER_FILL = PatternFill("solid", fgColor="1F4E79")   # 진파랑
_SUBHEADER_FILL = PatternFill("solid", fgColor="2E75B6") # 중간파랑
_TOTAL_FILL = PatternFill("solid", fgColor="D6E4F0")    # 연파랑
_DIFF_FILL = PatternFill("solid", fgColor="FFF2CC")     # 연노랑 (차이 있음+소명완료)
_UNEXP_FILL = PatternFill("solid", fgColor="FFD7D7")    # 연빨강 (미소명)
_WHITE_FONT = Font(color="FFFFFF", bold=True)
_HEADER_FONT = Font(color="FFFFFF", bold=True, size=9)
_THIN_BORDER = Border(
    left=Side(style="thin"), right=Side(style="thin"),
    top=Side(style="thin"), bottom=Side(style="thin"),
)


def export_to_excel(period_id: int, company_id: int, db: Session, output_path: str) -> None:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)  # 기본 시트 제거

    period = db.query(Period).get(period_id)
    company = db.query(Company).get(company_id)
    er = db.query(ExchangeRate).filter_by(period_id=period_id, company_id=company_id).first()

    _write_main_sheet(wb, period, company, er)
    _write_tb_sheet(wb, period_id, company_id, db)
    _write_fs_sheet(wb, "FS01", period_id, company_id, db, er)
    _write_fs_sheet(wb, "FS02", period_id, company_id, db, er)

    wb.save(output_path)


# ─── Main 시트 ────────────────────────────────────────────────

def _write_main_sheet(wb, period, company, er):
    ws = wb.create_sheet("Main")
    ws.column_dimensions["A"].width = 25
    ws.column_dimensions["B"].width = 35

    def row(label, value, row_num):
        c_label = ws.cell(row=row_num, column=1, value=label)
        c_val = ws.cell(row=row_num, column=2, value=value)
        c_label.font = Font(bold=True)
        c_val.alignment = Alignment(horizontal="left")

    title = ws.cell(row=1, column=1, value="TB 차이분석 — 회사 정보")
    title.font = Font(bold=True, size=14, color="1F4E79")

    row("법인 코드", company.code if company else "", 3)
    row("법인명", company.name if company else "", 4)
    row("보고통화", company.currency if company else "", 5)
    row("기간", period.label if period else "", 6)
    row("기간 종료일", str(period.end_date.date()) if period else "", 7)
    row("기말환율 (B/S)", er.closing_rate if er else "", 9)
    row("평균환율 (P/L)", er.avg_rate if er else "", 10)


# ─── TrialBalance(TB) 시트 ────────────────────────────────────

def _write_tb_sheet(wb, period_id: int, company_id: int, db: Session):
    ws = wb.create_sheet("TrialBalance(TB)")

    headers = ["계정코드", "차변 (Debit)", "대변 (Credit)", "순액 (Net)", "비고"]
    widths = [18, 20, 20, 20, 40]
    for col, (h, w) in enumerate(zip(headers, widths), 1):
        ws.column_dimensions[get_column_letter(col)].width = w
        c = ws.cell(row=1, column=col, value=h)
        c.fill = _HEADER_FILL
        c.font = _HEADER_FONT
        c.alignment = Alignment(horizontal="center")
        c.border = _THIN_BORDER

    entries = (
        db.query(TBEntry)
        .filter_by(period_id=period_id, company_id=company_id)
        .order_by(TBEntry.account_code)
        .all()
    )

    for row_idx, entry in enumerate(entries, 2):
        net = (entry.debit or 0) - (entry.credit or 0)
        values = [entry.account_code, entry.debit or 0, entry.credit or 0, net, entry.comment or ""]
        for col, val in enumerate(values, 1):
            c = ws.cell(row=row_idx, column=col, value=val)
            c.border = _THIN_BORDER
            if col in (2, 3, 4):
                c.number_format = "#,##0.00"
                c.alignment = Alignment(horizontal="right")


# ─── FS01 / FS02 시트 ────────────────────────────────────────


def _build_sum_formula(positions: list[int]) -> str:
    """소계 행의 자식 리프 위치(rows 리스트 0-index) → Excel "=SUM(...)" 수식 문자열.

    연속된 행은 D5:D10 같은 범위로 묶고, 끊긴 구간은 콤마로 이어 붙인다.
    데이터가 2행부터 시작하므로 0-index position → Excel 행 번호는 position+2.
    """
    excel_rows = sorted(p + 2 for p in positions)
    parts: list[str] = []
    start = prev = excel_rows[0]
    for r in excel_rows[1:]:
        if r == prev + 1:
            prev = r
            continue
        parts.append(f"D{start}" if start == prev else f"D{start}:D{prev}")
        start = prev = r
    parts.append(f"D{start}" if start == prev else f"D{start}:D{prev}")
    return "=SUM(" + ",".join(parts) + ")"


def _write_fs_sheet(wb, sheet: str, period_id: int, company_id: int, db: Session, er):
    ws = wb.create_sheet(sheet)

    headers = ["계정코드", "계정명", "본사보고 (K)", "감사수치 (L)", "차이 (N)", "소명 (O)", "분류"]
    widths = [16, 45, 20, 20, 20, 50, 15]
    for col, (h, w) in enumerate(zip(headers, widths), 1):
        ws.column_dimensions[get_column_letter(col)].width = w
        c = ws.cell(row=1, column=col, value=h)
        c.fill = _HEADER_FILL
        c.font = _HEADER_FONT
        c.alignment = Alignment(horizontal="center")
        c.border = _THIN_BORDER

    rows = calculate_fs(sheet, period_id, company_id, db)

    for row_idx, row in enumerate(rows, 2):
        # 합계(소계) 행은 값 대신 "=SUM(...)" 수식을 넣어 감사자가 엑셀에서 직접
        # 검산할 수 있게 한다. 리프 합산만으로 정확히 재현 안 되는 행(계산행·부호 혼합
        # 소계)은 fs_calculator가 formula_positions를 None으로 두므로 기존처럼 값을 쓴다.
        audited_value = (
            _build_sum_formula(row.formula_positions) if row.formula_positions else row.audited
        )
        values = [
            row.account_code or "",
            row.account_name,
            row.reported,
            audited_value,
            row.variance,
            row.remark_text or "",
            row.diff_code,
        ]

        # 행 색상 결정
        if row.is_total:
            fill = _TOTAL_FILL
            bold = True
        elif abs(row.variance) < 1e-6:
            fill = None
            bold = False
        elif row.diff_code == "UNEXPLAINED":
            fill = _UNEXP_FILL
            bold = False
        else:
            fill = _DIFF_FILL
            bold = False

        for col, val in enumerate(values, 1):
            c = ws.cell(row=row_idx, column=col, value=val)
            c.border = _THIN_BORDER
            c.font = Font(bold=bold, size=9)
            if fill:
                c.fill = fill
            if col in (3, 4, 5):
                c.number_format = "#,##0.00"
                c.alignment = Alignment(horizontal="right")
