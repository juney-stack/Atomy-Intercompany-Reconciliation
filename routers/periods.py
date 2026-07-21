"""기간 관리 라우터"""
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func as sqlfunc
from sqlalchemy.orm import Session

from core.deps import get_admin_user, get_db
from models.models import COAConfirmation, COAItem, Company, HQReported, Period

router = APIRouter(prefix="/admin/periods", tags=["periods"])
templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))


def _tpl(request, name: str, ctx: dict = None, status_code: int = 200):
    return templates.TemplateResponse(
        request=request,
        name=name,
        context=ctx or {},
        status_code=status_code,
    )


@router.get("", response_class=HTMLResponse)
async def period_list(
    request: Request, db: Session = Depends(get_db), admin=Depends(get_admin_user)
):
    periods = db.query(Period).order_by(Period.end_date.desc()).all()
    coa_confirmations = {(c.year, c.quarter): c for c in db.query(COAConfirmation).all()}
    return _tpl(request, "admin/periods.html", {
        "periods": periods,
        "coa_confirmations": coa_confirmations,
        "current_user": admin,
    })


@router.post("/create")
async def create_period(
    year: int = Form(...),
    quarter: int = Form(...),
    label: str = Form(...),
    end_date: str = Form(...),
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    if quarter not in (1, 2, 3, 4):
        raise HTTPException(400, "분기는 1~4 중 하나여야 합니다.")
    if db.query(Period).filter_by(year=year, quarter=quarter).first():
        return RedirectResponse(
            url=f"/admin/periods?error={year}년 {quarter}분기 기간이 이미 존재합니다.",
            status_code=302,
        )
    end = datetime.strptime(end_date, "%Y-%m-%d")
    db.add(Period(year=year, quarter=quarter, label=label.strip(), end_date=end, status="open"))
    db.commit()
    return RedirectResponse(url="/admin/periods", status_code=302)


@router.post("/{period_id}/toggle")
async def toggle_period(
    period_id: int,
    status: str = Form(...),
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    if status not in ("open", "closed"):
        raise HTTPException(400, "잘못된 상태값입니다.")
    period = db.query(Period).get(period_id)
    if not period:
        raise HTTPException(404)
    period.status = status
    db.commit()
    return RedirectResponse(url="/admin/periods", status_code=302)


# ─── 업로드 데이터 조회/편집/삭제 ──────────────────────────────


@router.get("/{period_id}/data", response_class=HTMLResponse)
async def period_data_overview(
    request: Request,
    period_id: int,
    db: Session = Depends(get_db),
    admin=Depends(get_admin_user),
):
    """기간별 업로드 데이터 법인 목록"""
    period = db.query(Period).get(period_id)
    if not period:
        raise HTTPException(404)

    company_stats = (
        db.query(
            HQReported.company_id,
            sqlfunc.count(HQReported.id).label("count"),
        )
        .filter_by(period_id=period_id)
        .group_by(HQReported.company_id)
        .all()
    )
    company_ids = [cs.company_id for cs in company_stats]
    companies = {c.id: c for c in db.query(Company).filter(Company.id.in_(company_ids)).all()}

    data = sorted(
        [
            {"company": companies[cs.company_id], "count": cs.count}
            for cs in company_stats
            if cs.company_id in companies
        ],
        key=lambda x: x["company"].code,
    )
    return _tpl(request, "admin/period_data.html", {
        "period": period, "data": data, "current_user": admin,
    })


def _coa_level(item: COAItem) -> int:
    if item.level1: return 1
    if item.level2: return 2
    if item.level3: return 3
    if item.level4: return 4
    return 5


@router.get("/{period_id}/data/combined", response_class=HTMLResponse)
async def period_data_combined_view(
    request: Request,
    period_id: int,
    db: Session = Depends(get_db),
    admin=Depends(get_admin_user),
):
    """전 법인 통합 HQReported 조회 — 엑셀 wide format 스타일"""
    period = db.query(Period).get(period_id)
    if not period:
        raise HTTPException(404)

    # 해당 기간 모든 HQReported 로드
    all_hq = db.query(HQReported).filter_by(period_id=period_id).all()
    if not all_hq:
        raise HTTPException(404, detail="데이터 없음")

    # 법인 목록 (코드 순)
    company_ids = sorted({r.company_id for r in all_hq})
    companies = sorted(
        db.query(Company).filter(Company.id.in_(company_ids)).all(),
        key=lambda c: c.code,
    )
    co_idx = {c.id: i for i, c in enumerate(companies)}

    # account_code → amount 매핑: company_index 별 리스트
    n_co = len(companies)
    code_amounts: dict[str, list] = {}  # code → [amt0, amt1, ...]
    for r in all_hq:
        if r.account_code not in code_amounts:
            code_amounts[r.account_code] = [None] * n_co
        idx = co_idx.get(r.company_id)
        if idx is not None:
            code_amounts[r.account_code][idx] = r.amount

    # COA 메타: sort_order + 이름 + 레벨
    all_codes = set(code_amounts.keys())
    coa_items = db.query(COAItem).filter(COAItem.account_code.in_(all_codes)).all()
    coa_map = {item.account_code: item for item in coa_items}

    def _fmt(v):
        if v is None:
            return None
        return f"{v:,.2f}"

    # 최종 행 리스트 — COA sort_order → account_code 순
    sorted_codes = sorted(all_codes, key=lambda c: (
        coa_map[c].sort_order if c in coa_map else 99999, c
    ))
    rows = []
    for code in sorted_codes:
        coa = coa_map.get(code)
        level = _coa_level(coa) if coa else 5
        name_ko = (coa.name_ko or coa.account_name) if coa else code
        is_total = coa.is_total if coa else False
        rows.append({
            "code": code,
            "name_ko": name_ko or "",
            "level": level,
            "is_total": is_total,
            "amounts": [_fmt(v) for v in code_amounts[code]],
        })

    return _tpl(request, "admin/period_data_combined.html", {
        "period": period,
        "companies": companies,
        "rows": rows,
        "current_user": admin,
    })


@router.get("/{period_id}/data/{company_id}", response_class=HTMLResponse)
async def period_company_data_view(
    request: Request,
    period_id: int,
    company_id: int,
    db: Session = Depends(get_db),
    admin=Depends(get_admin_user),
):
    """법인별 HQReported 편집 화면"""
    period = db.query(Period).get(period_id)
    company = db.query(Company).get(company_id)
    if not period or not company:
        raise HTTPException(404)

    rows = (
        db.query(HQReported)
        .filter_by(period_id=period_id, company_id=company_id)
        .all()
    )
    # COA sort_order 기준 정렬
    coa_order = {
        item.account_code: item.sort_order
        for item in db.query(COAItem).all()
        if item.account_code
    }
    rows_sorted = sorted(rows, key=lambda r: (coa_order.get(r.account_code, 9999), r.account_code))

    return _tpl(request, "admin/period_company_data.html", {
        "period": period, "company": company,
        "rows": rows_sorted, "current_user": admin,
    })


@router.post("/{period_id}/data/{company_id}/save")
async def period_company_data_save(
    request: Request,
    period_id: int,
    company_id: int,
    db: Session = Depends(get_db),
    admin=Depends(get_admin_user),
):
    """법인별 HQReported 일괄 저장"""
    period = db.query(Period).get(period_id)
    company = db.query(Company).get(company_id)
    if not period or not company:
        raise HTTPException(404)

    form = await request.form()
    updated = 0
    for key, value in form.items():
        if not key.startswith("amount_"):
            continue
        account_code = key[len("amount_"):]
        try:
            amount = float(str(value).replace(",", "").strip()) if str(value).strip() else 0.0
        except ValueError:
            continue
        record = db.query(HQReported).filter_by(
            period_id=period_id, company_id=company_id, account_code=account_code
        ).first()
        if record:
            record.amount = amount
            updated += 1

    db.commit()
    return RedirectResponse(
        url=f"/admin/periods/{period_id}/data/{company_id}?success={updated}건+저장됨",
        status_code=302,
    )


@router.post("/{period_id}/data/{company_id}/cell")
async def period_company_data_cell(
    period_id: int,
    company_id: int,
    account_code: str = Form(...),
    amount: str = Form(...),
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    """단일 셀 AJAX 저장"""
    try:
        amt = float(amount.replace(",", "").strip()) if amount.strip() else 0.0
    except ValueError:
        return JSONResponse({"ok": False, "error": "invalid number"}, status_code=400)

    record = db.query(HQReported).filter_by(
        period_id=period_id, company_id=company_id, account_code=account_code
    ).first()
    if record:
        record.amount = amt
        db.commit()
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": False, "error": "not found"}, status_code=404)


@router.post("/{period_id}/data/{company_id}/delete")
async def period_company_data_delete(
    period_id: int,
    company_id: int,
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    """법인 데이터 전체 삭제"""
    db.query(HQReported).filter_by(period_id=period_id, company_id=company_id).delete()
    db.commit()
    return RedirectResponse(url=f"/admin/periods/{period_id}/data", status_code=302)


@router.post("/{period_id}/data/delete-all")
async def period_data_delete_all(
    period_id: int,
    db: Session = Depends(get_db),
    _=Depends(get_admin_user),
):
    """기간 전체 HQReported 삭제"""
    db.query(HQReported).filter_by(period_id=period_id).delete()
    db.commit()
    return RedirectResponse(url=f"/admin/periods/{period_id}/data", status_code=302)
