"""내부거래 대사 Upload 탭 — 실제 업로드 양식(IT01/IT02) 파싱/검증, 엑셀 내보내기

양식 컬럼(두 시트 공통, 1행=헤더, 2행부터 데이터):
  COUNTER_PARTY_CODE | Date | COA_CODE | G/L name | CURRENCY_CODE |
  AMOUNT_TC | LC(local currency) | LC amount | Text

IT01 시트 = Upload(Goods), IT02 시트 = Upload(Others)로 분류되어 업로드된다.
"""
from datetime import date, datetime, time, timedelta
from io import BytesIO

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

_HEADER_FILL = PatternFill("solid", fgColor="1F4E79")
_HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
_CELL_FONT = Font(name="Calibri", size=11, bold=True)
_THIN_SIDE = Side(style="thin", color="000000")
_ALL_BORDERS = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)
_CENTER = Alignment(horizontal="center", vertical="center")

SHEET_SCOPES = {"IT01": "goods", "IT02": "others"}


def _is_blank_cell(value) -> bool:
    """빈 셀 또는 실질적으로 값이 없는 셀(0, 00:00 시각 등)인지 판정.

    엑셀에서 수식/서식이 남아있는 '빈 줄'은 공백 문자열이 아니라 0이나
    자정(00:00) 시각으로 채워지는 경우가 있어, 그런 값도 공란으로 취급한다.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (int, float)):
        return value == 0
    if isinstance(value, time):
        return value == time(0, 0)
    return False


def _parse_date(value):
    """엑셀 Date 셀 값을 date로 변환.

    셀 서식이 "날짜"가 아니라 "숫자/일반"으로 남아있으면 openpyxl이 datetime이 아니라
    엑셀 일련번호(1899-12-30 기준 경과일수)를 그대로 돌려준다 — 이 경우를 놓치면
    사용자가 숫자를 입력해도 거래일자가 조용히 빈 값으로 사라진다.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        try:
            return (datetime(1899, 12, 30) + timedelta(days=float(value))).date()
        except (OverflowError, ValueError):
            return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y.%m.%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_upload_workbook(file_bytes: bytes, coa_type_by_code: dict, type_scope_map: dict,
                          valid_entity_codes: set, valid_currencies: set, period_year: int = None,
                          coa_name_by_code: dict = None, own_company_code: str = None,
                          lang: str = "ko") -> tuple:
    """IT01/IT02 두 시트를 모두 읽어 스코프별로 파싱 + 검증한다.

    coa_type_by_code: {account_code: account_type}
    type_scope_map: {"goods": [account_type,...], "others": [account_type,...]}
    period_year: 현재 결산연도 — 거래일자가 이 연도를 초과하면 오류 처리한다.
    coa_name_by_code: {account_code: account_name} — G/L name은 엑셀 파일의 값을 신뢰하지 않고
    항상 이 등록된 CoA 계정명으로 덮어쓴다(COA_CODE만 정확히 입력하면 자동으로 반영됨).
    own_company_code: 업로드하는 본인 법인코드 — COUNTER_PARTY_CODE에 본인 코드를 입력하면 오류 처리한다.
    lang: 오류 메시지 언어("ko"/"en") — 업로드 화면의 언어 쿠키를 그대로 전달받는다.

    반환값: (parsed: {"goods": [...], "others": [...]}, errors: [str, ...])
    errors가 있으면 parsed는 무시하고 아무것도 저장하지 말아야 한다(업로드 전 검증 실패).
    """
    en = lang == "en"
    wb = load_workbook(BytesIO(file_bytes), data_only=True)

    parsed = {"goods": [], "others": []}
    errors_by_sheet = {sheet_name: [] for sheet_name in SHEET_SCOPES}

    for sheet_name, scope in SHEET_SCOPES.items():
        if sheet_name not in wb.sheetnames:
            continue
        ws = wb[sheet_name]
        allowed_types = set(type_scope_map.get(scope, []))
        sheet_errors_out = errors_by_sheet[sheet_name]

        for idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            row9 = (list(row) + [None] * 9)[:9] if row else [None] * 9
            if all(_is_blank_cell(v) for v in row9):
                continue  # 완전히 빈 행(공백 줄, 혹은 전체 0으로 채워진 수식 잔여 행)은 무시
            cp_code, txn_date_raw, account_code, gl_name, currency, amount_tc, local_currency, local_amount, text = row9

            cp_code = str(cp_code).strip() if cp_code is not None else ""
            account_code = str(account_code).strip() if account_code is not None else ""
            currency = str(currency).strip().upper() if currency is not None else ""
            local_currency = str(local_currency).strip().upper() if local_currency not in (None, "") else None

            prefix = f"Row {idx}" if en else f"{idx}행"
            row_errors = []

            parsed_txn_date = _parse_date(txn_date_raw)
            if not _is_blank_cell(txn_date_raw) and parsed_txn_date is None:
                row_errors.append(
                    f"Date '{txn_date_raw}' could not be recognized as a date (e.g. 2025-12-01)."
                    if en else f"Date '{txn_date_raw}' 값을 날짜로 인식할 수 없습니다 (예: 2025-12-01)."
                )
            if period_year is not None and parsed_txn_date and parsed_txn_date.year > period_year:
                row_errors.append(
                    f"Transaction date ({parsed_txn_date.isoformat()}) cannot be later than the period year ({period_year})."
                    if en else f"거래일자({parsed_txn_date.isoformat()})가 결산연도({period_year})를 초과할 수 없습니다."
                )

            if not account_code:
                row_errors.append("COA_CODE is blank." if en else "COA_CODE가 비어 있습니다.")
            elif account_code not in coa_type_by_code:
                row_errors.append(
                    f"COA_CODE '{account_code}' is not a registered account code."
                    if en else f"COA_CODE '{account_code}'는 등록되지 않은 계정코드입니다."
                )
            elif allowed_types and coa_type_by_code[account_code] not in allowed_types:
                row_errors.append(
                    f"COA_CODE '{account_code}' is not within this sheet's ({sheet_name}) allowed transaction types."
                    if en else f"COA_CODE '{account_code}'는 이 시트({sheet_name})의 거래유형 범위에 속하지 않습니다."
                )

            if not cp_code:
                row_errors.append("COUNTER_PARTY_CODE is blank." if en else "COUNTER_PARTY_CODE가 비어 있습니다.")
            elif cp_code not in valid_entity_codes:
                row_errors.append(
                    f"COUNTER_PARTY_CODE '{cp_code}' is not a registered company code."
                    if en else f"COUNTER_PARTY_CODE '{cp_code}'는 등록되지 않은 법인코드입니다."
                )
            elif own_company_code and cp_code == own_company_code:
                row_errors.append(
                    f"COUNTER_PARTY_CODE '{cp_code}' is your own company code. Enter the counterparty's code instead."
                    if en else f"COUNTER_PARTY_CODE '{cp_code}'는 본인 법인코드입니다. 상대법인 코드를 입력하세요."
                )

            if not currency:
                row_errors.append("CURRENCY_CODE is blank." if en else "CURRENCY_CODE가 비어 있습니다.")
            elif currency not in valid_currencies:
                row_errors.append(
                    f"CURRENCY_CODE '{currency}' is not a registered currency."
                    if en else f"CURRENCY_CODE '{currency}'는 등록되지 않은 통화입니다."
                )

            if local_currency and local_currency not in valid_currencies:
                row_errors.append(
                    f"LC(local currency) '{local_currency}' is not a registered currency."
                    if en else f"LC(local currency) '{local_currency}'는 등록되지 않은 통화입니다."
                )

            amount_val = 0.0
            if amount_tc in (None, ""):
                row_errors.append("AMOUNT_TC is blank." if en else "AMOUNT_TC가 비어 있습니다.")
            else:
                try:
                    amount_val = float(amount_tc)
                except (TypeError, ValueError):
                    row_errors.append(
                        f"AMOUNT_TC '{amount_tc}' is not a number." if en else f"AMOUNT_TC '{amount_tc}'이(가) 숫자가 아닙니다."
                    )

            local_amount_val = None
            if local_amount not in (None, ""):
                try:
                    local_amount_val = float(local_amount)
                except (TypeError, ValueError):
                    row_errors.append(
                        f"LC amount '{local_amount}' is not a number." if en else f"LC amount '{local_amount}'이(가) 숫자가 아닙니다."
                    )

            if row_errors:
                sheet_errors_out.append(f"{prefix}: " + " / ".join(row_errors))
                continue  # 오류가 있는 행은 파싱 결과에 담지 않는다

            parsed[scope].append({
                "counterparty_code": cp_code,
                "txn_date": parsed_txn_date,
                "account_code": account_code,
                "gl_name": (coa_name_by_code or {}).get(account_code),
                "currency": currency,
                "amount": amount_val,
                "local_currency": local_currency,
                "local_amount": local_amount_val,
                "description": str(text).strip() if text else None,
            })

    errors = []
    for sheet_name in SHEET_SCOPES:
        rows = errors_by_sheet[sheet_name]
        if not rows:
            continue
        errors.append(f"[{sheet_name} upload errors]" if en else f"[{sheet_name} 업로드 오류사항]")
        errors.extend(rows)

    return parsed, errors


