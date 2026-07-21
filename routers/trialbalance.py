"""Trial Balance 입력 라우터 (자회사 담당자용)"""
from pathlib import Path
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from core.deps import get_current_user, get_db
from models.models import Company, Period, TBEntry, UserCompany

router = APIRouter(prefix="/tb", tags=["trialbalance"])
templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))


def _tpl(request, name: str, ctx: dict = None, status_code: int = 200):
    return templates.TemplateResponse(
        request=request,
        name=name,
        context=ctx or {},
        status_code=status_code,
    )


def _check_access(user, company_id: int, db: Session):
    """담당자가 해당 법인에 접근 권한이 있는지 확인"""
    if user.role == "admin":
        return
    allowed = db.query(UserCompany).filter_by(user_id=user.id, company_id=company_id).first()
    if not allowed:
        raise HTTPException(403, "해당 법인에 대한 접근 권한이 없습니다.")


@router.get("/{period_id}/{company_id}", response_class=HTMLResponse)
async def tb_page(
    request: Request,
    period_id: int,
    company_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _check_access(user, company_id, db)
    period = db.query(Period).get(period_id)
    company = db.query(Company).get(company_id)
    if not period or not company:
        raise HTTPException(404)

    entries = (
        db.query(TBEntry)
        .filter_by(period_id=period_id, company_id=company_id)
        .order_by(TBEntry.account_code)
        .all()
    )
    return _tpl(request, "trial_balance.html", {
        "period": period,
        "company": company,
        "entries": entries,
        "current_user": user,
        "readonly": period.status == "closed" and user.role != "admin",
    })


@router.post("/{period_id}/{company_id}/add")
async def add_entry(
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
    _check_period_open(period_id, db, user)

    entry = TBEntry(
        period_id=period_id,
        company_id=company_id,
        account_code=account_code.strip(),
        debit=debit,
        credit=credit,
        comment=comment.strip() or None,
        created_by=user.id,
        updated_at=datetime.now(timezone.utc),
    )
    db.add(entry)
    db.commit()
    return RedirectResponse(url=f"/tb/{period_id}/{company_id}", status_code=302)


@router.post("/{period_id}/{company_id}/update/{entry_id}")
async def update_entry(
    period_id: int,
    company_id: int,
    entry_id: int,
    debit: float = Form(0.0),
    credit: float = Form(0.0),
    comment: str = Form(""),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _check_access(user, company_id, db)
    _check_period_open(period_id, db, user)

    entry = db.query(TBEntry).filter_by(id=entry_id, period_id=period_id, company_id=company_id).first()
    if not entry:
        raise HTTPException(404)
    entry.debit = debit
    entry.credit = credit
    entry.comment = comment.strip() or None
    entry.updated_at = datetime.now(timezone.utc)
    db.commit()
    return RedirectResponse(url=f"/tb/{period_id}/{company_id}", status_code=302)


@router.post("/{period_id}/{company_id}/delete/{entry_id}")
async def delete_entry(
    period_id: int,
    company_id: int,
    entry_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _check_access(user, company_id, db)
    _check_period_open(period_id, db, user)

    entry = db.query(TBEntry).filter_by(id=entry_id, period_id=period_id, company_id=company_id).first()
    if not entry:
        raise HTTPException(404)
    db.delete(entry)
    db.commit()
    return RedirectResponse(url=f"/tb/{period_id}/{company_id}", status_code=302)


def _check_period_open(period_id: int, db: Session, user=None):
    # 관리자는 마감된 기간도 수정 가능 (work.py와 동일 정책)
    if user is not None and user.role == "admin":
        return
    period = db.query(Period).get(period_id)
    if period and period.status == "closed":
        raise HTTPException(403, "마감된 기간은 수정할 수 없습니다.")
