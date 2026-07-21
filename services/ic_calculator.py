"""내부거래 대사 Compare 탭 집계 로직

내 회사가 상대법인에 대해 입력한 거래(IcEntry)를, (상대법인, 계정과목(COA코드), 통화) 단위로
합산하고, 상대법인이 나를 상대(counterparty)로 입력한 반대편 계정의 합계와 비교해 차이를 계산한다.
통화가 다르면 애초에 별개 행으로 취급하고 환산은 하지 않는다 — 정상적인 내부거래는 양사가 같은
거래통화로 기표하므로, 통화 자체가 다르면 그건 대사 대상이 아니라 별도 확인이 필요한 항목이다.

3단계 대사:
  1차 — `IntercompanyMapping`(관리자가 등록한 계정 짝, 예: 41101020↔51101010)으로 정밀 비교.
  2차 — 1차가 불일치(또는 매핑 자체가 없음)할 때만, 계정을 성격군(coa_type, 예: 채권성=AR)으로
        묶어 총액을 비교. 같은 거래를 양사가 다른 계정과목으로 인식한 분류 차이를 잡아낸다.
  3차 — 2차도 불일치할 때만, coa_type을 다시 더 큰 성격군(GROUP_OF_TYPE, 예: 채권=AR+기타채권,
        채무=AP+기타채무, 수익=매출+수익, 비용=매입+비용)으로 묶어 총액을 비교한다. 한쪽은
        AR로, 상대는 기타채무로 잡는 등 계정과목 자체가 다르게 분류된 경우까지 분류 차이로 인정.

결과 상태(뭉뚱그리지 않고 원인별로 구분):
  - EXACT_MATCH   : 1차 계정 매핑 단계에서 이미 일치
  - BUCKET_MATCH  : 성격군(coa_type) 총액은 일치하나 개별 계정 분류가 다름 (정보성 — 조치 불필요)
  - GROUP_MATCH   : coa_type은 다르지만 더 큰 성격군(채권/채무/수익/비용) 총액은 일치 (정보성 — 조치 불필요)
  - MISMATCH      : 성격군 총액 단계에서도 안 맞는 실제 차이 — 조사 필요
  - NO_DATA       : 상대법인이 이 기간에 나를 상대로 아무것도 입력하지 않음 —
                    내 쪽 합계가 우연히 0이어도 "일치"로 오판하지 않도록 별도 상태로 분리

성격군 총액이 일치해도 행 자체는 계정과목(COA코드) 단위로 그대로 유지한다 — 넷팅(상쇄) 오류를
놓치지 않도록 법인쌍-계정별 detail을 항상 drill-down으로 볼 수 있어야 하기 때문.
"""
from sqlalchemy.orm import Session

from core.constants import (
    ACCOUNT_TYPE_LABEL_EN, ACCOUNT_TYPE_LABEL_KO, GROUP_LABEL_EN, GROUP_LABEL_KO,
    GROUP_OF_TYPE, GROUP_RECIPROCAL, RECIPROCAL,
)
from models.models import COAItem, Company, IcEntry, IntercompanyMapping

_EPS = 1e-6
_UNMAPPED_PREFIX = "__UNMAPPED__:"


def _coa_maps(db: Session, lang: str = "ko") -> tuple[dict, dict]:
    items = db.query(COAItem).filter(COAItem.account_code.isnot(None)).all()
    type_map = {c.account_code: c.account_type for c in items if c.account_type}
    # 계정 매핑 자체는 코드로만 저장되므로, 등록 시 어떤 언어로 골랐든 표시 시점의 언어 설정을
    # 그대로 따라간다 — Upload 탭(coa_name_map)과 동일한 규칙.
    name_map = {
        c.account_code: (c.name_en if lang == "en" and c.name_en else (c.name_ko or c.account_name))
        for c in items
    }
    return type_map, name_map


