"""货损记录领域服务：关联运单和航次。

提交损毁证明前必须先用限域取证授权书核实卸货单：授权书必须仍在生效，
且授权书绑定的卸货单/运单就是本货损记录所属的那一批货。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import evidence_scope as scope_rules
from app.store import store


class CargoDamageService(BaseModuleService):
    MODULE = "cargo_damage"
    ENTITY = "货损报告"
    OPERATION_TERM = "上报货损"
    LIST_FIELDS = [
        "货损品名", "损毁程度", "发现时间", "责任认定",
        "关联授权书", "关联卸货单", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["货损品名", "损毁程度", "发现时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "上报货损": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
        "提交损毁证明": "已确认",
    }
    NEGATIVE_ACTIONS = []

    REF_FIELDS = ["voyage_id", "cargo_manifest_id"]

    def run_action_detail(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        values = values or {}
        damage = store.find(self.MODULE, entry_id)
        if damage is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", None
        if action == "提交损毁证明":
            return self._submit_proof(damage, values)
        if action == "核查限域取证授权书":
            return self._check_grant(damage, values)
        return super().run_action_detail(entry_id, action, values)

    # ── 核查授权书：只读，不改变货损状态 ──
    def _check_grant(
        self,
        damage: dict[str, Any],
        values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        grant = self._resolve_grant(values)
        if grant is None:
            return damage, "未找到限域取证授权书，无法核查", {
                "ok": False, "verified": False, "reason": "授权书不存在"}
        result = self._verify_for_damage(damage, grant)
        message = "授权书核查通过，可提交损毁证明" if result["verified"] else result["reason"]
        return damage, message, {"ok": result["verified"], **result}

    # ── 提交损毁证明：先用授权书关联卸货单，再固化证明 ──
    def _submit_proof(
        self,
        damage: dict[str, Any],
        values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        grant = self._resolve_grant(values)
        if grant is None:
            return damage, "提交损毁证明前必须先选定限域取证授权书", {
                "ok": False, "verified": False, "reason": "缺少限域取证授权书"}
        result = self._verify_for_damage(damage, grant)
        if not result["verified"]:
            return damage, result["reason"], {"ok": False, **result}

        discharge = result["discharge"]
        proof = {
            "提交时间": scope_rules.now_text(),
            "授权书编号": grant.get("登记编号"),
            "卸货单号": discharge.get("登记编号"),
            "收货单位": discharge.get("收货单位"),
            "代表姓名": grant.get("代表姓名"),
            "授权范围": grant.get("授权范围"),
            "实卸重量": discharge.get("实卸重量"),
            "grant_id": grant.get("id"),
            "discharge_id": discharge.get("id"),
            "授权快照": scope_rules.grant_snapshot(grant),
            "证据": scope_rules.batch_evidence(grant, scope_rules.DAMAGE_SCOPE),
        }
        damage["关联授权书"] = grant.get("登记编号")
        damage["关联卸货单"] = discharge.get("登记编号")
        damage["损毁证明"] = proof
        damage["damage_grant_id"] = grant.get("id")
        damage["damage_discharge_id"] = discharge.get("id")
        damage["status"] = self.ACTION_RULES["提交损毁证明"]
        damage["pending"] = False
        damage["abnormal"] = True
        return damage, f"{self.ENTITY}已提交损毁证明，关联授权书 {grant.get('登记编号')}", {
            "ok": True,
            "verified": True,
            "proof": proof,
            **result,
        }

    def _resolve_grant(self, values: dict[str, Any]) -> dict[str, Any] | None:
        grant = scope_rules.find_grant(values.get("grant_id"))
        if grant is not None:
            return grant
        code = str(values.get("授权书编号") or "").strip()
        if code:
            for row in store.rows(scope_rules.GRANT_MODULE):
                if str(row.get("登记编号") or "") == code:
                    return row
        return None

    def _verify_for_damage(
        self,
        damage: dict[str, Any],
        grant: dict[str, Any],
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "verified": False,
            "grant": scope_rules.grant_snapshot(grant),
        }
        try:
            scope_rules.ensure_grant_active(grant)
            discharge, manifest = scope_rules.grant_batch(grant)
        except scope_rules.EvidenceScopeError as error:
            result["reason"] = error.message
            return result

        damage_manifest = scope_rules.as_int(damage.get("cargo_manifest_id"))
        batch_manifest = scope_rules.as_int(discharge.get("cargo_manifest_id"))
        if damage_manifest is None or batch_manifest is None or damage_manifest != batch_manifest:
            result["reason"] = (
                f"货损记录所属运单 {damage_manifest or '未关联'} 与授权书卸货单 "
                f"{discharge.get('登记编号')} 的运单 {batch_manifest or '未关联'} 不一致，拒绝越权取证"
            )
            result["discharge"] = discharge
            return result

        damage_voyage = scope_rules.as_int(damage.get("voyage_id"))
        batch_voyage = scope_rules.as_int(discharge.get("voyage_id"))
        if damage_voyage is not None and batch_voyage is not None and damage_voyage != batch_voyage:
            result["reason"] = "货损记录与授权书分属不同航次，拒绝越权取证"
            result["discharge"] = discharge
            return result

        allowed = scope_rules.parse_scope(grant.get("授权范围"))
        if scope_rules.DAMAGE_SCOPE not in allowed:
            result["reason"] = "授权书未授予损毁细节取证范围，不能提交损毁证明"
            result["discharge"] = discharge
            return result

        result.update({
            "verified": True,
            "reason": "",
            "discharge": discharge,
            "manifest": manifest,
            "卸货单号": discharge.get("登记编号"),
            "收货单位": discharge.get("收货单位"),
            "货物品名": manifest.get("货物品名") if manifest else None,
        })
        return result
