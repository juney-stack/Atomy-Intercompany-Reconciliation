"""FS01 / FS02 조회·소명 입력 라우터"""
from pathlib import Path
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from core.deps import get_current_user, get_db
from models.models import Company, Period, Remark, UserCompany
from services.diff_classifier import classify_from_text
from services.fs_calculator import calculate_fs

router = APIRouter(prefix="/fs", tags=["fs"])
templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))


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
        raise HTTPException(403, "접근 권한 없음")


@router.get("/{sheet}/{period_id}/{company_id}", response_class=HTMLResponse)
async def fs_page(
    request: Request,
    sheet: str,
    period_id: int,
    company_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    if sheet not in ("FS01", "FS02"):
        raise HTTPException(400, "sheet는 FS01 또는 FS02")
    _check_access(user, company_id, db)

    period = db.query(Period).get(period_id)
    company = db.query(Company).get(company_id)
    if not period or not company:
        raise HTTPException(404)

    rows = calculate_fs(sheet, period_id, company_id, db)
    return _tpl(request, "fs.html", {
        "sheet": sheet,
        "period": period,
        "company": company,
        "rows": rows,
        "current_user": user,
        "readonly": period.status == "closed" and user.role != "admin",
    })


@router.post("/{sheet}/{period_id}/{company_id}/remark")
async def save_remark(
    sheet: str,
    period_id: int,
    company_id: int,
    account_code: str = Form(...),
    text: str = Form(""),
    diff_code: str = Form(""),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    _check_access(user, company_id, db)
    period = db.query(Period).get(period_id)
    # 관리자는 마감된 기간도 수정 가능 (work.py와 동일 정책)
    if period and period.status == "closed" and user.role != "admin":
        raise HTTPException(403, "마감된 기간은 수정 불가")

    # 소명 텍스트로 분류코드 자동추론 (수동 선택 우선)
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
    return RedirectResponse(url=f"/fs/{sheet}/{period_id}/{company_id}", status_code=302)
