"""탭 기반 작업 화면 라우터 (Main / TB / FS01 / FS02)"""
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from core.deps import get_current_user, get_db
from models.models import (
    COAItem, Company, EquityKrwOverride, ExchangeRate, HQReported, Period, Remark, TBEntry, UserCompany,
)
from services.diff_classifier import classify_from_text
from services.fs_calculator import FS01_AUDITED_FROM_FS02, attach_krw, calculate_fs, requires_explanation


class _TBEntryIn(BaseModel):
    account_code: str
    account_name: Optional[str] = ""
    debit: float = 0.0
    credit: float = 0.0
    comment: Optional[str] = ""


class _TBBulkIn(BaseModel):
    entries: List[_TBEntryIn]


class _HqReviewEntryIn(BaseModel):
    account_code: str
    reviewed: bool


class _HqReviewBulkIn(BaseModel):
    sheet: str
    entries: List[_HqReviewEntryIn]

router = APIRouter(prefix="/work", tags=["work"])
templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))

VALID_TABS = ("main", "tb", "fs01", "fs02")


def _tpl(request, name: str, ctx: dict = None, status_code: int = 200):
    return templates.TemplateResponse(
        request=request,
        name=name,
        context=ctx or {},
        status_code=status_code,
    )


def _check_access(user, company_id: int, db: Session):
    if user.role == "admin":
        return
    if not db.query(UserCompany).filter_by(user_id=user.id, company_id=company_id).first():
        raise HTTPException(403, "접근 권한 없습니다.")


def _get_period_company(period_id: int, company_id: int, db: Session):
    period = db.query(Period).get(period_id)
    company = db.query(Company).get(company_id)
    if not period or not company:
        raise HTTPException(404)
    return period, company


# ─── 메인 탭 화면 ─────────────────────────────────────────────


