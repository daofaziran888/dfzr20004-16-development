"""取证凭证领域服务：码头出具后不可撤回，凭证永远能追回实际使用的授权和卸货单。

凭证是“已经给出的证据”的记账，不是授权本身。授权被收回后凭证仍然有效，
只追加追溯记录，不改变凭证的出具时间和内容。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import evidence_scope as scope_rules
from app.store import store


class EvidenceReceiptService(BaseModuleService):
    MODULE = scope_rules.RECEIPT_MODULE
    ENTITY = "取证凭证"
    OPERATION_TERM = "出具凭证"
    LIST_FIELDS = [
        "登记编号", "授权书编号", "收货单位", "代表姓名",
        "卸货单号", "取证类型", "出具时间", "关联申请编号",
    ]
    REQUIRED_FIELDS = []
    STATUS_ORDER = ["已出具", "已追溯"]
    ACTION_RULES = {"补记追溯": "已追溯"}
    NEGATIVE_ACTIONS = []

    REF_FIELDS = ["grant_id", "request_id", "discharge_id", "voyage_id", "cargo_manifest_id"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 凭证只能由受理取证出具，不接受随意登记。
        raise scope_rules.EvidenceScopeError("取证凭证由码头受理取证时自动出具，不能直接登记", 405)

    def trace(self, receipt_id: int) -> dict[str, Any]:
        """凭证追溯：凭证 → 申请 → 授权（含收回信息）→ 卸货单。"""
        receipt = store.find(self.MODULE, receipt_id)
        if receipt is None:
            return {"found": False, "receipt_id": receipt_id}
        grant = scope_rules.find_grant(receipt.get("grant_id"))
        discharge = store.find("discharge", scope_rules.as_int(receipt.get("discharge_id")) or 0)
        request = store.find(
            scope_rules.REQUEST_MODULE, scope_rules.as_int(receipt.get("request_id")) or 0)
        return {
            "found": True,
            "receipt": receipt,
            "request": request,
            "grant": scope_rules.grant_snapshot(grant),
            "discharge": discharge,
            "authorization_used": {
                "授权书编号": receipt.get("授权书编号"),
                "代表姓名": receipt.get("代表姓名"),
                "授权范围": (receipt.get("授权快照") or {}).get("授权范围"),
                # 出具时状态固化在凭证里；当前状态看 live 授权，收回后两者不同。
                "授权状态": (receipt.get("授权快照") or {}).get("授权状态"),
                "当前授权状态": grant.get("status") if grant else "授权书已归档",
            },
        }

    def run_action_detail(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        values = values or {}
        receipt = store.find(self.MODULE, entry_id)
        if receipt is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", None
        if action == "补记追溯":
            note = str(values.get("备注说明") or "按实际使用授权补记追溯")
            receipt["status"] = "已追溯"
            receipt.setdefault("追溯记录", []).append({
                "时间": scope_rules.now_text(),
                "说明": note,
                "授权书编号": receipt.get("授权书编号"),
                "卸货单号": receipt.get("卸货单号"),
            })
            return receipt, f"{self.ENTITY}已补记追溯", {"ok": True, "receipt": receipt}
        return super().run_action_detail(entry_id, action, values)
