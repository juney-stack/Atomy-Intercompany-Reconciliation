"""Excel 내보내기 라우터"""
import os
import tempfile

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from core.deps import get_current_user, get_db
from models.models import Company, Period, UserCompany
from services.excel_exporter import export_to_excel

router = APIRouter(prefix="/export", tags=["export"])


def _check_access(user, company_id: int, db: Session):
    if user.role == "admin":
        return
    if not db.query(UserCompany).filter_by(user_id=user.id, company_id=company_id).first():
        raise HTTPException(403, "접근 권한 없음")


@router.get("/{period_id}/{company_id}")
async def download_excel(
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

    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp_path = tmp.name

    export_to_excel(period_id, company_id, db, tmp_path)

    filename = f"{company.code}_Audited_figures_{period.label.replace(' ', '_')}.xlsx"
    # 응답 전송 완료 후 임시파일 삭제 (누수 방지)
    return FileResponse(
        tmp_path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=filename,
        background=BackgroundTask(os.unlink, tmp_path),
    )