@router.get("/{period_id}/{company_id}", response_class=HTMLResponse)
async def work_page(
    request: Request,
    period_id: int,
    company_id: int,
    tab: str = Query("main"),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    if tab not in VALID_TABS:
        tab = "main"

    _check_access(user, company_id, db)
    period, company = _get_period_company(period_id, company_id, db)
    readonly = period.status == "closed" and user.role != "admin"

    ctx = {
        "period": period,
        "company": company,
        "tab": tab,
        "current_user": user,
        "readonly": readonly,
    }

    if tab == "main":
        rate = db.query(ExchangeRate).filter_by(period_id=period_id, company_id=company_id).first()
        tb_count = db.query(TBEntry).filter_by(period_id=period_id, company_id=company_id).count()
        # FS01 + FS02 Type 기준 카운트: Confirmed=소명, Open=미소명
        # requires_explanation()으로 화면에 소명란 자체가 없는 계정(변동 미미·FS02 연동
        # 계정)은 미소명/소명완료 어느 쪽으로도 세지 않는다 — 실제로 입력할 방법이 없는데
        # 통계에는 잡혀서 Dashboard·Main탭 숫자가 서로 안 맞던 문제의 원인이었다.
        linked_codes = set(FS01_AUDITED_FROM_FS02.keys())
        fs_rows = calculate_fs("FS01", period_id, company_id, db) + calculate_fs("FS02", period_id, company_id, db)
        leaf_rows = [r for r in fs_rows if requires_explanation(r, linked_codes)]
        explained = sum(1 for r in leaf_rows if r.hq_reviewed)
        unexplained = sum(1 for r in leaf_rows if not r.hq_reviewed and r.diff_code == "UNEXPLAINED")
        ctx.update({
            "rate": rate,
            "tb_count": tb_count,
            "unexplained": unexplained,
            "explained": explained,
        })

    elif tab == "tb":
        entries = (
            db.query(TBEntry)
            .filter_by(period_id=period_id, company_id=company_id)
            .order_by(TBEntry.account_code)
            .all()
        )
        # COA 코드→이름 맵 (JS 자동완성용)
        coa_items = db.query(COAItem.account_code, COAItem.account_name).all()
        coa_map = {c: n for c, n in coa_items if c}
        ctx["entries"] = entries
        ctx["coa_map"] = coa_map

    elif tab in ("fs01", "fs02"):
        sheet = tab.upper()
        rows = calculate_fs(sheet, period_id, company_id, db)
        show_krw = user.role == "admin"
        if show_krw:
            rows = attach_krw(rows, sheet, company, period, db)
        ctx["show_krw"] = show_krw
        tb_count = db.query(TBEntry).filter_by(period_id=period_id, company_id=company_id).count()
        hq_count = db.query(HQReported).filter_by(period_id=period_id, company_id=company_id).count()
        # TB 차대변 합계 — FS01 헤더에 일치 여부 표시용
        tb_sums = (
            db.query(func.sum(TBEntry.debit), func.sum(TBEntry.credit))
            .filter_by(period_id=period_id, company_id=company_id)
            .first()
        )
        tb_debit_sum = tb_sums[0] or 0.0
        tb_credit_sum = tb_sums[1] or 0.0
        ctx["rows"] = rows
        ctx["sheet"] = sheet
        ctx["has_tb"] = tb_count > 0
        ctx["has_hq"] = hq_count > 0
        # FS02에서 값을 끌어오는 FS01 연동 계정(예: 33101025 ← A99)은 이미 FS02에서
        # 소명하므로 FS01 쪽 소명란은 표시하지 않는다.
        ctx["linked_from_fs02"] = set(FS01_AUDITED_FROM_FS02.keys()) if sheet == "FS01" else set()
        ctx["tb_diff"] = tb_debit_sum - tb_credit_sum
        ctx["tb_balanced"] = abs(tb_debit_sum - tb_credit_sum) < 0.005

        # Reported Figures 열 상단 배지: TB(감사) 기준이 아니라 HQ가 보고한 값 자체가
        # 회계등식(총자산 = 총부채 + 총자본)을 만족하는지로 판단한다.
        if sheet == "FS01":
            by_code = {r.account_code: r for r in rows}
            a1, a2, a3 = by_code.get("A1"), by_code.get("A2"), by_code.get("A3")
            if a1 and a2 and a3:
                reported_diff = a1.reported - (a2.reported + a3.reported)
            else:
                reported_diff = 0.0
            ctx["reported_diff"] = reported_diff
            ctx["reported_balanced"] = abs(reported_diff) < 1

    return _tpl(request, "work.html", ctx)


# ─── TB 추가/삭제 ─────────────────────────────────────────────


@router.post("/{period_id}/{company_id}/tb/add")
async def work_tb_add(
    period_id: int,
    company_id: int,
    account_code: str = Form(...),
    debit: float = Form(0.0),
    credit: float = Form(0.0),
    comment: str = Form(""),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _check_access(user, company_id, db)
    period = db.query(Period).get(period_id)
    if period and period.status == "closed" and user.role != "admin":
        raise HTTPException(403, "마감된 기간은 수정할 수 없습니다.")

    db.add(TBEntry(
        period_id=period_id,
        company_id=company_id,
        account_code=account_code.strip(),
        debit=debit,
        credit=credit,
        comment=comment.strip() or None,
        created_by=user.id,
        updated_at=datetime.now(timezone.utc),
    ))
    db.commit()
    return RedirectResponse(url=f"/work/{period_id}/{company_id}?tab=tb", status_code=302)


@router.post("/{period_id}/{company_id}/tb/delete/{entry_id}")
async def work_tb_delete(
    period_id: int,
    company_id: int,
    entry_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _check_access(user, company_id, db)
    period = db.query(Period).get(period_id)
    if period and period.status == "closed" and user.role != "admin":
        raise HTTPException(403, "마감된 기간은 수정할 수 없습니다.")

    entry = db.query(TBEntry).filter_by(id=entry_id, period_id=period_id, company_id=company_id).first()
    if not entry:
        raise HTTPException(404)
    db.delete(entry)
    db.commit()
    return RedirectResponse(url=f"/work/{period_id}/{company_id}?tab=tb", status_code=302)


# ─── 소명 저장 ────────────────────────────────────────────────


@router.post("/{period_id}/{company_id}/remark")
async def work_remark_save(
    period_id: int,
    company_id: int,
    sheet: str = Form(...),
    account_code: str = Form(...),
    text: str = Form(""),
    diff_code: str = Form(""),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _check_access(user, company_id, db)
    period = db.query(Period).get(period_id)
    if period and period.status == "closed" and user.role != "admin":
        raise HTTPException(403, "마감된 기간은 수정할 수 없습니다.")

    auto_code = diff_code if diff_code else classify_from_text(text)

    remark = (
        db.query(Remark)
        .filter_by(period_id=period_id, company_id=company_id, account_code=account_code, sheet=sheet)
        .first()
    )
    if remark:
        remark.text = text.strip() or None
        remark.diff_code = auto_code
        remark.updated_by = user.id
        remark.updated_at = datetime.now(timezone.utc)
    else:
        db.add(Remark(
            period_id=period_id,
            company_id=company_id,
            account_code=account_code,
            sheet=sheet,
            text=text.strip() or None,
            diff_code=auto_code,
            updated_by=user.id,
        ))
    db.commit()

    tab = "fs01" if sheet == "FS01" else "fs02"
    return RedirectResponse(url=f"/work/{period_id}/{company_id}?tab={tab}", status_code=302)


@router.post("/{period_id}/{company_id}/remark/ajax")
async def work_remark_ajax(
    period_id: int,
    company_id: int,
    sheet: str = Form(...),
    account_code: str = Form(...),
    text: str = Form(""),
    diff_code: str = Form(""),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """소명 AJAX 저장 (리디렉션 없이 JSON 반환)"""
    _check_access(user, company_id, db)
    period = db.query(Period).get(period_id)
    if period and period.status == "closed" and user.role != "admin":
        raise HTTPException(403)

    auto_code = diff_code if diff_code else classify_from_text(text)

    remark = (
        db.query(Remark)
        .filter_by(period_id=period_id, company_id=company_id, account_code=account_code, sheet=sheet)
        .first()
    )
    if remark:
        remark.text = text.strip() or None
        remark.diff_code = auto_code
        remark.updated_by = user.id
        remark.updated_at = datetime.now(timezone.utc)
    else:
        db.add(Remark(
            period_id=period_id,
            company_id=company_id,
            account_code=account_code,
            sheet=sheet,
            text=text.strip() or None,
            diff_code=auto_code,
            updated_by=user.id,
        ))
    db.commit()
    return JSONResponse({"ok": True})


# ─── TB 일괄 저장 (스프레드시트 그리드용) ─────────────────────────


@router.post("/{period_id}/{company_id}/tb/bulk")
async def work_tb_bulk(
    period_id: int,
    company_id: int,
    payload: _TBBulkIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _check_access(user, company_id, db)
    period = db.query(Period).get(period_id)
    if period and period.status == "closed" and user.role != "admin":
        raise HTTPException(403, "마감된 기간은 수정할 수 없습니다.")

    db.query(TBEntry).filter_by(period_id=period_id, company_id=company_id).delete()

    now = datetime.now(timezone.utc)
    for e in payload.entries:
        code = e.account_code.strip()
        if not code:
            continue
        db.add(TBEntry(
            period_id=period_id,
            company_id=company_id,
            account_code=code,
            account_name=e.account_name.strip() if e.account_name else None,
            debit=e.debit or 0.0,
            credit=e.credit or 0.0,
            comment=e.comment.strip() if e.comment else None,
            created_by=user.id,
            updated_at=now,
        ))
    db.commit()
    return JSONResponse({"saved": len(payload.entries)})


# ─── HQ Review 토글 ──────────────────────────────────────────


@router.post("/{period_id}/{company_id}/hq-review")
async def hq_review_single(
    period_id: int,
    company_id: int,
    account_code: str = Form(...),
    sheet: str = Form(...),
    reviewed: str = Form("true"),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """단일 계정 HQ Reviewed 토글 (관리자 전용)"""
    if user.role != "admin":
        raise HTTPException(403)
    is_reviewed = reviewed.lower() in ("true", "1", "on", "yes")
    remark = (
        db.query(Remark)
        .filter_by(period_id=period_id, company_id=company_id, account_code=account_code, sheet=sheet)
        .first()
    )
    if not remark:
        remark = Remark(
            period_id=period_id, company_id=company_id,
            account_code=account_code, sheet=sheet,
            diff_code="UNEXPLAINED",
        )
        db.add(remark)
    remark.hq_reviewed = is_reviewed
    remark.hq_reviewed_by = user.id if is_reviewed else None
    remark.hq_reviewed_at = datetime.now(timezone.utc) if is_reviewed else None
    db.commit()
    return JSONResponse({"ok": True, "reviewed": is_reviewed})


@router.post("/{period_id}/{company_id}/hq-review-all")
async def hq_review_all(
    period_id: int,
    company_id: int,
    sheet: str = Form(...),
    reviewed: str = Form("true"),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """시트 전체 HQ Reviewed 일괄 처리 (관리자 전용)"""
    if user.role != "admin":
        raise HTTPException(403)
    is_reviewed = reviewed.lower() in ("true", "1", "on", "yes")
    now = datetime.now(timezone.utc)
    # 해당 시트의 모든 기존 remark 업데이트
    remarks = db.query(Remark).filter_by(period_id=period_id, company_id=company_id, sheet=sheet).all()
    for r in remarks:
        r.hq_reviewed = is_reviewed
        r.hq_reviewed_by = user.id if is_reviewed else None
        r.hq_reviewed_at = now if is_reviewed else None
    db.commit()
    return JSONResponse({"ok": True, "count": len(remarks)})


@router.post("/{period_id}/{company_id}/hq-review-bulk")
async def hq_review_bulk(
    period_id: int,
    company_id: int,
    payload: _HqReviewBulkIn,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """관리자가 여러 계정의 HQ Reviewed 체크박스를 클릭해 모아두었다가 한 번에 저장.

    체크박스마다 즉시 저장 + 새로고침하던 방식은 여러 건을 승인할 때마다 화면이
    끊겨서, 클릭은 화면에서만 누적하고 이 엔드포인트로 최종 저장한다.
    """
    if user.role != "admin":
        raise HTTPException(403)
    now = datetime.now(timezone.utc)
    for entry in payload.entries:
        remark = (
            db.query(Remark)
            .filter_by(
                period_id=period_id, company_id=company_id,
                account_code=entry.account_code, sheet=payload.sheet,
            )
            .first()
        )
        if not remark:
            remark = Remark(
                period_id=period_id, company_id=company_id,
                account_code=entry.account_code, sheet=payload.sheet,
                diff_code="UNEXPLAINED",
            )
            db.add(remark)
        remark.hq_reviewed = entry.reviewed
        remark.hq_reviewed_by = user.id if entry.reviewed else None
        remark.hq_reviewed_at = now if entry.reviewed else None
    db.commit()
    return JSONResponse({"ok": True, "count": len(payload.entries)})


# ─── FS01 자본(Equity) KRW 수기 입력 ─────────────────────────────


@router.post("/{period_id}/{company_id}/equity-krw/save")
async def work_equity_krw_save(
    request: Request,
    period_id: int,
    company_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """FS01 자본 리프의 KRW 환산 수기 입력값 일괄 저장 (관리자 전용, 엑셀 붙여넣기 대응)"""
    if user.role != "admin":
        raise HTTPException(403)

    form = await request.form()
    codes: set[str] = set()
    for key in form.keys():
        if key.startswith("eqkrw_reported_"):
            codes.add(key[len("eqkrw_reported_"):])
        elif key.startswith("eqkrw_audited_"):
            codes.add(key[len("eqkrw_audited_"):])

    for code in codes:
        reported_raw = str(form.get(f"eqkrw_reported_{code}", "")).strip().replace(",", "")
        audited_raw = str(form.get(f"eqkrw_audited_{code}", "")).strip().replace(",", "")
        try:
            reported_krw = float(reported_raw) if reported_raw else None
            audited_krw = float(audited_raw) if audited_raw else None
        except ValueError:
            continue

        existing = db.query(EquityKrwOverride).filter_by(
            period_id=period_id, company_id=company_id, account_code=code
        ).first()
        if existing:
            existing.reported_krw = reported_krw
            existing.audited_krw = audited_krw
        else:
            db.add(EquityKrwOverride(
                period_id=period_id, company_id=company_id, account_code=code,
                reported_krw=reported_krw, audited_krw=audited_krw,
            ))
    db.commit()
    return RedirectResponse(url=f"/work/{period_id}/{company_id}?tab=fs01", status_code=302)


# CoA 관리 CRUD는 /admin/coa (routers/admin.py)로 일원화되어 여기서 제거됨
