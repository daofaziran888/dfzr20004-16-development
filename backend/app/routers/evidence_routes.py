"""限域取证查询路由：授权核查、申请链、凭证追溯和货损证明核验。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from app.services import service_for

router = APIRouter(prefix="/api/evidence", tags=["限域取证"])


def _service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知取证模块：{module}")
    return service


@router.get("/grant/{grant_id}/check")
def grant_check(grant_id: int) -> dict[str, Any]:
    """核查一份授权书当前是否仍可办理本批取证。"""
    return _service("evidence_grant").check(grant_id)


@router.get("/grant/{grant_id}/ledger")
def grant_ledger(grant_id: int) -> dict[str, Any]:
    """一份授权的申请与凭证台账：授权收回后仍可追。"""
    return _service("evidence_grant").ledger(grant_id)


@router.get("/discharge/{discharge_id}/chain")
def discharge_evidence_chain(discharge_id: int) -> dict[str, Any]:
    """同一批证据的前后衔接申请、对应授权与已出具凭证。"""
    return _service("evidence_request").chain(discharge_id)


@router.get("/receipt/{receipt_id}/trace")
def receipt_trace(receipt_id: int) -> dict[str, Any]:
    """凭证追溯：实际使用的授权、卸货单和关联申请。"""
    return _service("evidence_receipt").trace(receipt_id)
