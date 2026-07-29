"""내부거래 대사 (Intercompany Reconciliation) — Upload(Goods) / Upload(Others) / Compare"""
from pathlib import Path
from typing import List

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from core.constants import (
    ACCOUNT_TYPE_LABEL_EN, ACCOUNT_TYPE_LABEL_KO, ACCOUNT_TYPES,
    CURRENCIES, GOODS_TYPES, OTHERS_TYPES,
)
from core.deps import get_current_user, get_db
from core.timeutil import to_kst
from models.models import COAItem, Company, IcEntry, Period, User, UserCompany
from services.ic_calculator import calculate_compare
from services.ic_excel import export_compare, export_entries, parse_upload_workbook

router = APIRouter(prefix="/intercompany", tags=["intercompany"])
templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))


def _fmt_num(value) -> str:
    """1,000단위 콤마 적용. 소숫점은 기본 2자리까지 표시하되, 실제 값의 소숫점 자릿수가
    2자리를 초과하면 그만큼 전부 보여준다(반올림/절삭 없음)."""
    if value is None:
        return ""
    s = f"{value:,.6f}".rstrip("0")
    if s.endswith("."):
        s += "00"
    else:
        int_part, _, dec_part = s.partition(".")
        if len(dec_part) < 2:
            s = f"{int_part}.{dec_part.ljust(2, '0')}"
    return s


templates.env.filters["fmtnum"] = _fmt_num

_SCOPES = {
    "upload_goods": GOODS_TYPES,
    "upload_others": OTHERS_TYPES,
}
_TEMPLATE_PATH = Path(__file__).parent.parent / "static" / "templates" / "intercompany_upload_template.xlsx"


def _tpl(request, name: str, ctx: dict = None, status_code: int = 200):
    return templates.TemplateResponse(request=request, name=name, context=ctx or {}, status_code=status_code)


def _check_access(user, company_id: int, db: Session):
    if user.role == "admin":
        return
    if not db.query(UserCompany).filter_by(user_id=user.id, company_id=company_id).first():
        raise HTTPException(403, "접근 권한 없음")


def _check_writable(period: Period, user):
    if period.status == "closed" and user.role != "admin":
        raise HTTPException(403, "마감된 기간은 수정할 수 없습니다.")


@router.get("/resolve")
async def resolve_period(
    year: int, quarter: int, company_id: int, tab: str = "upload_goods",
    user=Depends(get_current_user), db: Session = Depends(get_db),
):
    """연도-분기 드롭다운 변경 시 해당 기간(Period)을 찾아 이동"""
    _check_access(user, company_id, db)
    period = db.query(Period).filter_by(year=year, quarter=quarter).first()
    if not period:
        return RedirectResponse(f"/dashboard?year={year}&error={year}년 {quarter}분기 기간이 없습니다.", status_code=302)
    return RedirectResponse(f"/intercompany/{period.id}/{company_id}?tab={tab}", status_code=302)