def export_entries(entries: list, sheet_name: str = "IT01") -> BytesIO:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name
    headers = ["Year", "Quarter", "Type", "Company", "CounterParty", "Transaction Date", "COA", "Currency", "Amount", "Memo", "Operator", "Operated"]
    for col, h in enumerate(headers, 1):
        cell = ws.cell(1, col, h)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.border = _ALL_BORDERS
        cell.alignment = _CENTER
    for r, e in enumerate(entries, start=2):
        row_values = [
            e["year"],
            e["quarter"],
            e["account_type_label"],
            e["company_code"],
            e["counterparty_code"],
            e["txn_date"].isoformat() if e.get("txn_date") else "",
            e["account_code"],
            e["currency"],
            e["amount"],
            e.get("description") or "",
            e.get("operator") or "",
            e["operated"].strftime("%Y-%m-%d %H:%M KST") if e.get("operated") else "",
        ]
        for col, value in enumerate(row_values, 1):
            cell = ws.cell(r, col, value)
            cell.font = _CELL_FONT
            cell.border = _ALL_BORDERS
            cell.alignment = _CENTER
    for i, w in enumerate([8, 8, 12, 12, 14, 16, 14, 10, 14, 26, 14, 18], 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def export_compare(rows: list, lang: str = "ko") -> BytesIO:
    """대사(Compare) 탭 요약 결과 내보내기 — 화면과 동일하게 내 데이터/매칭결과·차이/상대 데이터 순서."""
    status_label = {
        "EXACT_MATCH": ("완전일치", "Exact Match"),
        "BUCKET_MATCH": ("일치 (계정차이)", "Match (Account Diff)"),
        "GROUP_MATCH": ("일치 (성격군차이)", "Match (Type Diff)"),
        "TOTAL_MATCH": ("일치 (전체총액)", "Match (Total)"),
        "MISMATCH": ("불일치", "Mismatch"),
        "NO_DATA": ("상대방 미입력", "Not Reported"),
    }
    en = lang == "en"
    wb = Workbook()
    ws = wb.active
    ws.title = "Compare"
    headers = (
        ["Type", "Company", "CounterParty", "COA", "COA Name", "Currency", "Amount",
         "Match Result", "Variance", "Company", "CounterParty", "COA", "COA Name", "Amount"]
        if en else
        ["유형", "법인", "거래상대방", "COA", "계정명", "통화", "금액",
         "매칭결과", "차이", "법인", "거래상대방", "COA", "계정명", "금액"]
    )
    for col, h in enumerate(headers, 1):
        cell = ws.cell(1, col, h)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.border = _ALL_BORDERS
        cell.alignment = _CENTER
    for r, row in enumerate(rows, start=2):
        label_ko, label_en = status_label.get(row["status"], (row["status"], row["status"]))
        row_values = [
            row.get("account_type_label") or "",
            row.get("my_company_code") or "",
            row.get("counterparty_code") or "",
            row.get("account_code") or "",
            row.get("account_name") or "",
            row.get("currency") or "",
            row.get("my_amount") or 0.0,
            label_en if en else label_ko,
            row.get("variance") or 0.0,
            row.get("counterparty_code") or "",
            row.get("my_company_code") or "",
            row.get("their_account_code") or "",
            row.get("their_account_name") or "",
            row.get("their_amount") or 0.0,
        ]
        for col, value in enumerate(row_values, 1):
            cell = ws.cell(r, col, value)
            cell.font = _CELL_FONT
            cell.border = _ALL_BORDERS
            cell.alignment = _CENTER
    for i, w in enumerate([10, 10, 12, 12, 22, 10, 14, 16, 14, 10, 12, 12, 22, 14], 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
