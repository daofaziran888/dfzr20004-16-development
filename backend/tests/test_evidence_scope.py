"""限域取证授权：分批查证、代表交接和凭证追溯的端到端测试。

覆盖：同航次甲/乙两批货各一张交接单；甲在途换代表；旧代表继续办理被拒；
新代表取证；甲申请乙的数据被拒；授权核对与凭证追溯。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.store import Store
import app.store as store_module

client = TestClient(app)


@pytest.fixture(autouse=True)
def fresh_store(monkeypatch):
    """每个用例使用独立的内存仓库，避免种子数据和用例之间互相污染。"""
    isolated = Store()
    monkeypatch.setattr(store_module, "store", isolated)
    # 服务模块里 `from app.store import store` 拿到的是绑定的旧对象，这里逐个改回。
    import app.services.base as base_module
    import app.services.evidence_scope as scope_module
    import app.services.evidence_grant as grant_module
    import app.services.evidence_request as request_module
    import app.services.evidence_receipt as receipt_module
    import app.services.cargo_damage as damage_module
    import app.services.pipeline as pipeline_module
    for module in (base_module, scope_module, grant_module, request_module,
                   receipt_module, damage_module, pipeline_module):
        monkeypatch.setattr(module, "store", isolated)
    # 取证模块从空台账开始，示例授权/凭证留给起服务后演示。
    for module in ("evidence_grant", "evidence_request", "evidence_receipt"):
        isolated.rows(module).clear()
    yield isolated


def _create(module: str, values: dict) -> dict:
    resp = client.post(f"/api/{module}", json={"values": values})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"], data["message"]
    return data["entry"]


def _action(module: str, entry_id: int, action: str, values: dict | None = None) -> dict:
    resp = client.post(
        f"/api/{module}/{entry_id}/actions",
        json={"action": action, "values": values or {}},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _grant(unit: str, discharge_id: int, representative: str, id_no: str,
           scope: str = "计重、损毁") -> dict:
    grant = _create("evidence_grant", {
        "收货单位": unit,
        "卸货单号": f"DISC-000{discharge_id}",
        "代表姓名": representative,
        "代表证件": id_no,
        "授权范围": scope,
    })
    signed = _action("evidence_grant", grant["id"], "签发授权")
    assert signed["ok"], signed["message"]
    return signed["entry"]


def _request(representative: str, grant: dict, target_id: int,
             evidence_type: str = "计重、损毁", id_no: str = "") -> dict:
    return _create("evidence_request", {
        "代表姓名": representative,
        "代表证件": id_no or grant.get("代表证件") or ("ID-" + representative),
        "授权书编号": grant["登记编号"],
        "取证类型": evidence_type,
        "目标卸货单_id": target_id,
    })


# ── 场景 1：同船两批货，授权互不干扰 ───────────────────────────────
def test_two_units_same_voyage_keep_separate_grants():
    """甲、乙同航次各一张交接单，各自授权；收回甲的授权不能让乙的失效。"""
    assert client.get("/api/discharge/1").json()["voyage_id"] == 1
    assert client.get("/api/discharge/2").json()["voyage_id"] == 1

    grant_a = _grant("武汉钢铁集团", 1, "周代表", "ID-甲-旧")
    grant_b = _grant("武汉焦化厂", 2, "吴代表", "ID-乙-01")

    revoked = _action("evidence_grant", grant_a["id"], "收回授权")
    assert revoked["ok"]

    check_a = client.get(f"/api/evidence/grant/{grant_a['id']}/check").json()
    check_b = client.get(f"/api/evidence/grant/{grant_b['id']}/check").json()
    assert not check_a["valid"]
    assert check_b["valid"], "同航次另一批的授权不应被连带收回"

    # 乙代表仍能正常取证
    req_b = _request("吴代表", grant_b, 2)
    accepted = _action("evidence_request", req_b["id"], "受理取证")
    assert accepted["ok"], accepted["message"]
    assert accepted["data"]["receipt"]["卸货单号"] == "DISC-0002"


# ── 场景 2：甲在途换代表，旧代表不能再办 ─────────────────────────────
def test_representative_handover_old_rep_rejected_keeps_result():
    grant_old = _grant("武汉钢铁集团", 1, "周代表", "ID-甲-旧")
    old_request = _request("周代表", grant_old, 1, id_no="ID-甲-旧")
    first = _action("evidence_request", old_request["id"], "受理取证")
    assert first["ok"]
    receipt_before = first["data"]["receipt"]["登记编号"]

    # 甲换代表：旧授权收回，新授权签发
    _action("evidence_grant", grant_old["id"], "收回授权", {"收回原因": "甲更换代表"})
    grant_new = _grant("武汉钢铁集团", 1, "郑代表", "ID-甲-新")

    # 旧代表继续办理同一批取证：拒绝，但保留交接时的授权结果
    late_request = _request("周代表", grant_old, 1, id_no="ID-甲-旧")
    rejected = _action("evidence_request", late_request["id"], "受理取证")
    assert not rejected["ok"]
    assert "收回" in rejected["message"] or "不能继续" in rejected["message"]
    assert rejected["data"]["交接时授权结果"]["代表姓名"] == "周代表"
    assert rejected["data"]["receipts"], "拒绝越权查询时仍应保留此前已出具的凭证"

    # 新代表就同一份证据再次取证：受理，形成前后衔接的第二份凭证
    new_request = _request("郑代表", grant_new, 1, id_no="ID-甲-新")
    second = _action("evidence_request", new_request["id"], "受理取证")
    assert second["ok"], second["message"]
    receipt_after = second["data"]["receipt"]["登记编号"]
    assert receipt_after != receipt_before

    chain = client.get("/api/evidence/discharge/1/chain").json()
    assert [r["登记编号"] for r in chain["receipts"]] == [receipt_before, receipt_after]
    assert len(chain["grants"]) == 2

    # 已经给出的凭证仍能追到当时实际使用的授权和卸货单
    trace = client.get(f"/api/evidence/receipt/{first['data']['receipt']['id']}/trace").json()
    assert trace["authorization_used"]["授权书编号"] == grant_old["登记编号"]
    assert trace["authorization_used"]["代表姓名"] == "周代表"
    assert trace["discharge"]["登记编号"] == "DISC-0001"
    assert trace["grant"]["授权状态"] == "已收回"


# ── 场景 3：新代表不能申请乙的数据 ───────────────────────────────────
def test_cross_batch_query_rejected():
    grant_new = _grant("武汉钢铁集团", 1, "郑代表", "ID-甲-新")
    _grant("武汉焦化厂", 2, "吴代表", "ID-乙-01")

    cross = _request("郑代表", grant_new, 2, id_no="ID-甲-新")
    denied = _action("evidence_request", cross["id"], "受理取证")
    assert not denied["ok"]
    assert "越权" in denied["message"]
    assert denied["data"]["request"]["status"] == "已拒绝"

    # 越权被拒后没有产生凭证；原授权仍可用于自己的批次
    chain_a = client.get("/api/evidence/discharge/1/chain").json()
    chain_b = client.get("/api/evidence/discharge/2/chain").json()
    assert chain_a["receipts"] == []
    assert chain_b["receipts"] == []
    own = _request("郑代表", grant_new, 1, id_no="ID-甲-新")
    ok = _action("evidence_request", own["id"], "受理取证")
    assert ok["ok"], ok["message"]


# ── 场景 4：一份授权只能看计重/损毁，范围外拒绝 ──────────────────────
def test_scope_beyond_weight_and_damage_rejected():
    grant = _grant("武汉钢铁集团", 1, "周代表", "ID-甲-旧", scope="计重")
    outside = _request("周代表", grant, 1, evidence_type="损毁", id_no="ID-甲-旧")
    denied = _action("evidence_request", outside["id"], "受理取证")
    assert not denied["ok"]
    assert "未授予" in denied["message"]

    inside = _request("周代表", grant, 1, evidence_type="计重", id_no="ID-甲-旧")
    accepted = _action("evidence_request", inside["id"], "受理取证")
    assert accepted["ok"], accepted["message"]
    evidence = accepted["data"]["evidence"]
    assert "计重" in evidence and "损毁" not in evidence
    # 取证内容只包含本批卸货单，不夹带同航次乙的批次
    assert evidence["卸货单号"] == "DISC-0001"
    assert evidence["cargo_manifest_id"] == 1


# ── 场景 5：代表身份不符也拒绝 ───────────────────────────────────────
def test_wrong_representative_rejected():
    grant = _grant("武汉钢铁集团", 1, "郑代表", "ID-甲-新")
    fake = _request("周代表", grant, 1, id_no="ID-甲-旧")
    denied = _action("evidence_request", fake["id"], "受理取证")
    assert not denied["ok"]
    assert "不一致" in denied["message"]


# ── 场景 6：签发新授权自动收回同批旧授权，但不碰乙 ───────────────────
def test_signing_new_grant_revokes_only_same_batch():
    grant_a_old = _grant("武汉钢铁集团", 1, "周代表", "ID-甲-旧")
    grant_b = _grant("武汉焦化厂", 2, "吴代表", "ID-乙-01")
    grant_a_new = _grant("武汉钢铁集团", 1, "郑代表", "ID-甲-新")

    check_a_old = client.get(f"/api/evidence/grant/{grant_a_old['id']}/check").json()
    check_a_new = client.get(f"/api/evidence/grant/{grant_a_new['id']}/check").json()
    check_b = client.get(f"/api/evidence/grant/{grant_b['id']}/check").json()
    assert not check_a_old["valid"]
    assert check_a_new["valid"]
    assert check_b["valid"]


# ── 场景 7：货损记录提交损毁证明前先用授权书关联卸货单 ────────────────
def test_cargo_damage_proof_requires_matching_grant():
    grant = _grant("武汉钢铁集团", 1, "周代表", "ID-甲-旧")

    # 授权对不上本货损的运单（货损 2 属于运单 3/航次 2）：拒绝
    wrong = _action("cargo_damage", 2, "提交损毁证明", {"grant_id": grant["id"]})
    assert not wrong["ok"]
    assert "拒绝越权" in wrong["message"]
    assert client.get("/api/cargo_damage/2").json()["status"] == "待确认"

    # 匹配本批（货损 1 属于运单 1/航次 1）：通过并固化关联
    ok = _action("cargo_damage", 1, "提交损毁证明", {"授权书编号": grant["登记编号"]})
    assert ok["ok"], ok["message"]
    damage = client.get("/api/cargo_damage/1").json()
    assert damage["关联授权书"] == grant["登记编号"]
    assert damage["关联卸货单"] == "DISC-0001"
    assert damage["损毁证明"]["授权快照"]["代表姓名"] == "周代表"

    # 授权收回后，证明里的授权信息仍在
    _action("evidence_grant", grant["id"], "收回授权")
    still = client.get("/api/cargo_damage/1").json()
    assert still["损毁证明"]["授权书编号"] == grant["登记编号"]


# ── 场景 8：货损提交证明必须提供授权书 ───────────────────────────────
def test_cargo_damage_proof_without_grant_rejected():
    result = _action("cargo_damage", 1, "提交损毁证明", {})
    assert not result["ok"]
    assert "授权书" in result["message"]


# ── 场景 9：授权登记必须先核对卸货单和收货单位 ───────────────────────
def test_grant_registration_validates_discharge():
    resp = client.post("/api/evidence_grant", json={"values": {
        "收货单位": "武汉焦化厂",
        "卸货单号": "DISC-0001",
        "代表姓名": "冒名代表",
        "代表证件": "ID-X",
    }})
    assert resp.status_code == 409
    assert "不一致" in resp.json()["detail"]

    resp = client.post("/api/evidence_grant", json={"values": {
        "收货单位": "武汉钢铁集团",
        "卸货单号": "DISC-9999",
        "代表姓名": "周代表",
    }})
    assert resp.status_code == 404


# ── 场景 10：题面里的同船两批 / 甲换代表完整剧本 ─────────────────────
def test_full_scenario_two_batches_and_rep_handover():
    """同船放甲、乙各一张交接单；甲在途换代表。

    依次验证：甲旧代表继续办理被拒、甲新代表取证成功、甲申请乙的数据被拒，
    最后核对已经取出的凭证记录（凭证 → 授权 → 卸货单，且授权收回不影响追溯）。
    """
    # 乙先拿到自己的授权；甲旧授权先办出一份凭证。
    grant_b = _grant("武汉焦化厂", 2, "吴代表", "ID-乙-01")
    grant_a_old = _grant("武汉钢铁集团", 1, "周代表", "ID-甲-旧")
    old_first = _action(
        "evidence_request", _request("周代表", grant_a_old, 1, id_no="ID-甲-旧")["id"],
        "受理取证")
    assert old_first["ok"]
    old_receipt_id = old_first["data"]["receipt"]["id"]
    old_receipt_code = old_first["data"]["receipt"]["登记编号"]

    # 甲换代表：新授权签发，旧授权随之收回；乙的授权不受影响。
    grant_a_new = _grant("武汉钢铁集团", 1, "郑代表", "ID-甲-新")
    assert not client.get(f"/api/evidence/grant/{grant_a_old['id']}/check").json()["valid"]
    assert client.get(f"/api/evidence/grant/{grant_a_new['id']}/check").json()["valid"]
    assert client.get(f"/api/evidence/grant/{grant_b['id']}/check").json()["valid"]

    # 1) 甲旧代表继续办理：拒绝，但保留发生交接时的授权结果和已出凭证。
    old_late = _action(
        "evidence_request", _request("周代表", grant_a_old, 1, id_no="ID-甲-旧")["id"],
        "受理取证")
    assert not old_late["ok"]
    # 测试中的签发时间取当前时间、早于种子数据里的 2026-11-10 交接时间，故为补签。
    assert old_late["data"]["交接时授权结果"]["交接时授权状态"] == "交接后补签"
    assert old_receipt_code in [r["登记编号"] for r in old_late["data"]["receipts"]]

    # 2) 甲新代表就同一份证据再次取证：成功，形成前后衔接的第二份凭证。
    new_ok = _action(
        "evidence_request", _request("郑代表", grant_a_new, 1, id_no="ID-甲-新")["id"],
        "受理取证")
    assert new_ok["ok"], new_ok["message"]
    new_receipt_code = new_ok["data"]["receipt"]["登记编号"]
    assert new_receipt_code != old_receipt_code

    # 3) 甲申请乙的数据：拒绝越权查询，且不产生凭证。
    cross = _action(
        "evidence_request", _request("郑代表", grant_a_new, 2, id_no="ID-甲-新")["id"],
        "受理取证")
    assert not cross["ok"]
    assert "越权" in cross["message"]

    # 4) 核对已经取出的凭证记录。
    chain = client.get("/api/evidence/discharge/1/chain").json()
    assert [r["登记编号"] for r in chain["receipts"]] == [old_receipt_code, new_receipt_code]
    assert [g["代表姓名"] for g in chain["grants"]] == ["周代表", "郑代表"]

    old_trace = client.get(f"/api/evidence/receipt/{old_receipt_id}/trace").json()
    assert old_trace["authorization_used"] == {
        "授权书编号": grant_a_old["登记编号"],
        "代表姓名": "周代表",
        "授权范围": "计重、损毁",
        "授权状态": "已生效",       # 出具凭证时的状态，固化不可改
        "当前授权状态": "已收回",   # 授权后来被收回，凭证本身仍可追
    }
    assert set(old_trace["receipt"]["取证内容"]["计重"]) >= {"实卸重量", "重量差额"}
    assert old_trace["discharge"]["登记编号"] == "DISC-0001"

    # 乙的批次只有自己的凭证，没有混入甲的数据。
    chain_b = client.get("/api/evidence/discharge/2/chain").json()
    assert chain_b["receipts"] == []