@router.get("/{period_id}/{company_id}", response_class=HTMLResponse)
async def intercompany_page(
    request: Request,
    period_id: int,
    company_id: int,
    tab: str = "upload_goods",
    counterparty_id: List[str] = Query(default=[]),
    account_type: List[str] = Query(default=[]),
    entity_id: List[str] = Query(default=[]),
    run: str = Query(""),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _check_access(user, company_id, db)
    period = db.get(Period, period_id)
    company = db.get(Company, company_id)
    if not period or not company:
        raise HTTPException(404)
    if tab not in ("upload_goods", "upload_others", "compare"):
        tab = "upload_goods"

    # 관리자만 타입/법인/거래상대방을 체크박스로 복수 선택할 수 있다.
    # 빈 값·"ALL"은 필터 없음(전체 조회)으로 취급 — 담당자용 단일 select("전체"/"ALL" 옵션)와도 호환.
    counterparty_ids = [int(v) for v in counterparty_id if v.strip().isdigit()]
    account_types = [v for v in account_type if v and v != "ALL"]

    # 법인(Entity) 다중 선택으로 여러 법인 데이터를 한 화면에 합쳐 보는 기능은 본사(코드 1000)
    # 화면에서만 허용한다 — 그 외 법인은 관리자가 보더라도 항상 자기 자신이 업로드한
    # 데이터만 보여야 하므로(타 법인 데이터 유출 방지) entity_id 파라미터를 무시하고 본인 고정.
    if user.role == "admin" and company.code == "1000":
        entity_ids = [int(v) for v in entity_id if v.strip().isdigit()]
        if not entity_ids:
            entity_ids = [company_id]
    else:
        entity_ids = [company_id]

    lang = request.cookies.get("lang", "ko")
    label_map = ACCOUNT_TYPE_LABEL_EN if lang == "en" else ACCOUNT_TYPE_LABEL_KO

    # 조회/필터/이력표시용 — 비활성 법인도 포함해야 과거에 그 법인과 거래한 데이터를 계속 볼 수 있다.
    counterparties = (
        db.query(Company).filter(Company.id != company_id).order_by(Company.code).all()
    )
    # 신규 거래 입력 시 상대법인 선택지는 활성 법인으로만 제한한다.
    active_counterparties = [c for c in counterparties if c.is_active]

    if user.role == "admin":
        my_companies = db.query(Company).order_by(Company.code).all()
    else:
        assigned_ids = [uc.company_id for uc in db.query(UserCompany).filter_by(user_id=user.id).all()]
        my_companies = db.query(Company).filter(Company.id.in_(assigned_ids)).order_by(Company.code).all()
    available_years = sorted({p.year for p in db.query(Period).all()}, reverse=True)
    # 법인 코드/이름 표시용 — 여러 법인을 합쳐 보는 화면이라 상대법인이 다른 법인의 자기 자신일 수도 있어
    # (예: KZ00 화면에 TW00의 거래가 섞여 나올 때 TW00이 상대법인으로 등장) 전체 법인을 대상으로 조회한다.
    all_companies_by_id = {c.id: c for c in db.query(Company).all()}

    entries = []
    coa_choices = []
    type_options = []
    if tab in _SCOPES:
        scope = _SCOPES[tab]
        scope_key = "goods" if tab == "upload_goods" else "others"
        type_options = [(code, label_map.get(code, code)) for code in scope]
        coa_items = (
            db.query(COAItem)
            .filter(COAItem.account_type.in_(scope), COAItem.account_code.isnot(None))
            .order_by(COAItem.account_code)
            .all()
        )
        coa_name_map = {c.account_code: (c.name_en if lang == "en" and c.name_en else (c.name_ko or c.account_name)) for c in coa_items}
        coa_choices = [{"code": c.account_code, "name": coa_name_map.get(c.account_code, c.account_code)} for c in coa_items]

        q = db.query(IcEntry).filter(IcEntry.period_id == period_id, IcEntry.company_id.in_(entity_ids))
        if counterparty_ids:
            q = q.filter(IcEntry.counterparty_id.in_(counterparty_ids))
        rows = q.order_by(IcEntry.id).all()

        # 표시 대상 판정은 실제 업로드된 시트(upload_scope) 기준 — 계정과목의 account_type과는
        # 무관하다(Upload(Others)/IT02는 어떤 계정이든 허용하므로, 우연히 GOODS 계열 계정이
        # IT02로 들어와도 Upload(Others)에만 보여야 한다). upload_scope가 없는 과거 데이터만
        # account_type으로 추정해서 하위호환을 유지한다. 이름/유형 조회도 scope 제한 없이 전체
        # COAItem 기준으로 해야 IT02에 들어온 비(非)OTHERS_TYPES 계정도 정상 표시된다.
        all_coa_items = db.query(COAItem).all()
        all_coa_type_map = {c.account_code: c.account_type for c in all_coa_items if c.account_type}
        all_coa_name_map = {c.account_code: (c.name_en if lang == "en" and c.name_en else (c.name_ko or c.account_name)) for c in all_coa_items}
        user_ids = {r.created_by for r in rows if r.created_by}
        users_by_id = {u.id: u for u in db.query(User).filter(User.id.in_(user_ids)).all()} if user_ids else {}

        for r in rows:
            atype = all_coa_type_map.get(r.account_code)
            row_scope = r.upload_scope or ("goods" if atype in GOODS_TYPES else ("others" if atype in OTHERS_TYPES else None))
            if row_scope != scope_key:
                continue
            if account_types and atype not in account_types:
                continue
            if not atype:
                continue
            cp = all_companies_by_id.get(r.counterparty_id)
            ent = all_companies_by_id.get(r.company_id)
            operator = users_by_id.get(r.created_by)
            entries.append({
                "id": r.id,
                "account_code": r.account_code,
                "account_name": all_coa_name_map.get(r.account_code, r.account_code),
                "account_type": atype,
                "account_type_label": label_map.get(atype, atype),
                "company_id": r.company_id,
                "company_code": ent.code if ent else "",
                "counterparty_id": r.counterparty_id,
                "counterparty_code": cp.code if cp else "",
                "counterparty_active": cp.is_active if cp else True,
                "txn_date": r.txn_date,
                "currency": r.currency,
                "amount": r.amount,
                "description": r.description or "",
                "operator": operator.name if operator else "",
                "operated": to_kst(r.updated_at or r.created_at),
            })

    compare_results = []
    compare_detail_mine = []
    compare_detail_theirs = []
    # "Compare Start"를 눌러야만(run=1) 실제로 대사를 계산한다 — 탭에 들어오자마자
    # 자동으로 조회되지 않고, 누르기 전까지는 화면이 공란이어야 하기 때문.
    compare_started = run == "1"
    if tab == "compare" and compare_started:
        for cid in entity_ids:
            ent = all_companies_by_id.get(cid)
            for r in calculate_compare(period_id, cid, db, lang):
                r["my_company_id"] = cid
                r["my_company_code"] = ent.code if ent else ""
                compare_results.append(r)
        if counterparty_ids:
            compare_results = [r for r in compare_results if r["counterparty_id"] in counterparty_ids]
        if account_types:
            compare_results = [r for r in compare_results if r["account_type"] in account_types]

        # 하단 세부항목 — 위 합계 화면의 원천이 되는 개별 거래 라인. 좌(내 데이터)/우(상대 데이터)를
        # 같은 (상대법인, 통화) 범위로 각각 독립적으로 나열한다(줄 단위 1:1 페어링은 하지 않음).
        all_coa_items = db.query(COAItem).all()
        coa_name_map = {
            c.account_code: (c.name_en if lang == "en" and c.name_en else (c.name_ko or c.account_name))
            for c in all_coa_items
        }
        coa_type_map_detail = {c.account_code: c.account_type for c in all_coa_items if c.account_type}
        label_map_detail = ACCOUNT_TYPE_LABEL_EN if lang == "en" else ACCOUNT_TYPE_LABEL_KO

        mine_q = db.query(IcEntry).filter(IcEntry.period_id == period_id, IcEntry.company_id.in_(entity_ids))
        if counterparty_ids:
            mine_q = mine_q.filter(IcEntry.counterparty_id.in_(counterparty_ids))
        for r in mine_q.order_by(IcEntry.id).all():
            atype = coa_type_map_detail.get(r.account_code)
            if account_types and atype not in account_types:
                continue
            ent = all_companies_by_id.get(r.company_id)
            cp = all_companies_by_id.get(r.counterparty_id)
            compare_detail_mine.append({
                "account_type_label": label_map_detail.get(atype, atype),
                "company_code": ent.code if ent else "",
                "counterparty_code": cp.code if cp else "",
                "txn_date": r.txn_date,
                "account_code": r.account_code,
                "account_name": coa_name_map.get(r.account_code, r.account_code),
                "currency": r.currency,
                "amount": r.amount,
                "description": r.description or "",
            })

        theirs_q = db.query(IcEntry).filter(IcEntry.period_id == period_id, IcEntry.counterparty_id.in_(entity_ids))
        if counterparty_ids:
            theirs_q = theirs_q.filter(IcEntry.company_id.in_(counterparty_ids))
        for r in theirs_q.order_by(IcEntry.id).all():
            atype = coa_type_map_detail.get(r.account_code)
            ent = all_companies_by_id.get(r.company_id)
            cp = all_companies_by_id.get(r.counterparty_id)
            compare_detail_theirs.append({
                "account_type_label": label_map_detail.get(atype, atype),
                "company_code": ent.code if ent else "",
                "counterparty_code": cp.code if cp else "",
                "txn_date": r.txn_date,
                "account_code": r.account_code,
                "account_name": coa_name_map.get(r.account_code, r.account_code),
                "currency": r.currency,
                "amount": r.amount,
                "description": r.description or "",
            })

    return _tpl(request, "intercompany.html", {
        "period": period,
        "company": company,
        "my_companies": my_companies,
        "available_years": available_years,
        "counterparties": counterparties,
        "active_counterparties": active_counterparties,
        "type_options": type_options,
        "all_account_types": [(c, (en if lang == "en" else ko)) for c, ko, en in ACCOUNT_TYPES],
        "currencies": CURRENCIES,
        "coa_choices": coa_choices,
        "entries": entries,
        "compare_results": compare_results,
        "compare_detail_mine": compare_detail_mine,
        "compare_detail_theirs": compare_detail_theirs,
        "compare_started": compare_started,
        "selected_counterparty_ids": counterparty_ids,
        "selected_account_types": account_types,
        "selected_entity_ids": entity_ids,
        "tab": tab,
        "current_user": user,
        "readonly": period.status == "closed" and user.role != "admin",
    })


@router.get("/{period_id}/{company_id}/template")
async def download_template(
    period_id: int, company_id: int,
    user=Depends(get_current_user), db: Session = Depends(get_db),
):
    """실제 업로드 양식 파일(IT01/IT02 시트) 그대로 다운로드"""
    _check_access(user, company_id, db)
    if not _TEMPLATE_PATH.exists():
        raise HTTPException(404, "업로드 양식 파일을 찾을 수 없습니다.")
    return FileResponse(
        str(_TEMPLATE_PATH),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="intercompany_upload_template.xlsx",
    )


@router.post("/{period_id}/{company_id}/upload")
async def upload_workbook(
    request: Request,
    period_id: int, company_id: int,
    file: UploadFile = File(...),
    dry_run: bool = Form(False),
    user=Depends(get_current_user), db: Session = Depends(get_db),
):
    """IT01/IT02 두 시트를 한 번에 업로드 — IT01→Upload(Goods), IT02→Upload(Others)로 자동 분류.

    한 시트라도 오류가 있으면 아무것도 저장하지 않고 오류 목록을 반환한다(업로드 전 검증).
    dry_run=true면 검증만 하고 저장하지 않는다 — 프론트에서 "오류 없음 → 업로드하시겠습니까?"
    확인 팝업을 띄우기 전에 먼저 호출해서 건수를 안내하는 용도.
    """
    lang = request.cookies.get("lang", "ko")
    en = lang == "en"
    _check_access(user, company_id, db)
    period = db.get(Period, period_id)
    if not period:
        raise HTTPException(404)
    _check_writable(period, user)
    company = db.get(Company, company_id)
    if not company:
        raise HTTPException(404)

    if not file.filename.endswith((".xlsx", ".xlsm")):
        msg = "Only .xlsx or .xlsm files can be uploaded." if en else ".xlsx 또는 .xlsm 파일만 업로드 가능합니다."
        return JSONResponse({"ok": False, "errors": [msg]}, status_code=400)

    content = await file.read()
    coa_items_all = db.query(COAItem).filter(COAItem.account_code.isnot(None), COAItem.account_type.isnot(None)).all()
    coa_type_by_code = {c.account_code: c.account_type for c in coa_items_all}
    coa_name_by_code = {c.account_code: (c.name_ko or c.account_name) for c in coa_items_all}
    valid_entities = {c.code for c in db.query(Company).filter_by(is_active=True).all()}
    entities_by_code = {c.code: c for c in db.query(Company).filter_by(is_active=True).all()}
    # Upload(Goods)/IT01은 매출/매입/매출채권/매입채무 계정만 업로드 가능(엄격 검증).
    # Upload(Others)/IT02는 검증 제한 없이 등록된 모든 계정을 업로드 가능하게 한다.
    type_scope_map = {"goods": GOODS_TYPES, "others": []}

    try:
        parsed, errors = parse_upload_workbook(
            content, coa_type_by_code, type_scope_map, valid_entities, set(CURRENCIES), period.year,
            coa_name_by_code, company.code, lang,
        )
    except Exception as e:
        msg = f"Could not read the file: {e}" if en else f"파일을 읽을 수 없습니다: {e}"
        return JSONResponse({"ok": False, "errors": [msg]}, status_code=400)

    if errors:
        return JSONResponse({"ok": False, "errors": errors}, status_code=400)
    if not parsed["goods"] and not parsed["others"]:
        msg = "No data to upload (enter data starting from row 2)." if en else "업로드할 데이터가 없습니다 (2행부터 입력하세요)."
        return JSONResponse({"ok": False, "errors": [msg]}, status_code=400)

    if dry_run:
        return JSONResponse({"ok": True, "counts": {k: len(v) for k, v in parsed.items() if v}})

    counts = {}
    for scope, types in (("goods", GOODS_TYPES), ("others", OTHERS_TYPES)):
        rows_in = parsed[scope]
        if not rows_in:
            continue
        # 재업로드 시 지울 기존 행은 실제 업로드 시트(upload_scope) 기준으로 골라야 한다 —
        # account_type 기준으로 고르면 Upload(Others)/IT02에 들어온 GOODS 계열 계정이
        # Upload(Goods) 재업로드 때 함께 삭제되는 등 서로 다른 탭끼리 간섭이 생긴다.
        # upload_scope가 없는 과거 데이터만 예전처럼 account_type으로 추정해서 정리한다.
        existing = (
            db.query(IcEntry)
            .filter_by(period_id=period_id, company_id=company_id)
            .filter(or_(
                IcEntry.upload_scope == scope,
                and_(
                    IcEntry.upload_scope.is_(None),
                    IcEntry.account_code.in_([code for code, t in coa_type_by_code.items() if t in types]),
                ),
            ))
            .all()
        )
        for row in existing:
            db.delete(row)
        db.flush()

        for e in rows_in:
            cp = entities_by_code[e["counterparty_code"]]
            db.add(IcEntry(
                period_id=period_id, company_id=company_id, counterparty_id=cp.id,
                txn_date=e["txn_date"], account_code=e["account_code"], gl_name=e["gl_name"],
                currency=e["currency"], amount=e["amount"],
                local_currency=e["local_currency"], local_amount=e["local_amount"],
                upload_scope=scope,
                description=e["description"], created_by=user.id,
            ))
        counts[scope] = len(rows_in)

    db.commit()
    return JSONResponse({"ok": True, "counts": counts})


@router.post("/{period_id}/{company_id}/entries")
async def add_entry(
    period_id: int, company_id: int,
    account_code: str = Form(...),
    counterparty_id: int = Form(...),
    currency: str = Form(...),
    amount: float = Form(...),
    txn_date: str = Form(""),
    description: str = Form(""),
    scope: str = Form(""),
    user=Depends(get_current_user), db: Session = Depends(get_db),
):
    _check_access(user, company_id, db)
    period = db.get(Period, period_id)
    if not period:
        raise HTTPException(404)
    _check_writable(period, user)

    coa = db.query(COAItem).filter_by(account_code=account_code).first()
    if not coa or not coa.account_type:
        return JSONResponse({"ok": False, "error": "유효하지 않은 계정코드입니다."}, status_code=400)
    # scope는 어느 탭(Upload Goods/Others)에서 추가했는지를 나타낸다 — 못 받으면(구버전 클라이언트 등)
    # 계정유형으로 추정한다.
    upload_scope = scope if scope in ("goods", "others") else (
        "goods" if coa.account_type in GOODS_TYPES else "others"
    )
    if currency.upper() not in CURRENCIES:
        return JSONResponse({"ok": False, "error": "유효하지 않은 통화입니다."}, status_code=400)
    if not db.get(Company, counterparty_id):
        return JSONResponse({"ok": False, "error": "유효하지 않은 상대법인입니다."}, status_code=400)

    from datetime import datetime as _dt
    parsed_date = None
    if txn_date:
        try:
            parsed_date = _dt.strptime(txn_date, "%Y-%m-%d").date()
        except ValueError:
            parsed_date = None

    if parsed_date and parsed_date.year > period.year:
        return JSONResponse(
            {"ok": False, "error": f"거래일자({parsed_date.isoformat()})가 결산연도({period.year})를 초과할 수 없습니다."},
            status_code=400,
        )

    entry = IcEntry(
        period_id=period_id, company_id=company_id, counterparty_id=counterparty_id,
        txn_date=parsed_date, account_code=account_code, currency=currency.upper(), amount=amount,
        description=description or None, created_by=user.id, upload_scope=upload_scope,
    )
    db.add(entry)
    db.commit()
    return JSONResponse({"ok": True, "id": entry.id})


@router.post("/{period_id}/{company_id}/entries/{entry_id}/delete")
async def delete_entry(
    period_id: int, company_id: int, entry_id: int,
    user=Depends(get_current_user), db: Session = Depends(get_db),
):
    _check_access(user, company_id, db)
    period = db.get(Period, period_id)
    if not period:
        raise HTTPException(404)
    _check_writable(period, user)

    entry = db.get(IcEntry, entry_id)
    if entry and entry.period_id == period_id and entry.company_id == company_id:
        db.delete(entry)
        db.commit()
    return JSONResponse({"ok": True})


@router.get("/{period_id}/{company_id}/export")
async def export_current(
    period_id: int, company_id: int,
    scope: str = "goods",
    counterparty_id: List[str] = Query(default=[]),
    entity_id: List[str] = Query(default=[]),
    user=Depends(get_current_user), db: Session = Depends(get_db),
):
    _check_access(user, company_id, db)
    period = db.get(Period, period_id)
    company = db.get(Company, company_id)
    if not period or not company:
        raise HTTPException(404)

    counterparty_ids = [int(v) for v in counterparty_id if v.strip().isdigit()]
    # 본사(코드 1000) 화면에서만 여러 법인 데이터를 합쳐 내보낼 수 있다 — 그 외 법인은
    # 관리자라도 항상 본인 데이터만 내보내도록 고정(타 법인 데이터 유출 방지).
    if user.role == "admin" and company.code == "1000":
        entity_ids = [int(v) for v in entity_id if v.strip().isdigit()]
        if not entity_ids:
            entity_ids = [company_id]
    else:
        entity_ids = [company_id]

    all_coa_items = db.query(COAItem).all()
    coa_type_map = {c.account_code: c.account_type for c in all_coa_items if c.account_type}

    q = db.query(IcEntry).filter(IcEntry.period_id == period_id, IcEntry.company_id.in_(entity_ids))
    if counterparty_ids:
        q = q.filter(IcEntry.counterparty_id.in_(counterparty_ids))
    rows = q.order_by(IcEntry.id).all()
    related_ids = {r.counterparty_id for r in rows} | set(entity_ids)
    companies = {c.id: c for c in db.query(Company).filter(Company.id.in_(related_ids)).all()}
    user_ids = {r.created_by for r in rows if r.created_by}
    users_by_id = {u.id: u for u in db.query(User).filter(User.id.in_(user_ids)).all()} if user_ids else {}

    entries = []
    for r in rows:
        atype = coa_type_map.get(r.account_code)
        # 실제 업로드 시트(upload_scope) 기준 — account_type 추정은 과거(NULL) 데이터에만 적용.
        row_scope = r.upload_scope or ("goods" if atype in GOODS_TYPES else ("others" if atype in OTHERS_TYPES else None))
        if row_scope != scope:
            continue
        cp = companies.get(r.counterparty_id)
        ent = companies.get(r.company_id)
        operator = users_by_id.get(r.created_by)
        entries.append({
            "year": period.year,
            "quarter": period.quarter,
            "account_type_label": ACCOUNT_TYPE_LABEL_KO.get(atype, atype),
            "company_code": ent.code if ent else company.code,
            "counterparty_code": cp.code if cp else "",
            "txn_date": r.txn_date,
            "account_code": r.account_code,
            "currency": r.currency,
            "amount": r.amount,
            "description": r.description,
            "operator": operator.name if operator else "",
            "operated": to_kst(r.updated_at or r.created_at),
        })

    sheet_name = "IT01" if scope == "goods" else "IT02"
    buf = export_entries(entries, sheet_name)
    filename = f"{company.code}_IC_{scope}_{period.label.replace(' ', '_')}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/{period_id}/{company_id}/compare/export")
