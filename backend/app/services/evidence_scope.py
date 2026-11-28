"""限域取证授权规则：一条授权只覆盖一张卸货单（一批货）。

这里的规则被分批查证授权、取证申请、取证凭证和货损证明共用：
- 授权书写明收货单位、卸货单和受托代表，只允许读取该批交接的计重与损毁细节；
- 代表换人后旧授权收回，新授权另发，未签发的代表一律拒绝；
- 收回哪一批的授权只影响该批，同航次其他批次的授权保持有效；
- 已经出具的凭证不受收回影响，凭证始终能追回当时使用的授权和卸货单。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from app.store import store

GRANT_MODULE = "evidence_grant"
REQUEST_MODULE = "evidence_request"
RECEIPT_MODULE = "evidence_receipt"

ACTIVE_STATUS = "已生效"
REVOKED_STATUS = "已收回"
DRAFT_STATUS = "草稿"

PENDING_REQUEST = "待受理"
ACCEPTED_REQUEST = "已受理"
REJECTED_REQUEST = "已拒绝"

WEIGHT_SCOPE = "计重"
DAMAGE_SCOPE = "损毁"
DEFAULT_SCOPE = f"{WEIGHT_SCOPE}、{DAMAGE_SCOPE}"
_SCOPE_SPLIT = re.compile(r"[、,，;；/和与及+＋\s]+")


class EvidenceScopeError(Exception):
    """限域取证过程中可预期的业务拒绝；路由层按 status_code 返回。"""

    def __init__(self, message: str, status_code: int = 403) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def next_code(module: str, prefix: str, field: str = "登记编号") -> str:
    """生成本模块下一个业务编号，例如 AUTH-0003。"""
    serial = 0
    for row in store.rows(module):
        code = str(row.get(field) or row.get("登记编号") or "")
        match = re.search(r"(\d+)$", code)
        if match:
            serial = max(serial, int(match.group(1)))
    return f"{prefix}-{serial + 1:04d}"


def _same_id(left: Any, right: Any) -> bool:
    if left is None or right is None:
        return False
    return str(left) == str(right)


def find_grant(grant_id: Any) -> dict[str, Any] | None:
    numeric = as_int(grant_id)
    return store.find(GRANT_MODULE, numeric) if numeric is not None else None


def resolve_discharge(*, entry_id: Any = None, code: Any = None) -> dict[str, Any] | None:
    """按 id、卸货单号 (DISC-0001) 或纯数字字符串定位卸货单。"""
    if entry_id not in (None, ""):
        numeric = as_int(entry_id)
        if numeric is not None:
            found = store.find("discharge", numeric)
            if found is not None:
                return found
        text = str(entry_id).strip()
        if text:
            for row in store.rows("discharge"):
                if str(row.get("登记编号") or "") == text:
                    return row
    if code not in (None, ""):
        text = str(code).strip()
        numeric = as_int(text)
        if numeric is not None:
            found = store.find("discharge", numeric)
            if found is not None:
                return found
        for row in store.rows("discharge"):
            if str(row.get("登记编号") or "") == text:
                return row
    return None


def parse_scope(raw: Any) -> set[str]:
    """把“计重、损毁”之类的范围描述解析成集合。"""
    if raw in (None, ""):
        return {WEIGHT_SCOPE, DAMAGE_SCOPE}
    if isinstance(raw, (list, tuple, set)):
        parts = [str(item) for item in raw]
    else:
        parts = [part for part in _SCOPE_SPLIT.split(str(raw)) if part]
    scopes: set[str] = set()
    for part in parts:
        if part in (WEIGHT_SCOPE, DAMAGE_SCOPE):
            scopes.add(part)
        else:
            raise EvidenceScopeError(f"授权范围「{part}」不在计重/损毁范围内", 400)
    if not scopes:
        raise EvidenceScopeError("授权范围不能为空，只允许计重/损毁", 400)
    return scopes


def format_scope(scopes: set[str]) -> str:
    ordered = [name for name in (WEIGHT_SCOPE, DAMAGE_SCOPE) if name in scopes]
    return "、".join(ordered)


def parse_evidence_type(raw: Any) -> set[str]:
    """取证类型与授权范围使用同一套词表。"""
    if raw in (None, ""):
        return {WEIGHT_SCOPE, DAMAGE_SCOPE}
    return parse_scope(raw)


def ensure_grant_active(grant: dict[str, Any] | None) -> dict[str, Any]:
    if grant is None:
        raise EvidenceScopeError("限域取证授权书不存在", 404)
    status = str(grant.get("status") or "")
    if status != ACTIVE_STATUS:
        raise EvidenceScopeError(
            f"授权书 {grant.get('登记编号') or grant.get('id')} 当前为{status or '未知状态'}，不能继续办理取证",
            403,
        )
    return grant


def ensure_representative(
    grant: dict[str, Any],
    representative: Any,
    id_no: Any = None,
) -> None:
    """代表必须是授权书登记在册的那一位；旧代表拿新授权也会被拒绝。"""
    expected = str(grant.get("代表姓名") or "").strip()
    actual = str(representative or "").strip()
    if not actual or actual != expected:
        raise EvidenceScopeError(
            f"代表「{actual or '未提供'}」与授权书登记代表「{expected}」不一致，拒绝越权取证",
            403,
        )
    expected_no = str(grant.get("代表证件") or "").strip()
    actual_no = str(id_no or "").strip()
    if expected_no and actual_no and actual_no != expected_no:
        raise EvidenceScopeError("代表证件与授权书登记信息不一致，拒绝越权取证", 403)


def ensure_batch(
    grant: dict[str, Any],
    *,
    target_discharge_id: Any = None,
    target_manifest_id: Any = None,
) -> None:
    """一份授权只能接触自己那张卸货单对应的那批货。"""
    wanted = as_int(target_discharge_id)
    if wanted is not None and wanted != as_int(grant.get("discharge_id")):
        raise EvidenceScopeError(
            f"授权书 {grant.get('登记编号') or grant.get('id')} 仅限卸货单 "
            f"{grant.get('discharge_id')}，拒绝越权查询卸货单 {wanted}",
            403,
        )
    wanted_manifest = as_int(target_manifest_id)
    if wanted_manifest is not None and wanted_manifest != as_int(grant.get("cargo_manifest_id")):
        raise EvidenceScopeError("授权书仅限本批运单，拒绝越权查询其他运单", 403)


def grant_batch(grant: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """返回授权书绑定的卸货单和运单，并复核收货单位没有被串改。"""
    discharge = store.find("discharge", as_int(grant.get("discharge_id")) or 0)
    if discharge is None:
        raise EvidenceScopeError("授权书关联的卸货单不存在或已归档", 409)
    expected = str(grant.get("收货单位") or "").strip()
    actual = str(discharge.get("收货单位") or "").strip()
    if expected and actual and expected != actual:
        raise EvidenceScopeError("授权书收货单位与卸货单不一致，已停止取证", 409)
    manifest = None
    manifest_id = as_int(discharge.get("cargo_manifest_id"))
    if manifest_id is not None:
        manifest = store.find("cargo_manifest", manifest_id)
    return discharge, manifest


def _weight_number(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip().replace("吨", "").replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _damage_rows(discharge: dict[str, Any]) -> list[dict[str, Any]]:
    manifest_id = discharge.get("cargo_manifest_id")
    if manifest_id is None:
        return []
    return [
        row for row in store.rows("cargo_damage")
        if _same_id(row.get("cargo_manifest_id"), manifest_id)
        and row.get("status") != "已撤回"
    ]


def batch_evidence(grant: dict[str, Any], evidence_type: Any = None) -> dict[str, Any]:
    """按授权范围读取该批货的计重与损毁细节。

    返回结构只包含本批卸货单的标识、实卸/托运重量和本批运单的货损记录，
    不会带出同航次其他收货人的卸货单或货损数据。
    """
    ensure_grant_active(grant)
    requested = parse_evidence_type(evidence_type)
    allowed = parse_scope(grant.get("授权范围"))
    outside = requested - allowed
    if outside:
        raise EvidenceScopeError(
            f"授权书未授予「{format_scope(outside)}」取证范围，拒绝越权查询",
            403,
        )

    discharge, manifest = grant_batch(grant)
    payload: dict[str, Any] = {
        "grant_id": grant.get("id"),
        "授权书编号": grant.get("登记编号"),
        "收货单位": grant.get("收货单位"),
        "代表姓名": grant.get("代表姓名"),
        "授权范围": format_scope(allowed),
        "取证范围": format_scope(requested),
        "discharge_id": discharge.get("id"),
        "voyage_id": discharge.get("voyage_id"),
        "cargo_manifest_id": discharge.get("cargo_manifest_id"),
        "卸货单号": discharge.get("登记编号"),
    }

    if WEIGHT_SCOPE in requested:
        shipped = _weight_number(manifest.get("托运重量")) if manifest else None
        discharged = _weight_number(discharge.get("实卸重量"))
        payload["计重"] = {
            "卸货单号": discharge.get("登记编号"),
            "卸货港口": discharge.get("卸货港口"),
            "实卸重量": discharge.get("实卸重量"),
            "托运重量": manifest.get("托运重量") if manifest else None,
            "重量差额": (
                round(discharged - shipped, 3)
                if discharged is not None and shipped is not None else None
            ),
            "交接时间": discharge.get("交接时间"),
        }

    if DAMAGE_SCOPE in requested:
        payload["损毁"] = [
            {
                "id": row.get("id"),
                # 只给本批运单的货损记录，运单号用来和申请人手上的交接单对照。
                "cargo_manifest_id": row.get("cargo_manifest_id"),
                "货损品名": row.get("货损品名"),
                "损毁程度": row.get("损毁程度"),
                "发现时间": row.get("发现时间"),
                "责任认定": row.get("责任认定"),
                "备注说明": row.get("备注说明"),
            }
            for row in _damage_rows(discharge)
        ]

    return payload


def damage_in_grant_batch(damage: dict[str, Any], grant: dict[str, Any]) -> bool:
    """货损记录必须属于授权书绑定卸货单的那张运单（同一批货）。"""
    discharge, _ = grant_batch(grant)
    damage_manifest = as_int(damage.get("cargo_manifest_id"))
    batch_manifest = as_int(discharge.get("cargo_manifest_id"))
    if damage_manifest is None or batch_manifest is None:
        return False
    if damage_manifest != batch_manifest:
        return False
    damage_voyage = as_int(damage.get("voyage_id"))
    batch_voyage = as_int(discharge.get("voyage_id"))
    if damage_voyage is not None and batch_voyage is not None and damage_voyage != batch_voyage:
        return False
    return True


def list_receipts_for_grant(grant_id: Any) -> list[dict[str, Any]]:
    numeric = as_int(grant_id)
    return [
        row for row in store.rows(RECEIPT_MODULE)
        if as_int(row.get("grant_id")) == numeric
    ]


def active_grants_for_discharge(discharge_id: Any) -> list[dict[str, Any]]:
    numeric = as_int(discharge_id)
    if numeric is None:
        return []
    return [
        row for row in store.rows(GRANT_MODULE)
        if as_int(row.get("discharge_id")) == numeric
        and str(row.get("status") or "") == ACTIVE_STATUS
    ]


def revoke_grant(grant: dict[str, Any], reason: str = "") -> None:
    """收回一条授权；只改这一条，同航次其他卸货单的授权不受影响。"""
    grant["status"] = REVOKED_STATUS
    grant["pending"] = False
    grant["收回时间"] = now_text()
    grant["收回原因"] = reason or "按收货人要求收回"


def grant_snapshot(grant: dict[str, Any] | None) -> dict[str, Any] | None:
    """授权结果快照：即使后续被收回，历史申请和凭证仍能追回当时结果。"""
    if grant is None:
        return None
    return {
        "grant_id": grant.get("id"),
        "授权书编号": grant.get("登记编号"),
        "收货单位": grant.get("收货单位"),
        "代表姓名": grant.get("代表姓名"),
        "授权范围": grant.get("授权范围"),
        "卸货单号": grant.get("卸货单号"),
        "discharge_id": grant.get("discharge_id"),
        "voyage_id": grant.get("voyage_id"),
        "cargo_manifest_id": grant.get("cargo_manifest_id"),
        "授权状态": grant.get("status"),
        "签发时间": grant.get("签发时间"),
        "收回时间": grant.get("收回时间", ""),
        "收回原因": grant.get("收回原因", ""),
    }

