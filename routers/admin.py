"""Admin 라우터 — 사용자·법인·권한·CoA 관리 (관리자 전용)"""
from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, File, Form, Query, Request, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func as sqlfunc
from sqlalchemy.orm import Session
from pathlib import Path

from core.auth import hash_password
from core.constants import ACCOUNT_TYPE_LABEL_EN, ACCOUNT_TYPE_LABEL_KO, ACCOUNT_TYPES
from core.deps import get_admin_user, get_db
from models.models import (
    COAConfirmation, COAItem, Company, HQReported, IntercompanyMapping, Period, User, UserCompany,
)

router = APIRouter(prefix="/admin", tags=["admin"])
templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))


def _tpl(request, name: str, ctx: dict = None, status_code: int = 200):
    return templates.TemplateResponse(
        request=request,
        name=name,
        context=ctx or {},
        status_code=status_code,
    )


# ─── 사용자 관리 ───────────────────────────────────────────

@router.get("/users", response_class=HTMLResponse)
async def user_list(request: Request, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    users = db.query(User).order_by(User.created_at.desc()).all()
    companies = db.query(Company).filter_by(is_active=True).all()
    return _tpl(request, "admin/users.html", {"users": users, "companies": companies, "current_user": _})


@router.post("/users/create")
async def create_user(
    request: Request,
    email: str = Form(...),
    name: str = Form(...),
    password: str = Form(...),
    role: str = Form("user"),
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    if db.query(User).filter_by(email=email).first():
        users = db.query(User).all()
        companies = db.query(Company).filter_by(is_active=True).all()
        return _tpl(request, "admin/users.html", {
            "users": users,
            "companies": companies,
            "current_user": _,
            "error": f"이미 존재하는 이메일: {email}",
        })
    user = User(
        email=email,
        name=name,
        password_hash=hash_password(password),
        role=role,
        is_active=True,
    )
    db.add(user)
    db.commit()
    return RedirectResponse(url="/admin/users", status_code=302)


@router.get("/users/template")
async def download_user_template(_=Depends(get_admin_user)):
    """사용자 일괄 등록용 Excel 템플릿 다운로드"""
    import io
    import openpyxl
    from openpyxl.styles import PatternFill, Font, Alignment
    from fastapi.responses import StreamingResponse

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Users"

    # 헤더
    headers = ["email", "name", "password", "role", "company_codes"]
    header_fill = PatternFill("solid", fgColor="1F4E79")
    header_font = Font(color="FFFFFF", bold=True)
    for col, h in enumerate(headers, 1):
        cell = ws.cell(1, col, h)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")

    # 예시 행
    ws.cell(2, 1, "user@example.com")
    ws.cell(2, 2, "홍길동")
    ws.cell(2, 3, "Password1!")
    ws.cell(2, 4, "user")
    ws.cell(2, 5, "KZ00,AU00")

    # 안내 시트
    ws2 = wb.create_sheet("안내")
    ws2.cell(1, 1, "컬럼 설명")
    ws2.cell(2, 1, "email"); ws2.cell(2, 2, "로그인 이메일 (필수)")
    ws2.cell(3, 1, "name"); ws2.cell(3, 2, "사용자 이름 (필수)")
    ws2.cell(4, 1, "password"); ws2.cell(4, 2, "초기 비밀번호 (필수)")
    ws2.cell(5, 1, "role"); ws2.cell(5, 2, "admin 또는 user (기본값: user)")
    ws2.cell(6, 1, "company_codes"); ws2.cell(6, 2, "담당 법인코드 쉼표 구분 (예: KZ00,AU00)")

    col_widths = [30, 15, 20, 10, 25]
    for i, w in enumerate(col_widths, 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=user_template.xlsx"},
    )


@router.post("/users/upload")
async def upload_users(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    admin=Depends(get_admin_user),
):
    """Excel에서 사용자 일괄 등록"""
    import io
    import openpyxl

    if not file.filename.endswith((".xlsx", ".xlsm")):
        return RedirectResponse("/admin/users?error=xlsx 파일만 가능합니다", status_code=302)

    content = await file.read()
    wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    ws = wb.active

    created = skipped = errors = 0
    for r in range(2, ws.max_row + 1):
        email    = str(ws.cell(r, 1).value or "").strip()
        name     = str(ws.cell(r, 2).value or "").strip()
        password = str(ws.cell(r, 3).value or "").strip()
        role     = str(ws.cell(r, 4).value or "user").strip().lower()
        codes_raw = str(ws.cell(r, 5).value or "").strip()

        if not email or not password:
            continue

        if db.query(User).filter_by(email=email).first():
            skipped += 1
            continue

        if role not in ("admin", "user"):
            role = "user"

        try:
            user = User(
                email=email,
                name=name or email,
                password_hash=hash_password(password),
                role=role,
                is_active=True,
            )
            db.add(user)
            db.flush()

            for code in [c.strip() for c in codes_raw.split(",") if c.strip()]:
                company = db.query(Company).filter_by(code=code).first()
                if company:
                    db.add(UserCompany(user_id=user.id, company_id=company.id))

            db.commit()
            created += 1
        except Exception:
            db.rollback()
            errors += 1

    msg = f"{created}명 생성, {skipped}명 중복 건너뜀"
    if errors:
        msg += f", {errors}건 오류"
    return RedirectResponse(f"/admin/users?success={msg}", status_code=302)


@router.post("/users/{user_id}/toggle")
async def toggle_user(user_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user)):
    user = db.query(User).get(user_id)
    if not user:
        raise HTTPException(404)
    user.is_active = not user.is_active
    db.commit()
    return RedirectResponse(url="/admin/users", status_code=302)


@router.post("/users/{user_id}/reset-password")
async def reset_password(
    user_id: int,
    new_password: str = Form(...),
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    user = db.query(User).get(user_id)
    if not user:
        raise HTTPException(404)
    user.password_hash = hash_password(new_password)
    db.commit()
    return RedirectResponse(url="/admin/users", status_code=302)


@router.post("/users/{user_id}/delete")
async def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin=Depends(get_admin_user),
):
    user = db.query(User).get(user_id)
    if not user:
        raise HTTPException(404)
    if user.id == admin.id:
        return RedirectResponse(
            url="/admin/users?error=본인 계정은 삭제할 수 없습니다.", status_code=302
        )
    if user.role == "admin" and db.query(User).filter_by(role="admin").count() <= 1:
        return RedirectResponse(
            url="/admin/users?error=마지막 관리자 계정은 삭제할 수 없습니다.", status_code=302
        )
    db.delete(user)
    db.commit()
    return RedirectResponse(url=f"/admin/users?success={user.email} 삭제됨", status_code=302)


# ─── 법인 권한 관리 ────────────────────────────────────────

@router.post("/users/{user_id}/assign")
async def assign_company(
    user_id: int,
    company_id: int = Form(...),
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    existing = db.query(UserCompany).filter_by(user_id=user_id, company_id=company_id).first()
    if not existing:
        db.add(UserCompany(user_id=user_id, company_id=company_id))
        db.commit()
    return RedirectResponse(url="/admin/users", status_code=302)


@router.post("/users/{user_id}/unassign/{company_id}")
async def unassign_company(
    user_id: int,
    company_id: int,
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    db.query(UserCompany).filter_by(user_id=user_id, company_id=company_id).delete()
    db.commit()
    return RedirectResponse(url="/admin/users", status_code=302)


# ─── 법인 관리 ─────────────────────────────────────────────

@router.get("/companies", response_class=HTMLResponse)
async def company_list(
    request: Request,
    year: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    admin=Depends(get_admin_user),
):
    all_periods = db.query(Period).order_by(Period.end_date.desc()).all()
    available_years = sorted({p.year for p in all_periods}, reverse=True)
    selected_year = year if year in available_years else None

    all_companies = db.query(Company).order_by(Company.code).all()

    # 연도별 법인 HQ 업로드 현황: company_id → 연도 리스트 (최신순 정렬)
    # 템플릿에서 set()/sort 없이 바로 쓸 수 있게 여기서 정렬까지 완료
    _years_set: dict[int, set[int]] = {}
    for p in all_periods:
        rows = db.query(HQReported.company_id).filter_by(period_id=p.id).distinct().all()
        for (cid,) in rows:
            _years_set.setdefault(cid, set()).add(p.year)
    company_years = {cid: sorted(ys, reverse=True) for cid, ys in _years_set.items()}

    if selected_year:
        period_ids = [p.id for p in all_periods if p.year == selected_year]
        if period_ids:
            hq_cids = {r[0] for r in db.query(HQReported.company_id).filter(
                HQReported.period_id.in_(period_ids)
            ).distinct().all()}
        else:
            hq_cids = set()
        companies = [c for c in all_companies if c.id in hq_cids]
    else:
        companies = all_companies

    return _tpl(request, "admin/companies.html", {
        "companies": companies,
        "all_companies": all_companies,
        "company_years": company_years,
        "available_years": available_years,
        "selected_year": selected_year,
        "current_user": admin,
    })


@router.post("/companies/create")
async def create_company(
    code: str = Form(...),
    name: str = Form(...),
    currency: str = Form("KRW"),
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    if db.query(Company).filter_by(code=code).first():
        return RedirectResponse(url="/admin/companies?error=duplicate", status_code=302)
    db.add(Company(code=code.strip().upper(), name=name.strip(), currency=currency.strip().upper()))
    db.commit()
    return RedirectResponse(url="/admin/companies", status_code=302)


@router.get("/companies/template")
async def download_company_template(_=Depends(get_admin_user)):
    """법인명·통화 일괄 입력/수정용 Excel 템플릿 다운로드"""
    import io
    import openpyxl
    from openpyxl.styles import PatternFill, Font, Alignment
    from fastapi.responses import StreamingResponse

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Companies"

    headers = ["code", "name", "currency"]
    header_fill = PatternFill("solid", fgColor="1F4E79")
    header_font = Font(color="FFFFFF", bold=True)
    for col, h in enumerate(headers, 1):
        cell = ws.cell(1, col, h)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")

    ws.cell(2, 1, "KZ00")
    ws.cell(2, 2, "Atomy Kazakhstan LLC")
    ws.cell(2, 3, "KZT")

    ws2 = wb.create_sheet("안내")
    ws2.cell(1, 1, "컬럼 설명")
    ws2.cell(2, 1, "code"); ws2.cell(2, 2, "법인코드 (필수) — 이미 존재하는 코드면 법인명·통화를 수정, 없으면 새로 생성")
    ws2.cell(3, 1, "name"); ws2.cell(3, 2, "법인명 (필수)")
    ws2.cell(4, 1, "currency"); ws2.cell(4, 2, "통화 코드 (필수, 예: USD, KZT, KRW)")

    col_widths = [12, 35, 10]
    for i, w in enumerate(col_widths, 1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=company_template.xlsx"},
    )


@router.post("/companies/upload")
async def upload_companies(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    """Excel에서 법인명·통화 일괄 입력/수정 — 코드가 이미 있으면 수정, 없으면 생성"""
    import io
    import openpyxl

    if not file.filename.endswith((".xlsx", ".xlsm")):
        return RedirectResponse("/admin/companies?error=xlsx 파일만 가능합니다", status_code=302)

    content = await file.read()
    wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    ws = wb.active

    created = updated = skipped = errors = 0
    for r in range(2, ws.max_row + 1):
        code = str(ws.cell(r, 1).value or "").strip()
        name = str(ws.cell(r, 2).value or "").strip()
        currency = str(ws.cell(r, 3).value or "").strip()

        if not code or not name:
            if code or name or currency:
                skipped += 1
            continue

        try:
            existing = db.query(Company).filter(
                sqlfunc.upper(Company.code) == code.upper()
            ).first()
            if existing:
                existing.name = name
                if currency:
                    existing.currency = currency.upper()
                updated += 1
            else:
                db.add(Company(
                    code=code.upper(),
                    name=name,
                    currency=(currency or "USD").upper(),
                ))
                created += 1
        except Exception:
            db.rollback()
            errors += 1

    db.commit()
    msg = f"{created}개 법인 생성, {updated}개 수정"
    if skipped:
        msg += f", {skipped}건 건너뜀(코드/법인명 누락)"
    if errors:
        msg += f", {errors}건 오류"
    return RedirectResponse(f"/admin/companies?success={msg}", status_code=302)


@router.post("/companies/{company_id}/toggle")
async def toggle_company(
    company_id: int, db: Session = Depends(get_db), _=Depends(get_admin_user)
):
    company = db.query(Company).get(company_id)
    if not company:
        raise HTTPException(404)
    company.is_active = not company.is_active
    db.commit()
    return RedirectResponse(url="/admin/companies", status_code=302)


# ─── CoA 구조 관리 ──────────────────────────────────────────


@router.get("/coa", response_class=HTMLResponse)
async def coa_manage(
    request: Request,
    sub: str = "fs01",
    db: Session = Depends(get_db),
    admin=Depends(get_admin_user),
):
    """전사 CoA 구조 관리 (관리자 전용)"""
    coa_fs01 = db.query(COAItem).filter_by(sheet="FS01").order_by(COAItem.sort_order).all()
    coa_fs02 = db.query(COAItem).filter_by(sheet="FS02").order_by(COAItem.sort_order).all()
    confirmations = {(c.year, c.quarter): c for c in db.query(COAConfirmation).all()}

    # 확정 가능한 연도-분기 목록 — "기간 관리"에 실제로 등록된 연도-분기 + 이미 확정된 연도-분기.
    # 하드코딩된 연도 범위 대신 등록 현황에서 자동 산출하므로, 새 기간을 만들면
    # 별도 코드 수정 없이 그 연도-분기도 바로 확정 대상에 나타난다.
    period_periods = {(y, q) for y, q in db.query(Period.year, Period.quarter).distinct().all()}
    confirmable_periods = sorted(period_periods | set(confirmations.keys()))

    # 매핑 관리 서브탭용 데이터 — 대사(Compare)에 쓰이는 계정과목만 대상으로 한다(account_type이 있는 코드).
    ic_coa_items = (
        db.query(COAItem)
        .filter(COAItem.account_code.isnot(None), COAItem.account_type.isnot(None))
        .order_by(COAItem.account_code)
        .all()
    )
    coa_name_by_code = {c.account_code: (c.name_ko or c.account_name) for c in ic_coa_items}
    mappings = db.query(IntercompanyMapping).order_by(IntercompanyMapping.coa_type, IntercompanyMapping.reference_code).all()
    updater_ids = {m.updated_by for m in mappings if m.updated_by}
    updaters_by_id = {u.id: u for u in db.query(User).filter(User.id.in_(updater_ids)).all()} if updater_ids else {}
    mapping_rows = [{
        "id": m.id,
        "coa_type": m.coa_type,
        "reference_code": m.reference_code,
        "reference_name": coa_name_by_code.get(m.reference_code, ""),
        "compare_code": m.compare_code,
        "compare_name": coa_name_by_code.get(m.compare_code, ""),
        "updated_by_name": updaters_by_id[m.updated_by].name if m.updated_by in updaters_by_id else "",
        "updated_at": m.updated_at,
    } for m in mappings]

    return _tpl(request, "admin/coa.html", {
        "coa_fs01": coa_fs01,
        "coa_fs02": coa_fs02,
        "confirmations": confirmations,
        "confirmable_periods": confirmable_periods,
        "account_types": ACCOUNT_TYPES,
        "account_type_label_ko": ACCOUNT_TYPE_LABEL_KO,
        "account_type_label_en": ACCOUNT_TYPE_LABEL_EN,
        "ic_coa_items": ic_coa_items,
        "mapping_rows": mapping_rows,
        "sub": sub,
        "current_user": admin,
    })


@router.post("/coa/mapping/save")
async def admin_mapping_save(
    mapping_id: str = Form(""),
    coa_type: str = Form(...),
    reference_code: str = Form(...),
    compare_code: str = Form(...),
    db: Session = Depends(get_db),
    admin=Depends(get_admin_user),
):
    """계정 매핑 저장 — mapping_id가 있으면 수정, 없으면 신규 등록"""
    reference_code = reference_code.strip()
    compare_code = compare_code.strip()
    coa_type = coa_type.strip()
    if not reference_code or not compare_code:
        return RedirectResponse("/admin/coa?sub=mapping&error=계정코드를 선택하세요", status_code=302)

    # 매핑의 coa_type은 표시용이 아니라 reference_code 계정의 실제 CoA TYPE과 반드시 같아야
    # 한다 — 다르면 화면에는 맞는 것처럼 보여도 실제 대사 계산(COAItem.account_type 기준)은
    # 여전히 예전 TYPE으로 돌아가는 혼선이 생긴다.
    ref_item = db.query(COAItem).filter_by(account_code=reference_code).first()
    ref_actual_type = ref_item.account_type if ref_item else None
    if ref_actual_type != coa_type:
        actual_label = ACCOUNT_TYPE_LABEL_KO.get(ref_actual_type, ref_actual_type or "미분류")
        input_label = ACCOUNT_TYPE_LABEL_KO.get(coa_type, coa_type)
        return RedirectResponse(
            f"/admin/coa?sub=mapping&error='{reference_code}' 계정의 실제 CoA TYPE은 "
            f"'{actual_label}'입니다. 매핑을 저장하려면 먼저 CoA 관리에서 계정 TYPE을 "
            f"'{input_label}'로 맞춰주세요.",
            status_code=302,
        )

    # compare_code는 유니크 제약이 없어서, 서로 다른 reference_code 두 개가 같은 compare_code를
    # 가리키도록 등록할 수 있다 — 이러면 역방향 조회(mapping_rev)에서 나중에 저장된 쪽이 먼저
    # 것을 조용히 덮어써서, 기존 매핑의 역방향 연결이 에러 없이 끊어지는 문제가 생긴다.
    compare_conflict_q = db.query(IntercompanyMapping).filter(IntercompanyMapping.compare_code == compare_code)
    if mapping_id:
        compare_conflict_q = compare_conflict_q.filter(IntercompanyMapping.id != int(mapping_id))
    else:
        compare_conflict_q = compare_conflict_q.filter(IntercompanyMapping.reference_code != reference_code)
    compare_conflict = compare_conflict_q.first()
    if compare_conflict:
        return RedirectResponse(
            f"/admin/coa?sub=mapping&error='{compare_code}' 계정은 이미 '{compare_conflict.reference_code}' "
            f"매핑의 상대계정으로 쓰이고 있습니다. 같은 상대계정을 서로 다른 매핑에 중복 등록하면 "
            f"기존 매핑의 역방향 연결이 조용히 덮어써집니다 — 기존 매핑을 먼저 삭제하거나 다른 "
            f"상대계정을 선택하세요.",
            status_code=302,
        )

    if mapping_id:
        row = db.query(IntercompanyMapping).get(int(mapping_id))
        if not row:
            raise HTTPException(404)
    else:
        existing = db.query(IntercompanyMapping).filter_by(reference_code=reference_code).first()
        if existing:
            return RedirectResponse("/admin/coa?sub=mapping&error=이미 매핑된 계정코드입니다", status_code=302)
        row = IntercompanyMapping(reference_code=reference_code)
        db.add(row)

    row.coa_type = coa_type.strip()
    row.compare_code = compare_code
    row.updated_by = admin.id
    db.commit()
    return RedirectResponse("/admin/coa?sub=mapping", status_code=302)


@router.post("/coa/mapping/{mapping_id}/delete")
async def admin_mapping_delete(
    mapping_id: int,
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    """계정 매핑 삭제"""
    row = db.query(IntercompanyMapping).get(mapping_id)
    if row:
        db.delete(row)
        db.commit()
    return RedirectResponse("/admin/coa?sub=mapping", status_code=302)


@router.post("/coa/add")
async def admin_coa_add(
    sheet: str = Form(...),
    account_code: str = Form(""),
    account_name: str = Form(...),
    name_ko: str = Form(""),
    name_en: str = Form(""),
    account_type: str = Form(""),
    level_num: int = Form(5),
    is_total: bool = Form(False),
    after_code: str = Form(""),
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    """CoA 항목 추가"""
    if after_code:
        ref = db.query(COAItem).filter_by(sheet=sheet, account_code=after_code).first()
        insert_after = ref.sort_order if ref else 9999
    else:
        insert_after = db.query(COAItem).filter_by(sheet=sheet).count()

    items_to_shift = db.query(COAItem).filter(
        COAItem.sheet == sheet, COAItem.sort_order > insert_after
    ).all()
    for item in items_to_shift:
        item.sort_order += 1

    levels = [None] * 5
    if 1 <= level_num <= 5:
        levels[level_num - 1] = account_name

    db.add(COAItem(
        account_code=account_code.strip() or None,
        account_name=account_name.strip(),
        name_ko=name_ko.strip() or account_name.strip() or None,
        name_en=name_en.strip() or None,
        sheet=sheet,
        account_type=account_type.strip() or None,
        level1=levels[0], level2=levels[1], level3=levels[2],
        level4=levels[3], level5=levels[4],
        sort_order=insert_after + 1,
        is_total=is_total,
    ))
    db.commit()
    return RedirectResponse(f"/admin/coa?sub={sheet.lower()}", status_code=302)


@router.post("/coa/{item_id}/type")
async def admin_coa_update_type(
    item_id: int,
    account_type: str = Form(""),
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    """CoA 항목의 거래유형(TYPE)만 인라인 수정 — 대사 계산이 실제로 참조하는 값이라
    계정 매핑(coa_type, 표시 전용)과 별개로 여기서 직접 고칠 수 있어야 한다."""
    item = db.query(COAItem).get(item_id)
    if not item:
        raise HTTPException(404)
    item.account_type = account_type.strip() or None
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/coa/delete/{item_id}")
async def admin_coa_delete(
    item_id: int,
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    """CoA 항목 삭제"""
    item = db.query(COAItem).get(item_id)
    if item:
        db.delete(item)
        db.commit()
    return JSONResponse({"ok": True})


@router.post("/coa/confirm")
async def admin_coa_confirm(
    year: int = Form(...),
    quarter: int = Form(...),
    next: str = Form("/admin/coa"),
    db: Session = Depends(get_db),
    admin=Depends(get_admin_user),
):
    """연도·분기별 CoA 확정 — /admin/coa 또는 /admin/periods(기간 관리)에서 호출 가능"""
    if quarter not in (1, 2, 3, 4):
        raise HTTPException(400, "분기는 1~4 중 하나여야 합니다.")
    fs01_count = db.query(COAItem).filter_by(sheet="FS01").count()
    fs02_count = db.query(COAItem).filter_by(sheet="FS02").count()
    existing = db.query(COAConfirmation).filter_by(year=year, quarter=quarter).first()
    if existing:
        existing.fs01_count = fs01_count
        existing.fs02_count = fs02_count
        existing.confirmed_at = datetime.now(timezone.utc)
        existing.confirmed_by = admin.id
    else:
        db.add(COAConfirmation(
            year=year, quarter=quarter, fs01_count=fs01_count, fs02_count=fs02_count,
            confirmed_by=admin.id,
        ))
    db.commit()
    safe_next = next if next in ("/admin/coa", "/admin/periods") else "/admin/coa"
    return RedirectResponse(f"{safe_next}?success={year}-Q{quarter} CoA 확정됨", status_code=302)


@router.post("/coa/confirmations/{confirmation_id}/delete")
async def admin_coa_confirmation_delete(
    confirmation_id: int,
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    """CoA 확정 이력 삭제 (확정 이력이 너무 쌓이지 않도록)"""
    conf = db.query(COAConfirmation).get(confirmation_id)
    if conf:
        db.delete(conf)
        db.commit()
    return JSONResponse({"ok": True})