def _mapping_dicts(db: Session) -> tuple[dict, dict]:
    rows = db.query(IntercompanyMapping).all()
    forward = {m.reference_code: m.compare_code for m in rows}
    # 역방향은 관리자가 반대쪽 행도 등록해두는 게 원칙이라 정방향에서 그대로 뒤집어도 되지만,
    # 혹시 한쪽만 등록된 경우를 대비해 명시적으로 별도 dict를 만든다(뒤에 등록된 게 우선).
    reverse = {m.compare_code: m.reference_code for m in rows}
    return forward, reverse


def _aggregate(entries, key_fn) -> dict:
    """key_fn(entry) -> 상대축 id. 반환값: {(id, account_code, currency): amount}"""
    agg: dict = {}
    for e in entries:
        key = (key_fn(e), e.account_code, e.currency)
        agg[key] = agg.get(key, 0.0) + (e.amount or 0.0)
    return agg


def _bucket_total(agg: dict, cp_id: int, coa_type: str, currency: str, type_map: dict) -> float:
    if not coa_type:
        return 0.0
    total = 0.0
    for (aid, code, cur), amt in agg.items():
        if aid == cp_id and cur == currency and type_map.get(code) == coa_type:
            total += amt
    return total


def _group_total(agg: dict, cp_id: int, group: str, currency: str, type_map: dict) -> float:
    """coa_type이 달라도 같은 성격군(채권/채무/수익/비용)에 속하는 계정을 전부 합산."""
    if not group:
        return 0.0
    total = 0.0
    for (aid, code, cur), amt in agg.items():
        if aid == cp_id and cur == currency and GROUP_OF_TYPE.get(type_map.get(code)) == group:
            total += amt
    return total


