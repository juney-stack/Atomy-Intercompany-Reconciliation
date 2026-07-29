"""대시보드 라우터"""
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func
from sqlalchemy.orm import Session

from core.deps import get_current_user, get_db
from models.models import Company, IcEntry, Period, UserCompany
from services.ic_calculator import calculate_compare

router = APIRouter(tags=["dashboard"])
templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))


def _tpl(request, name: str, ctx: dict = None, status_code: int = 200):
    return templates.TemplateResponse(
        request=request,
        name=name,
        context=ctx or {},
        status_code=status_code,
    )


@router.get("/", response_class=HTMLResponse)
async def root(request: Request):
    return RedirectResponse(url="/dashboard")


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard(
    request: Request,
    year: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    all_periods = db.query(Period).order_by(Period.end_date.desc()).all()

    # 담당자는 마감된 기간은 아예 보지 않고 진행 중(open)인 기간에 한해서만 본다.
    # 관리자는 마감 현황까지 전부 본다(대시보드에서 접이식으로 마감분도 열람 가능).
    if user.role != "admin":
        all_periods = [p for p in all_periods if p.status == "open"]

    # 사용 가능한 연도 목록 (최신 순)
    available_years = sorted({p.year for p in all_periods}, reverse=True)

    # 선택 연도 (없으면 가장 최신 연도)
    selected_year = year if year in available_years else (available_years[0] if available_years else None)

    # 선택된 연도의 기간만 필터
    periods = [p for p in all_periods if p.year == selected_year] if selected_year else all_periods
    period_ids = [p.id for p in periods]

    # 비활성 법인도 이력 조회를 위해 목록에 포함한다(활성/비활성 여부는 화면에서만 구분 표시).
    if user.role == "admin":
        companies = db.query(Company).order_by(Company.code).all()
    else:
        assigned_ids = [uc.company_id for uc in db.query(UserCompany).filter_by(user_id=user.id).all()]
        companies = (
            db.query(Company)
            .filter(Company.id.in_(assigned_ids))
            .order_by(Company.code)
            .all()
        )

    # 기간·법인별 내부거래 입력 현황 집계 — 거래건수(IcEntry) + Compare 미매칭 건수
    stats = {
        (period.id, company.id): {
            "entry_count": 0, "unmatched": 0, "mismatch": 0, "not_reported": 0,
            "total_rows": 0, "matched_rows": 0,
        }
        for period in periods
        for company in companies
    }
    if period_ids:
        rows = (
            db.query(IcEntry.period_id, IcEntry.company_id, func.count(IcEntry.id))
            .filter(IcEntry.period_id.in_(period_ids))
            .group_by(IcEntry.period_id, IcEntry.company_id)
            .all()
        )
        for pid, cid, cnt in rows:
            if (pid, cid) in stats:
                stats[(pid, cid)]["entry_count"] = cnt

        for period in periods:
            for company in companies:
                key = (period.id, company.id)
                if stats[key]["entry_count"] == 0:
                    continue
                compare_rows = calculate_compare(period.id, company.id, db)
                mismatch = sum(1 for r in compare_rows if r["status"] == "MISMATCH")
                not_reported = sum(1 for r in compare_rows if r["status"] == "NO_DATA")
                stats[key]["mismatch"] = mismatch
                stats[key]["not_reported"] = not_reported
                # 미매칭 = 불일치(Mismatch) + 상대방 미입력(Not Reported) 건수 합
                stats[key]["unmatched"] = mismatch + not_reported
                # 진행률 표시용 — 완전일치/계정차이/성격군차이/전체총액 매칭 건수 vs 전체 비교 건수
                stats[key]["total_rows"] = len(compare_rows)
                stats[key]["matched_rows"] = len(compare_rows) - mismatch - not_reported

    return _tpl(request, "dashboard.html", {
        "current_user": user,
        "periods": periods,
        "companies": companies,
        "stats": stats,
        "available_years": available_years,
        "selected_year": selected_year,
    })


