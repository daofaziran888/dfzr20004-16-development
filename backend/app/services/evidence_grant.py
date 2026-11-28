"""分批查证授权领域服务：一份授权只对应一张卸货单（一批货）。

授权书由码头受理收货人委托代表时签发，写明收货单位、卸货单、代表和授权范围
（仅限计重/损毁）。代表换人时先收回原授权再签发新授权；收回只作用于该批，
同航次其他卸货单的授权不受影响。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import evidence_scope as scope_rules
from app.store import store


class EvidenceGrantService(BaseModuleService):
    MODULE = scope_rules.GRANT_MODULE
    ENTITY = "限域取证授权书"
    OPERATION_TERM = "签发授权"
    LIST_FIELDS = [
        "登记编号", "收货单位", "卸货单号", "代表姓名", "代表证件",
        "授权范围", "签发时间", "备注说明",
    ]
    REQUIRED_FIELDS = ["收货单位", "代表姓名", "卸货单号"]
    STATUS_ORDER = [scope_rules.DRAFT_STATUS, scope_rules.ACTIVE_STATUS, scope_rules.REVOKED_STATUS]
    ACTION_RULES = {"签发授权": scope_rules.ACTIVE_STATUS, "收回授权": scope_rules.REVOKED_STATUS}
    NEGATIVE_ACTIONS = ["收回授权"]

    REF_FIELDS = ["discharge_id", "voyage_id", "cargo_manifest_id"]

    # ── 登记：先核定卸货单和收货单位，再写授权范围 ──
    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        discharge = scope_rules.resolve_discharge(
            entry_id=values.get("discharge_id"),
            code=values.get("卸货单号"),
        )
        if discharge is None:
            raise scope_rules.EvidenceScopeError("找不到对应的卸货单，授权书无法关联批次", 404)

        unit = str(values.get("收货单位") or "").strip()
        actual_unit = str(discharge.get("收货单位") or "").strip()
        if unit != actual_unit:
            raise scope_rules.EvidenceScopeError(
                f"收货单位「{unit}」与卸货单 {discharge.get('登记编号')} 的收货单位「{actual_unit}」不一致",
                409,
            )
        scopes = scope_rules.parse_scope(values.get("授权范围"))
        representative = str(values.get("代表姓名") or "").strip()

        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "status": scope_rules.DRAFT_STATUS,
            "pending": True,
            "abnormal": False,
            "登记编号": scope_rules.next_code(self.MODULE, "AUTH"),
            "收货单位": actual_unit,
            "卸货单号": discharge.get("登记编号"),
            "代表姓名": representative,
            "代表证件": str(values.get("代表证件") or "").strip(),
            "授权范围": scope_rules.format_scope(scopes),
            "签发时间": "",
            "收回时间": "",
            "收回原因": "",
            "备注说明": values.get("备注说明") or "",
            "discharge_id": discharge.get("id"),
            "voyage_id": discharge.get("voyage_id"),
            "cargo_manifest_id": discharge.get("cargo_manifest_id"),
        }
        rows.append(entry)
        return entry, []

    # ── 动作：签发 / 收回 ──
    def run_action_detail(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        values = values or {}
        grant = store.find(self.MODULE, entry_id)
        if grant is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", None
        if action == "签发授权":
            return self._sign(grant, values)
        if action == "收回授权":
            return self._revoke(grant, values)
        return super().run_action_detail(entry_id, action, values)

    def _sign(
        self,
        grant: dict[str, Any],
        values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        if grant.get("status") == scope_rules.REVOKED_STATUS:
            return grant, "授权书已收回，不能重新签发，请另行签发新授权", {
                "ok": False,
                "reason": "授权书已收回",
                "grant": scope_rules.grant_snapshot(grant),
            }
        discharge = store.find("discharge", scope_rules.as_int(grant.get("discharge_id")) or 0)
        if discharge is None:
            return grant, "授权书关联的卸货单不存在，不能签发", {
                "ok": False,
                "grant": scope_rules.grant_snapshot(grant),
            }
        if str(grant.get("收货单位") or "") != str(discharge.get("收货单位") or ""):
            return grant, "授权书收货单位与卸货单不一致，不能签发", {
                "ok": False,
                "grant": scope_rules.grant_snapshot(grant),
            }
        scope_rules.parse_scope(grant.get("授权范围"))

        # 同一批货只保留一份生效授权：代表交接时旧授权先收回。
        revoked: list[dict[str, Any]] = []
        for other in scope_rules.active_grants_for_discharge(grant.get("discharge_id")):
            if other.get("id") == grant.get("id"):
                continue
            scope_rules.revoke_grant(
                other,
                str(values.get("收回原因") or f"收货人更换代表，授权改由「{grant.get('代表姓名')}」办理"),
            )
            revoked.append(scope_rules.grant_snapshot(other))

        grant["status"] = scope_rules.ACTIVE_STATUS
        grant["pending"] = False
        grant["abnormal"] = False
        grant["签发时间"] = scope_rules.now_text()
        message = f"{self.ENTITY}已签发"
        if revoked:
            message += f"，同批原授权 {len(revoked)} 份同步收回"
        return grant, message, {
            "ok": True,
            "grant": scope_rules.grant_snapshot(grant),
            "revoked": revoked,
        }

    def _revoke(
        self,
        grant: dict[str, Any],
        values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        if grant.get("status") == scope_rules.REVOKED_STATUS:
            return grant, "授权书已经收回，无需重复操作", {
                "ok": True,
                "grant": scope_rules.grant_snapshot(grant),
            }
        scope_rules.revoke_grant(grant, str(values.get("收回原因") or "收货人收回该批授权"))
        return grant, f"{self.ENTITY}已收回，仅影响卸货单 {grant.get('卸货单号')} 这一批", {
            "ok": True,
            "grant": scope_rules.grant_snapshot(grant),
        }

    # ── 核查：货损提交损毁证明前先看授权书是否覆盖本批 ──
    def check(self, grant_id: int) -> dict[str, Any]:
        grant = store.find(self.MODULE, grant_id)
        if grant is None:
            return {"found": False, "grant_id": grant_id, "valid": False, "reason": "授权书不存在"}
        result: dict[str, Any] = {
            "found": True,
            "valid": False,
            "grant": scope_rules.grant_snapshot(grant),
            "receipts": len(scope_rules.list_receipts_for_grant(grant_id)),
        }
        try:
            scope_rules.ensure_grant_active(grant)
            discharge, manifest = scope_rules.grant_batch(grant)
        except scope_rules.EvidenceScopeError as error:
            result["reason"] = error.message
            return result
        result.update({
            "valid": True,
            "卸货单号": discharge.get("登记编号"),
            "收货单位": discharge.get("收货单位"),
            "实卸重量": discharge.get("实卸重量"),
            "cargo_manifest_id": discharge.get("cargo_manifest_id"),
            "货物品名": manifest.get("货物品名") if manifest else None,
            "授权范围": grant.get("授权范围"),
        })
        return result

    def ledger(self, grant_id: int) -> dict[str, Any]:
        """一份授权的全生命周期：申请、凭证都在这里追。"""
        grant = store.find(self.MODULE, grant_id)
        if grant is None:
            return {"found": False, "grant_id": grant_id}
        requests = [
            row for row in store.rows(scope_rules.REQUEST_MODULE)
            if scope_rules.as_int(row.get("grant_id")) == grant_id
        ]
        receipts = scope_rules.list_receipts_for_grant(grant_id)
        return {
            "found": True,
            "grant": scope_rules.grant_snapshot(grant),
            "requests": requests,
            "receipts": receipts,
        }