def calculate_compare(period_id: int, company_id: int, db: Session, lang: str = "ko") -> list[dict]:
    type_map, name_map = _coa_maps(db, lang)
    account_type_label = ACCOUNT_TYPE_LABEL_EN if lang == "en" else ACCOUNT_TYPE_LABEL_KO
    mapping_fwd, mapping_rev = _mapping_dicts(db)

    my_entries = db.query(IcEntry).filter_by(period_id=period_id, company_id=company_id).all()
    my_agg = _aggregate(my_entries, lambda e: e.counterparty_id)

    their_entries = (
        db.query(IcEntry)
        .filter(IcEntry.period_id == period_id, IcEntry.counterparty_id == company_id)
        .all()
    )
    their_agg = _aggregate(their_entries, lambda e: e.company_id)
    # 상대법인이 이 기간에 나를 상대로 "무엇이든" 입력했는지 여부(계정 무관) — NO_DATA 판정용
    reported_by = {e.company_id for e in their_entries}

    counterparty_ids = {aid for aid, _, _ in my_agg} | {aid for aid, _, _ in their_agg}

    # 내 쪽 키 그대로 + 상대만 입력한 항목도 "내가 써야 할 코드" 기준으로 끌어온다.
    all_keys = set(my_agg.keys())
    for (cp_id, their_code, currency) in their_agg:
        my_code = mapping_rev.get(their_code)
        if my_code:
            all_keys.add((cp_id, my_code, currency))
        else:
            # 상대가 쓴 코드에 대해 등록된 역매핑이 없음 — 특정 내 계정으로 귀속시킬 수 없으므로
            # "매핑 미정의" 항목으로 별도 표시(코드 자체를 숨기지 않고 그대로 노출).
            all_keys.add((cp_id, _UNMAPPED_PREFIX + their_code, currency))

    if not all_keys:
        return []

    companies = {c.id: c for c in db.query(Company).filter(Company.id.in_(counterparty_ids)).all()}

    results = []
    for cp_id, code, currency in all_keys:
        cp = companies.get(cp_id)
        if not cp:
            continue

        mapping_missing = code.startswith(_UNMAPPED_PREFIX)
        real_code = code[len(_UNMAPPED_PREFIX):] if mapping_missing else code

        if mapping_missing:
            # 상대가 쓴 코드만 존재 — 내 쪽엔 이 코드로 잡힌 게 없다.
            my_amt = 0.0
            their_amt = their_agg.get((cp_id, real_code, currency), 0.0)
            my_type = None
            compare_code = None
        else:
            compare_code = mapping_fwd.get(real_code)
            my_amt = my_agg.get((cp_id, real_code, currency), 0.0)
            their_amt = their_agg.get((cp_id, compare_code, currency), 0.0) if compare_code else 0.0
            my_type = type_map.get(real_code)

        variance = my_amt - their_amt
        exact_match = (compare_code is not None) and abs(variance) < _EPS

        their_type = type_map.get(real_code) if mapping_missing else RECIPROCAL.get(my_type)
        bucket = (type_map.get(real_code) if mapping_missing else my_type)
        my_bucket_total = _bucket_total(my_agg, cp_id, bucket, currency, type_map)
        their_bucket_total = _bucket_total(their_agg, cp_id, their_type, currency, type_map)
        bucket_variance = my_bucket_total - their_bucket_total
        bucket_match = abs(bucket_variance) < _EPS

        # 3차 — coa_type 자체가 다르게 분류돼도(예: AR vs 기타채무) 더 큰 성격군(채권/채무,
        # 수익/비용) 총액만 맞으면 실제 차이가 아니라 분류 차이로 인정한다.
        my_group = GROUP_OF_TYPE.get(bucket)
        their_group = GROUP_RECIPROCAL.get(my_group) if my_group else None
        my_group_total = _group_total(my_agg, cp_id, my_group, currency, type_map)
        their_group_total = _group_total(their_agg, cp_id, their_group, currency, type_map)
        group_variance = my_group_total - their_group_total
        group_match = abs(group_variance) < _EPS

        if cp_id not in reported_by:
            status = "NO_DATA"
        elif exact_match:
            status = "EXACT_MATCH"
        elif bucket_match:
            status = "BUCKET_MATCH"
        elif group_match:
            status = "GROUP_MATCH"
        else:
            status = "MISMATCH"

        results.append({
            "counterparty_id": cp_id,
            "counterparty_code": cp.code,
            "counterparty_name": cp.name,
            "counterparty_active": cp.is_active,
            "currency": currency,
            "account_code": None if mapping_missing else real_code,
            "account_name": "" if mapping_missing else name_map.get(real_code, real_code),
            "account_type": my_type,
            "account_type_label": account_type_label.get(my_type, my_type) if my_type else "",
            "compare_code": compare_code,
            "compare_account_name": name_map.get(compare_code, compare_code) if compare_code else "",
            "their_account_code": real_code if mapping_missing else compare_code,
            "their_account_name": name_map.get(real_code, real_code) if mapping_missing else (name_map.get(compare_code, compare_code) if compare_code else ""),
            "mapping_missing": mapping_missing,
            "my_amount": my_amt,
            "their_amount": their_amt,
            "variance": variance,
            "bucket": bucket,
            "bucket_label": account_type_label.get(bucket, bucket) if bucket else "",
            "bucket_my_total": my_bucket_total,
            "bucket_their_total": their_bucket_total,
            "group": my_group,
            "group_label": (GROUP_LABEL_EN if account_type_label is ACCOUNT_TYPE_LABEL_EN else GROUP_LABEL_KO).get(my_group, my_group) if my_group else "",
            "group_my_total": my_group_total,
            "group_their_total": their_group_total,
            "status": status,
            # 하위 호환 — 대시보드 등 기존 이진 판정 사용처를 위해 유지 (완전일치·분류차이만 '일치'로 간주)
            "matched": status in ("EXACT_MATCH", "BUCKET_MATCH", "GROUP_MATCH"),
            # 실제 조사가 필요한 행(대시보드 미매칭 카운트 기준) — 데이터 미입력은 제외
            "needs_review": status == "MISMATCH",
        })

    results.sort(key=lambda r: (r["counterparty_code"], r["account_code"] or r["their_account_code"] or ""))
    return results
