"""分批取证申请领域服务：码头受理收货人委托代表的取证后出具凭证。

同一份证据可以有多份前后衔接的申请（例如收货人途中换代表）。
受理时逐项核验：授权书是否仍在生效、代表是否与授权书一致、目标批次是否就是
授权书限定的卸货单、取证范围是否在计重/损毁之内。任一项不通过就拒绝越权查询，
但申请里保留签发/交接时的授权结果，事后仍能追到当时实际使用的授权和卸货单。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import evidence_scope as scope_rules
from app.store import store

REQUEST_STATUSES = [
    scope_rules.PENDING_REQUEST,
    scope_rules.ACCEPTED_REQUEST,
    scope_rules.REJECTED_REQUEST,
    "已撤回",
]


def _time_text(value: Any) -> str:
    return str(value or "").strip().replace("T", " ")


def handover_grant_result(grant: dict[str, Any], discharge: dict[str, Any] | None) -> dict[str, Any]:
    """还原交接发生时这份授权的状态，收回后仍可追溯。"""
    issued = _time_text(grant.get("签发时间"))
    revoked = _time_text(grant.get("收回时间"))
    handover = _time_text(discharge.get("交接时间")) if discharge else ""
    if not issued:
        state = "交接时尚未签发"
    elif handover and issued > handover:
        state = "交接后补签"
    elif revoked and handover and revoked <= handover:
        state = "交接前已收回"
    elif revoked:
        state = "交接时有效，其后收回"
    else:
        state = "交接时有效"
    return {
        "授权书编号": grant.get("登记编号"),
        "代表姓名": grant.get("代表姓名"),
        "收货单位": grant.get("收货单位"),
        "授权范围": grant.get("授权范围"),
        "签发时间": issued,
        "收回时间": revoked,
        "交接时间": handover,
        "交接时授权状态": state,
    }


class EvidenceRequestService(BaseModuleService):
    MODULE = scope_rules.REQUEST_MODULE
    ENTITY = "取证申请"
    OPERATION_TERM = "发出取证申请"
    LIST_FIELDS = [
        "登记编号", "代表姓名", "授权书编号", "取证类型",
        "目标卸货单号", "申请时间", "受理结果", "备注说明",
    ]
    REQUIRED_FIELDS = ["代表姓名", "授权书编号"]
    STATUS_ORDER = REQUEST_STATUSES
    ACTION_RULES = {
        "受理取证": scope_rules.ACCEPTED_REQUEST,
        "拒绝取证": scope_rules.REJECTED_REQUEST,
        "撤回申请": "已撤回",
    }
    NEGATIVE_ACTIONS = ["拒绝取证"]

    REF_FIELDS = ["grant_id", "discharge_id", "voyage_id", "cargo_manifest_id"]

    # ── 登记申请：只解析授权书和批次，不读取证据 ──
    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        grant = scope_rules.find_grant(values.get("grant_id")) or self._find_grant_by_code(
            values.get("授权书编号"))
        if grant is None:
            raise scope_rules.EvidenceScopeError("限域取证授权书不存在，无法登记取证申请", 404)

        scopes = scope_rules.parse_evidence_type(values.get("取证类型"))
        grant_discharge = store.find(
            "discharge", scope_rules.as_int(grant.get("discharge_id")) or 0)
        target = scope_rules.resolve_discharge(
            entry_id=values.get("目标卸货单_id") or values.get("目标卸货单id")
            or values.get("目标卸货单号"),
            code=values.get("目标卸货单号"),
        ) or scope_rules.resolve_discharge(entry_id=grant.get("discharge_id"))

        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "status": scope_rules.PENDING_REQUEST,
            "pending": True,
            "abnormal": False,
            "登记编号": scope_rules.next_code(self.MODULE, "REQV"),
            "代表姓名": str(values.get("代表姓名") or "").strip(),
            "代表证件": str(values.get("代表证件") or "").strip(),
            "授权书编号": grant.get("登记编号"),
            "取证类型": scope_rules.format_scope(scopes),
            "目标卸货单号": target.get("登记编号") if target else "",
            "目标卸货单_id": target.get("id") if target else None,
            "申请时间": scope_rules.now_text(),
            "受理结果": "",
            "办理说明": "",
            "备注说明": values.get("备注说明") or "",
            "grant_id": grant.get("id"),
            "收货单位": grant.get("收货单位"),
            "证据标识": target.get("登记编号") if target else "",
            "授权快照": scope_rules.grant_snapshot(grant),
            "交接时授权结果": handover_grant_result(grant, grant_discharge),
            "discharge_id": grant.get("discharge_id"),
            "voyage_id": grant.get("voyage_id"),
            "cargo_manifest_id": grant.get("cargo_manifest_id"),
        }
        rows.append(entry)
        return entry, []

    def _find_grant_by_code(self, code: Any) -> dict[str, Any] | None:
        text = str(code or "").strip()
        if not text:
            return None
        for row in store.rows(scope_rules.GRANT_MODULE):
            if str(row.get("登记编号") or "") == text:
                return row
        return None

    # ── 动作：受理 / 拒绝 / 撤回 ──
    def run_action_detail(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        values = values or {}
        request = store.find(self.MODULE, entry_id)
        if request is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", None
        if action == "受理取证":
            return self._accept(request, values)
        if action == "拒绝取证":
            reason = str(values.get("拒绝原因") or values.get("备注说明") or "码头拒绝受理")
            return self._decide(request, False, reason)
        if action == "撤回申请":
            return self._withdraw(request, values)
        return super().run_action_detail(entry_id, action, values)

    def _accept(
        self,
        request: dict[str, Any],
        values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        if request.get("status") != scope_rules.PENDING_REQUEST:
            return request, f"取证申请当前为{request.get('status')}，只有待受理申请可以受理", {
                "ok": False,
                "reason": f"申请状态为{request.get('status')}",
                "request": request,
            }

        grant = scope_rules.find_grant(request.get("grant_id"))
        if grant is None:
            return self._decide(request, False, "授权书不存在或已归档，拒绝取证", grant=None)

        # 1) 授权必须仍然生效；收回后旧代表继续办理一律拒绝。
        try:
            scope_rules.ensure_grant_active(grant)
        except scope_rules.EvidenceScopeError as error:
            return self._decide(request, False, error.message, grant=grant)

        # 2) 申请人必须就是这份授权书登记的代表，旧代表拿新授权也不行。
        try:
            scope_rules.ensure_representative(
                grant, request.get("代表姓名"), request.get("代表证件"))
        except scope_rules.EvidenceScopeError as error:
            return self._decide(request, False, error.message, grant=grant)

        # 3) 只能查授权书限定的那一批，甲不能申请乙的交接数据。
        target_id = request.get("目标卸货单_id") or request.get("discharge_id")
        try:
            scope_rules.ensure_batch(grant, target_discharge_id=target_id)
        except scope_rules.EvidenceScopeError as error:
            return self._decide(request, False, error.message, grant=grant)

        # 4) 取证类型必须落在授权书的计重/损毁范围内。
        try:
            evidence = scope_rules.batch_evidence(grant, request.get("取证类型"))
        except scope_rules.EvidenceScopeError as error:
            return self._decide(request, False, error.message, grant=grant)

        receipt = self._issue_receipt(request, grant, evidence)
        request["status"] = scope_rules.ACCEPTED_REQUEST
        request["pending"] = False
        request["abnormal"] = False
        request["受理结果"] = scope_rules.ACCEPTED_REQUEST
        request["受理时间"] = scope_rules.now_text()
        request["办理说明"] = "核验通过，已出具取证凭证"
        request["凭证编号"] = receipt.get("登记编号")
        request["receipt_id"] = receipt.get("id")
        request["当前授权快照"] = scope_rules.grant_snapshot(grant)
        return request, f"取证申请已受理，凭证 {receipt.get('登记编号')} 已出具", {
            "ok": True,
            "request": request,
            "receipt": receipt,
            "evidence": evidence,
            "grant": scope_rules.grant_snapshot(grant),
        }

    def _decide(
        self,
        request: dict[str, Any],
        accepted: bool,
        reason: str,
        grant: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        """记录受理结论；拒绝时保留交接当时和当前的授权结果。"""
        if grant is None:
            grant = scope_rules.find_grant(request.get("grant_id"))
        request["status"] = (
            scope_rules.ACCEPTED_REQUEST if accepted else scope_rules.REJECTED_REQUEST)
        request["pending"] = False
        request["abnormal"] = not accepted
        request["受理结果"] = request["status"]
        request["受理时间"] = scope_rules.now_text()
        request["办理说明"] = reason
        if not accepted:
            request["拒绝原因"] = reason
        request["当前授权快照"] = scope_rules.grant_snapshot(grant)
        return request, reason, {
            "ok": accepted,
            "拒绝": not accepted,
            "reason": reason,
            "request": request,
            "grant": scope_rules.grant_snapshot(grant),
            "交接时授权结果": request.get("交接时授权结果"),
            "receipts": scope_rules.list_receipts_for_grant(request.get("grant_id")),
        }

    def _withdraw(
        self,
        request: dict[str, Any],
        values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        if request.get("status") == scope_rules.ACCEPTED_REQUEST:
            return request, "取证申请已受理并出具凭证，不能撤回", {
                "ok": False,
                "reason": "已受理的申请不能撤回",
                "request": request,
            }
        request["status"] = "已撤回"
        request["pending"] = False
        request["abnormal"] = False
        request["办理说明"] = str(values.get("备注说明") or "申请人撤回")
        return request, "取证申请已撤回", {"ok": True, "request": request}

    def _issue_receipt(
        self,
        request: dict[str, Any],
        grant: dict[str, Any],
        evidence: dict[str, Any],
    ) -> dict[str, Any]:
        discharge = store.find("discharge", scope_rules.as_int(grant.get("discharge_id")) or 0)
        rows = store.rows(scope_rules.RECEIPT_MODULE)
        receipt: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "status": "已出具",
            "pending": False,
            "abnormal": False,
            "登记编号": scope_rules.next_code(scope_rules.RECEIPT_MODULE, "RCET"),
            "授权书编号": grant.get("登记编号"),
            "代表姓名": grant.get("代表姓名"),
            "收货单位": grant.get("收货单位"),
            "卸货单号": grant.get("卸货单号"),
            "取证类型": request.get("取证类型"),
            "出具时间": scope_rules.now_text(),
            "关联申请编号": request.get("登记编号"),
            "备注说明": "码头受理取证后出具，授权收回不影响本凭证追溯",
            "grant_id": grant.get("id"),
            "request_id": request.get("id"),
            "discharge_id": grant.get("discharge_id"),
            "voyage_id": grant.get("voyage_id"),
            "cargo_manifest_id": grant.get("cargo_manifest_id"),
            "授权快照": scope_rules.grant_snapshot(grant),
            "卸货单快照": {
                "卸货单号": discharge.get("登记编号") if discharge else None,
                "卸货港口": discharge.get("卸货港口") if discharge else None,
                "收货单位": discharge.get("收货单位") if discharge else None,
                "实卸重量": discharge.get("实卸重量") if discharge else None,
                "交接时间": discharge.get("交接时间") if discharge else None,
            },
            "取证内容": evidence,
        }
        rows.append(receipt)
        return receipt

    # ── 查询：某批证据的前后申请链 ──
    def chain(self, discharge_id: int) -> dict[str, Any]:
        discharge = store.find("discharge", discharge_id)
        if discharge is None:
            return {"found": False, "discharge_id": discharge_id}
        requests = [
            row for row in store.rows(self.MODULE)
            if scope_rules.as_int(row.get("目标卸货单_id")) == discharge_id
        ]
        requests.sort(key=lambda row: (str(row.get("申请时间") or ""), int(row.get("id") or 0)))
        receipts = [
            row for row in store.rows(scope_rules.RECEIPT_MODULE)
            if scope_rules.as_int(row.get("discharge_id")) == discharge_id
        ]
        grants = [
            row for row in store.rows(scope_rules.GRANT_MODULE)
            if scope_rules.as_int(row.get("discharge_id")) == discharge_id
        ]
        return {
            "found": True,
            "discharge_id": discharge_id,
            "卸货单号": discharge.get("登记编号"),
            "收货单位": discharge.get("收货单位"),
            "grants": [scope_rules.grant_snapshot(row) for row in grants],
            "requests": requests,
            "receipts": receipts,
        }
