"""FS01 / FS02 차이 계산 서비스

실제 파일 계층 구조:
  Level 1 (5열에 이름): A1=총자산, A2=총부채, A3=총자본 ...
  Level 2 (6열에 이름): B11=유동자산, B12=비유동자산 ...
  Level 3 (7열에 이름): C1110=당좌자산 ...
  Level 4 (8열에 이름): D111010=현금 소계 ...
  Level 5 (9열에 이름): 11101010=현금(상세 계정) ← 리프(leaf)

Reported (K열) = HQReported 에서 직접 조회 (DATA 시트에 소계도 포함)
Audited  (L열) = TB 상세 계정 합산 → 소계 행은 자식 합산
Variance (N열) = Audited - Reported
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from models.models import COAItem, HQReported, Remark, TBEntry

# FS01 리프 계정의 Audited 값을 FS02 계산 결과에서 끌어오는 연결 매핑
# 33101025(이익잉여금-당기순이익) ← FS02 A99(당기순이익 합계)
# : B/S의 당기순이익은 TB에 별도 계정이 없고 P/L 전체 집계 결과이므로 FS02 값과 연동
FS01_AUDITED_FROM_FS02 = {"33101025": "A99"}


@dataclass
class FSRow:
    account_code: Optional[str]
    account_name: str
    name_ko: Optional[str]
    name_en: Optional[str]
    sort_order: int
    is_total: bool
    level: int             # 1=최상위(Assets/Liabilities/Equity), 5=리프
    reported: float
    audited: float
    variance: float
    remark_text: Optional[str]
    diff_code: str
    is_material: bool
    hq_reviewed: bool = False
    # Lv1·Lv2 소계 행 전용 검산: 이 행의 Reported 값 - 그 자식들의 Reported 합계.
    # 자식 리프가 없는 계산행이거나 차이가 중요하지 않으면(<1) None.
    reported_check_diff: Optional[float] = None
    # Excel 내보내기 전용: 이 소계 행의 Audited 값을 "=SUM(...)" 수식으로 표현할 때
    # 합산해야 할 자식 리프들의 위치(반환되는 rows 리스트 기준 0-index). 단순 합산으로
    # 표현 불가능한 행(부호가 섞인 FS02 소계, 자식 리프가 없는 계산행 등)은 None.
    formula_positions: Optional[list[int]] = None
    # KRW 환산 (attach_krw() 호출 후에만 채워짐) — 관리자 화면 전용
    reported_krw: Optional[float] = None
    audited_krw: Optional[float] = None
    variance_krw: Optional[float] = None
    # FS01 자본(Equity) 리프·소계 여부 — True면 환율 자동환산 대신 수기 입력값을 사용
    is_equity: bool = False


def requires_explanation(row: "FSRow", linked_codes: Optional[set] = None) -> bool:
    """이 리프가 "소명이 필요한" 대상인지 판정 — FS01/FS02 화면에서 Category·Remarks·
    Type·HQ Reviewed 입력란이 뜨는 것과 완전히 같은 기준이어야 한다(work.html의
    show_remark_input과 동일 조건). Dashboard·Main탭 통계가 이 기준을 안 쓰면
    화면엔 소명란이 아예 없는 계정(변동 미미·FS02 연동 계정)까지 미소명으로 잘못 세게 된다.
    """
    if row.level != 5 or row.variance == 0:
        return False
    if abs(row.variance) < 1:
        return False
    if linked_codes and row.account_code in linked_codes:
        return False
    return True


def calculate_fs(
    sheet: str,
    period_id: int,
    company_id: int,
    db: Session,
    materiality: float = 0.0,
) -> list[FSRow]:
    coa_items = (
        db.query(COAItem)
        .filter_by(sheet=sheet)
        .order_by(COAItem.sort_order)
        .all()
    )

    reported_map = _build_reported_map(period_id, company_id, db)
    audited_map = _build_audited_map(period_id, company_id, db)
    remarks_map = _build_remarks_map(sheet, period_id, company_id, db)

    # 각 COAItem의 계층 레벨 계산
    levels = [_get_item_level(item) for item in coa_items]

    # coa_items 인덱스 → 반환되는 rows 리스트 상의 위치(0-index) 매핑.
    # level==0 항목은 rows에 추가되지 않으므로 건너뛴 만큼 순번이 밀린다.
    # (Excel 내보내기에서 소계 행의 "=SUM(...)" 수식에 들어갈 실제 행 번호를 구하는 데 사용)
    coa_idx_to_pos: dict[int, int] = {}
    _pos = 0
    for _i, _lvl in enumerate(levels):
        if _lvl == 0:
            continue
        coa_idx_to_pos[_i] = _pos
        _pos += 1

    # FS01 연결 계정: FS02 계산값을 미리 산출 (예: 33101025 ← A99 당기순이익)
    # - linked_audited: 리프 행 표시용 (FS02 화면과 동일한 양수 값 → Reported와 직접 비교 가능)
    # - linked_net:     소계 합산용. 소계 합산은 TB 순액(대변=음수) 관례로 모은 뒤 _bs_sign으로
    #                   양수 반전하므로, 당기순이익도 대변 잔액(-값)으로 넣어야 이중 반전 없이 맞음
    linked_audited: dict[str, float] = {}
    linked_net: dict[str, float] = {}
    if sheet == "FS01":
        for fs01_code, fs02_code in FS01_AUDITED_FROM_FS02.items():
            value = _calc_fs02_code_audited(fs02_code, db, audited_map)
            if value is not None:
                linked_audited[fs01_code] = value
                linked_net[fs01_code] = -value

    rows: list[FSRow] = []
    for idx, item in enumerate(coa_items):
        level = levels[idx]
        if level == 0:
            continue  # level1-only 항목(Financial Position 등) 표시 제외

        # Reported: DATA 시트에 소계 포함 → 직접 조회
        reported = reported_map.get(item.account_code or "", 0.0)

        # Audited: 리프는 TB 직접 조회 (FS02는 부호 보정), 소계는 자식 합산
        if item.is_total:
            audited = _sum_children_audited(
                idx, coa_items, levels, audited_map, sheet, linked=linked_net
            )
        elif (item.account_code or "") in linked_audited:
            # FS02 연동 계정 (당기순이익 등)
            audited = linked_audited[item.account_code]
        else:
            raw = audited_map.get(item.account_code or "", 0.0)
            sign = _pl_sign if sheet == 'FS02' else _bs_sign
            audited = raw * sign(item.account_code or "")

        variance = audited - reported
        remark = remarks_map.get(item.account_code or "")
        diff_code = _classify(variance, remark)

        # Lv1·Lv2 소계 행 검산: 이 행의 Reported 값이 자기 자식들의 Reported 합계와 맞는지.
        # HQ가 업로드한 연결패키지 원본에 소계 줄이 직접 입력돼 있어, 상위-하위가 서로
        # 안 맞을 수 있음(엑셀 오기입 등) — Audited는 항상 자식 합산으로 계산되므로 이 문제가
        # 있을 수 없어 Reported에만 적용한다.
        # A99(당기순이익)는 제외: 찾아지는 "자식"이 비지배주주지분 리프 하나뿐이라(지배주주지분은
        # 별도 계정이 없음) 그 값만으로 전체 당기순이익과 비교하면 항상 큰 가짜 차이가 나옴.
        reported_check_diff = None
        if item.is_total and level in (1, 2) and (item.account_code or "") != "A99":
            children_sum = _sum_children_reported(idx, coa_items, levels, reported_map, sheet)
            if children_sum is not None and abs(reported - children_sum) >= 1:
                reported_check_diff = reported - children_sum

        # Excel 내보내기용 수식 자식 위치 — 단순 합산으로 정확히 재현 가능한 소계만 채운다
        formula_positions = None
        if item.is_total:
            leaf_coa_indices = _find_formula_leaves(idx, coa_items, levels, sheet)
            if leaf_coa_indices is not None:
                formula_positions = [coa_idx_to_pos[i] for i in leaf_coa_indices]

        rows.append(FSRow(
            account_code=item.account_code,
            account_name=item.account_name,
            name_ko=item.name_ko,
            name_en=item.name_en,
            sort_order=item.sort_order,
            is_total=item.is_total,
            level=level,
            reported=reported,
            audited=audited,
            variance=variance,
            remark_text=remark.text if remark else None,
            diff_code=diff_code,
            is_material=(abs(variance) > materiality > 0),
            hq_reviewed=bool(remark.hq_reviewed) if remark else False,
            reported_check_diff=reported_check_diff,
            formula_positions=formula_positions,
        ))

    return rows


# ─── 내부 헬퍼 ──────────────────────────────────────────────


def _get_item_level(item: COAItem) -> int:
    """DB 레벨 그대로 반환 (level1=1, level2=2, ..., level5=5)."""
    if item.level5:
        return 5
    if item.level4:
        return 4
    if item.level3:
        return 3
    if item.level2:
        return 2
    if item.level1:
        return 1
    return 0


def _bs_sign(account_code: str) -> float:
    """FS01 B/S 계정의 차변-대변 부호 보정 계수.

    부채(2)·자본(3)은 대변 정상 → TB 순액(음수)을 양수 표시값으로 반전.
    자산(1)은 차변 정상 → 그대로. Z코드는 둘째 자리로 판별(Z1=자산, Z2=부채, Z3=자본).
    Reported(본사보고)가 전 계정 양수 관례이므로 Audited도 맞춰야 차이분석이 의미를 가짐.
    """
    if not account_code:
        return 1.0
    c0 = account_code[0]
    if c0 in ('2', '3'):
        return -1.0
    if c0.upper() == 'Z' and len(account_code) >= 2 and account_code[1] in ('2', '3'):
        return -1.0
    return 1.0


def _pl_sign(account_code: str) -> float:
    """FS02 P/L 계정의 차변-대변 부호 보정 계수.

    대변 정상(수익·이익) → -1 : TB net(음수)을 양수 표시값으로 반전
    차변 정상(비용·손실) → +1 : TB net(양수) 그대로 표시
    """
    if not account_code:
        return 1.0
    c0 = account_code[0]
    if c0 == '4':                              # 수익 계정
        return -1.0
    if c0 == '7':
        return -1.0 if account_code[1:2] == '1' else 1.0  # 71=수익, 72=비용
    if c0 == '9':                              # 기타포괄손익 (대변 정상)
        return -1.0
    if c0.upper() == 'Z' and len(account_code) >= 2:
        return -1.0 if account_code[1] in ('7', '9') else 1.0  # Z7/Z9=수익, Z8=비용
    return 1.0                                 # 5(COGS), 6(SGA), 8(세금) = 비용


def _sum_children_audited(
    parent_idx: int,
    all_items: list[COAItem],
    levels: list[int],
    audited_map: dict[str, float],
    sheet: str = '',
    linked: dict[str, float] | None = None,
) -> float:
    """소계 행의 자식(리프) audited 합산.

    FS02 자식 있는 소계:
      - 단일 부호 유형(순수 수익 또는 순수 비용): _pl_sign() 적용 → 모두 양수 표시
      - 혼합 부호 (A7 영업외수익/비용처럼 71+72 포함): raw 합산 후 반전
        → income - expense 형태로 올바른 순이익 산출
    FS02 계산행(자식 없음 = A59/A69/A79/A89):
        raw 누적합 반전 → 올바른 이익/손익값 산출
    """
    parent_level = levels[parent_idx]
    parent_code = all_items[parent_idx].account_code or ""
    found_leaves: list[tuple[str, float]] = []

    for i in range(parent_idx + 1, len(all_items)):
        child_level = levels[i]
        if child_level == 0:
            continue
        if all_items[i].is_total and child_level <= parent_level:
            break
        if not all_items[i].is_total:
            code = all_items[i].account_code or ""
            # FS02 연동 계정(당기순이익 등)은 연동값으로 합산해야 상위 소계·총자본이 리프와 일치
            if linked and code in linked:
                net = linked[code]
            else:
                net = audited_map.get(code, 0.0)
            found_leaves.append((code, net))

    if found_leaves:
        if sheet == 'FS02':
            sign_types = {_pl_sign(code) for code, _ in found_leaves if code}
            if len(sign_types) > 1:
                # 수익+비용 혼합 행 (A7 등): raw 합산 반전 → income - expense
                return -sum(net for _, net in found_leaves)
            else:
                total = sum(net * _pl_sign(code) for code, net in found_leaves)
            # A99(당기순이익) 전용 폴백: 비지배주주 리프(99210101)에 TB 데이터가 없어
            # 합계가 0으로 잡히는 케이스에서만 누적합으로 복구한다.
            # parent_level만으로 판단하면 A9(기타포괄손익)처럼 실제로 당기 OCI가 0인
            # 정상 케이스까지 걸려서, 진짜 0이어야 할 값이 당기순이익과 같은 값으로
            # 잘못 대체되는 버그가 있었음 → account_code까지 확인해 A99만 예외 처리.
            if total != 0.0 or parent_level != 1 or parent_code != 'A99':
                return total
            # fall through to cumulative (A99 전용)
        else:
            # FS01: 부채·자본 리프는 _bs_sign으로 양수 반전 후 합산 → 소계도 양수 표시.
            # 연동 계정(linked)은 대변 관례(-값)로 들어오므로 반전되어 리프 표시값과 일치.
            return sum(net * _bs_sign(code) for code, net in found_leaves)

    # 직접 자식 없는 P/L 계산행 (A59 매출총이익, A69 영업이익 등):
    # raw 누적합 반전 → -(매출raw + 매출원가raw + ...) = 양수 이익
    if sheet == 'FS02':
        raw_cumulative = sum(
            audited_map.get(all_items[i].account_code or "", 0.0)
            for i in range(parent_idx)
            if levels[i] > 0 and not all_items[i].is_total
        )
        return -raw_cumulative

    return 0.0


def _calc_fs02_code_audited(
    code: str, db: Session, audited_map: dict[str, float]
) -> Optional[float]:
    """FS02 시트 기준 특정 계정코드의 Audited 계산값 (FS01 연동용).

    FS02 화면에 표시되는 값과 동일한 로직(_sum_children_audited / _pl_sign)을 재사용해
    A99(당기순이익) 같은 계산행 값을 그대로 가져온다. 코드가 없으면 None.
    """
    items = (
        db.query(COAItem)
        .filter_by(sheet="FS02")
        .order_by(COAItem.sort_order)
        .all()
    )
    if not items:
        return None
    levels = [_get_item_level(it) for it in items]
    for idx, it in enumerate(items):
        if (it.account_code or "") == code:
            if it.is_total:
                return _sum_children_audited(idx, items, levels, audited_map, "FS02")
            return audited_map.get(code, 0.0) * _pl_sign(code)
    return None


def _find_formula_leaves(
    parent_idx: int,
    all_items: list[COAItem],
    levels: list[int],
    sheet: str,
) -> Optional[list[int]]:
    """소계 행의 Audited 값을 Excel "=SUM(...)" 수식으로 표현 가능한지 판단하고,
    가능하면 합산 대상 리프들의 coa_items 인덱스 목록을 반환한다.

    _sum_children_audited()와 동일한 방식으로 리프를 수집하되(자식 소계는 건너뛰고
    그 아래 리프까지 파고듦), 아래 경우엔 단순 SUM으로 정확히 재현할 수 없어 None:
      - 자식 리프가 하나도 없는 계산행 (A59/A69/A79/A89 등 — 이전 섹션 누적합 폴백)
      - FS02에서 부호가 섞인 소계 (A7 영업외수익/비용처럼 수익+비용이 함께 있는 경우) —
        표시된 리프 값을 그대로 더하면 실제 계산 결과(반전 후 합산)와 달라짐
      - A99(당기순이익): 자식 리프가 있어도(비지배주주 리프 등) 그 리프에 TB 데이터가
        없으면 실제로는 누적합 폴백을 타므로, 단순 리프 합산 수식으로는 재현 불가
    FS01은 부호 보정이 섹션(자산/부채/자본)별로 항상 균일해 이 문제가 생기지 않는다.
    """
    parent_code = all_items[parent_idx].account_code or ""
    if parent_code == "A99":
        return None

    parent_level = levels[parent_idx]
    leaves: list[int] = []
    codes: list[str] = []

    for i in range(parent_idx + 1, len(all_items)):
        child_level = levels[i]
        if child_level == 0:
            continue
        if all_items[i].is_total and child_level <= parent_level:
            break
        if not all_items[i].is_total:
            leaves.append(i)
            codes.append(all_items[i].account_code or "")

    if not leaves:
        return None

    if sheet == "FS02":
        sign_types = {_pl_sign(c) for c in codes if c}
        if len(sign_types) > 1:
            return None

    return leaves


def _sum_children_reported(
    parent_idx: int,
    all_items: list[COAItem],
    levels: list[int],
    reported_map: dict[str, float],
    sheet: str = "",
) -> Optional[float]:
    """소계 행의 자식(리프) Reported 값 단순 합산 — 부호 보정 없음(Reported는 이미 양수 관례).

    리프 선정은 _find_formula_leaves()와 동일한 규칙을 재사용한다 — 자식 리프가 없는
    계산행(A59/A69 등)뿐 아니라, FS02에서 수익+비용이 섞인 소계(A7 영업외수익/비용)도
    단순 합산으로는 뜻이 없으므로(수익-비용이어야 함) 제외해야 한다. 이걸 놓치면 A7 같은
    행에서 실제로는 문제없는데 말도 안 되게 큰 가짜 차이가 표시되는 버그가 생긴다.
    """
    leaves = _find_formula_leaves(parent_idx, all_items, levels, sheet)
    if leaves is None:
        return None
    return sum(reported_map.get(all_items[i].account_code or "", 0.0) for i in leaves)


def _build_reported_map(period_id: int, company_id: int, db: Session) -> dict[str, float]:
    rows = (
        db.query(HQReported.account_code, func.sum(HQReported.amount))
        .filter_by(period_id=period_id, company_id=company_id)
        .group_by(HQReported.account_code)
        .all()
    )
    return {code: (amt or 0.0) for code, amt in rows}


def _build_audited_map(period_id: int, company_id: int, db: Session) -> dict[str, float]:
    rows = (
        db.query(
            TBEntry.account_code,
            func.sum(TBEntry.debit) - func.sum(TBEntry.credit),
        )
        .filter_by(period_id=period_id, company_id=company_id)
        .group_by(TBEntry.account_code)
        .all()
    )
    return {code: (net or 0.0) for code, net in rows}


def _build_remarks_map(
    sheet: str, period_id: int, company_id: int, db: Session
) -> dict[str, Remark]:
    rows = (
        db.query(Remark)
        .filter_by(sheet=sheet, period_id=period_id, company_id=company_id)
        .all()
    )
    return {r.account_code: r for r in rows}


def _classify(variance: float, remark: Optional[Remark]) -> str:
    if abs(variance) < 1e-6:
        return "NONE"
    if not remark or not remark.text:
        return "UNEXPLAINED"
    return remark.diff_code or "EXPLAINED"


# ─── KRW 환산 (관리자 화면 전용) ─────────────────────────────────


def _is_equity_code(code: str) -> bool:
    """FS01 자본(Equity) 계정 여부. 숫자코드 첫자리=3, 또는 Z코드 둘째자리=3."""
    if not code:
        return False
    c0 = code[0]
    if c0 == '3':
        return True
    if c0.upper() == 'Z' and len(code) >= 2 and code[1] == '3':
        return True
    return False


def _collect_leaf_descendants(rows: list["FSRow"], parent_idx: int) -> list["FSRow"]:
    """소계 행(parent_idx)의 모든 리프 후손을 계층 깊이 무관하게 수집.

    calculate_fs()가 반환하는 rows는 이미 COA sort_order 순서대로 나열돼 있어,
    parent 바로 다음부터 자기와 같거나 높은 레벨의 소계가 나올 때까지가 그 하위 전체다.
    """
    parent_level = rows[parent_idx].level
    leaves: list["FSRow"] = []
    for i in range(parent_idx + 1, len(rows)):
        r = rows[i]
        if r.is_total and r.level <= parent_level:
            break
        if not r.is_total:
            leaves.append(r)
    return leaves


def attach_krw(rows: list["FSRow"], sheet: str, company, period, db: Session) -> list["FSRow"]:
    """rows에 KRW 환산 컬럼(reported_krw/audited_krw/variance_krw)을 채워 반환.

    - FS01은 기말환율(closing_rate), FS02는 평균환율(avg_rate) 적용.
    - 리프(level 5)는 LC 값 × 환율. 상위 계정(소계)은 리프 KRW 값의 합(선형이므로
      "LC 소계 × 환율"과 결과가 항상 같다 — FS02의 부호 혼합·자식 없는 계산행처럼
      LC 소계 자체가 이미 올바르게 계산되어 있으므로 그대로 재사용).
    - FS01 자본(Equity) 리프는 환율 자동환산 대신 EquityKrwOverride 수기 입력값을 쓰고,
      그 상위 소계는 (수기 입력된) 리프 KRW 값들의 단순 합으로 구한다.
    - 회사 통화가 KRW면 환율 조회·수기 입력 없이 LC 값을 그대로 사용한다(rate=1).
    - 해당 연도·통화의 CurrencyRate가 없으면 KRW 컬럼은 비워둔다(None).
    """
    from models.models import CurrencyRate, EquityKrwOverride  # 순환참조 방지

    is_krw_company = (company.currency or "").upper() == "KRW"
    rate: Optional[float] = 1.0 if is_krw_company else None
    if not is_krw_company:
        cr = db.query(CurrencyRate).filter_by(year=period.year, currency=company.currency).first()
        if cr:
            rate = cr.closing_rate if sheet == "FS01" else cr.avg_rate

    overrides: dict[str, "EquityKrwOverride"] = {}
    if sheet == "FS01" and not is_krw_company:
        overrides = {
            o.account_code: o
            for o in db.query(EquityKrwOverride)
            .filter_by(period_id=period.id, company_id=company.id)
            .all()
        }

    # 1차: 리프(level 5) 값 채우기
    for row in rows:
        if row.level != 5:
            continue
        code = row.account_code or ""
        if sheet == "FS01" and not is_krw_company and _is_equity_code(code):
            row.is_equity = True
            ov = overrides.get(code)
            row.reported_krw = ov.reported_krw if ov else None
            row.audited_krw = ov.audited_krw if ov else None
        elif rate is not None:
            row.reported_krw = round(row.reported * rate)
            row.audited_krw = round(row.audited * rate)

    # 2차: 소계(is_total) 행 = 리프 후손 KRW 값의 합
    for idx, row in enumerate(rows):
        if not row.is_total:
            continue
        leaves = _collect_leaf_descendants(rows, idx)
        if not leaves:
            continue
        if sheet == "FS01" and any(l.is_equity for l in leaves):
            row.is_equity = True
            row.reported_krw = sum(l.reported_krw or 0 for l in leaves)
            row.audited_krw = sum(l.audited_krw or 0 for l in leaves)
        elif rate is not None:
            row.reported_krw = round(row.reported * rate)
            row.audited_krw = round(row.audited * rate)

    for row in rows:
        if row.reported_krw is not None and row.audited_krw is not None:
            row.variance_krw = row.audited_krw - row.reported_krw

    return rows