async def export_compare_current(
    period_id: int, company_id: int,
    counterparty_id: List[str] = Query(default=[]),
    account_type: List[str] = Query(default=[]),
    entity_id: List[str] = Query(default=[]),
    lang: str = "ko",
    user=Depends(get_current_user), db: Session = Depends(get_db),
):
    """Compare 탭 요약 결과를 현재 조회조건 그대로 엑셀로 내보낸다."""
    _check_access(user, company_id, db)
    period = db.get(Period, period_id)
    company = db.get(Company, company_id)
    if not period or not company:
        raise HTTPException(404)

    counterparty_ids = [int(v) for v in counterparty_id if v.strip().isdigit()]
    account_types = [v for v in account_type if v and v != "ALL"]
    if user.role == "admin" and company.code == "1000":
        entity_ids = [int(v) for v in entity_id if v.strip().isdigit()]
        if not entity_ids:
            entity_ids = [company_id]
    else:
        entity_ids = [company_id]

    all_companies_by_id = {c.id: c for c in db.query(Company).all()}
    compare_results = []
    for cid in entity_ids:
        ent = all_companies_by_id.get(cid)
        for r in calculate_compare(period_id, cid, db, lang):
            r["my_company_code"] = ent.code if ent else ""
            compare_results.append(r)
    if counterparty_ids:
        compare_results = [r for r in compare_results if r["counterparty_id"] in counterparty_ids]
    if account_types:
        compare_results = [r for r in compare_results if r["account_type"] in account_types]

    buf = export_compare(compare_results, lang)
    filename = f"{company.code}_Compare_{period.label.replace(' ', '_')}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
