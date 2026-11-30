"""采购小票：拍照发给 ChatGPT → 手机确认 → 按类拆成采购单（成本类入库、日常开销记物资）；调料一个商品一份库存。"""
from conftest import png
from test_agent import call, connect, enable


def M(client, h, inactive=False):
    return client.get(f"/api/inv/master{'?include_inactive=1' if inactive else ''}", headers=h).json()


def onhand(client, h, sid):
    return round(sum(r["on_hand"] for r in client.get("/api/inv/stock", headers=h).json()["rows"] if r["sku_id"] == sid), 3)


RECEIPT = {"supplier": "Costco", "purchase_date": "2026-11-12", "receipt_no": "C-88123", "tax": 1.5, "total": 61.5, "payment_method": "公司卡"}


def test_RCP01_receipt_to_purchase_and_stock(client, login):
    """一张小票：调料进库存（一个商品一份库存）、手套记日常开销（物资），不认识的标费用 → 按类拆成两张采购单，票据原件跟到每一张。"""
    ops = login("ops")
    enable(client, login, "ops")
    _, tok = connect(client, "ops")
    sp = client.post("/api/inv/skus", json={"name": "五香粉", "category": "干货", "base_unit": "袋", "tnt_item_no": "530001"}, headers=ops).json()
    s = next(x for x in M(client, ops)["skus"] if x["id"] == sp["id"])
    assert s["category"] == "调料" and s["usage"] == ""                                # 旧写法 干货 → 调料；不再预设用途
    res = call(client, tok, "propose_purchase_receipt", {"meta": RECEIPT, "source_summary": "11/12 Costco 小票", "proof_note": "小票照片已让用户上传", "lines": [
        {"party_name": "FIVE SPICE PWD", "party_code": "88001", "qty": 10, "unit": "袋", "unit_price": 5, "amount": 50, "sku_code": s["code"], "self_qty": 4},
        {"party_name": "NITRILE GLOVES", "qty": 1, "amount": 10, "usage": "expense"},
        {"party_name": "KS MYSTERY", "qty": 2, "amount": 0}]})["structuredContent"]
    assert res["summary"] == {"stock": 1, "expense": 1, "unmapped": 1} and "/u/" in res["upload_url"]
    bid = res["confirm_url"].split("batch=")[1]
    rows = client.get(f"/api/batches/{bid}", headers=ops).json()["rows"]
    assert rows[0]["lot_code"] == "COSTCO-261112" and any("自动编" in m for m in rows[0]["messages"])
    assert rows[0]["changes"]["入库"][1] == "五香粉 10 袋" and rows[0]["category"] == "cogs_seasoning"  # self_qty 不再拆
    assert rows[1]["category"] == "daily_expense" and rows[1]["asset_type"] == "生产材料"           # 手套 → 物资
    # 小票照片先传到批次
    assert client.post(f"/api/upload-link/{res['upload_url'].split('/u/')[1]}", files={"file": ("costco.png", png(8812), "image/png")}).status_code == 200
    # 确认：不认识的那行标费用（办公用品）
    r = client.post(f"/api/batches/{bid}/apply", json={"selected": [0, 1, 2], "overrides": {"2": {"expense": True, "asset_type": "办公用品"}}}, headers=ops).json()
    assert r["status"] == "applied" and len(r["result"]["pos"]) == 2
    pos = {x["category"]: client.get(f"/api/purchasing/pos/{x['id']}", headers=ops).json() for x in r["result"]["pos"]}
    sea, exp = pos["cogs_seasoning"], pos["daily_expense"]
    assert sea["quick"] and sea["status"] == "received" and sea["purchase_date"] == "2026-11-12" and sea["payment_method"] == "company_card"
    assert sea["invoice_no"] == exp["invoice_no"] == "C-88123" and len(sea["lines"]) == 1 and len(exp["lines"]) == 2
    assert sea["tax"] + exp["tax"] == 1.5 and sea["invoice_amount"] + exp["invoice_amount"] == 61.5   # 税按金额分摊
    assert {l["asset_type"] for l in exp["lines"]} == {"生产材料", "办公用品"} and not any(l["inventory"] for l in exp["lines"])
    assert not any(x["name"] == "五香粉（自用）" for x in M(client, ops)["skus"])                   # 不再建「自用」双胞胎
    assert onhand(client, ops, s["id"]) == 10
    for po in (sea, exp):
        assert any(e["purpose"] == "小票" for e in client.get(f"/api/evidence?target_type=po&target_id={po['id']}", headers=ops).json())
    # 场地与物资台账里能看到手套和那一行
    a = client.get("/api/purchasing/assets", headers=ops).json()
    assert {x["item_name"] for x in a["rows"]} >= {"NITRILE GLOVES", "KS MYSTERY"}
    # 记住了 Costco 的叫法：下一张小票不给 sku_code 也认得
    res2 = call(client, tok, "propose_purchase_receipt", {"meta": {**RECEIPT, "receipt_no": "C-88200", "purchase_date": "2026-11-19", "total": 25, "tax": 0},
                                                          "source_summary": "11/19 Costco", "lines": [{"party_name": "FIVE SPICE PWD", "party_code": "88001", "qty": 5, "unit_price": 5, "amount": 25}]})["structuredContent"]
    assert res2["summary"] == {"stock": 1}


def test_RCP02_duplicates_totals_and_personal_payment(client, login):
    ops = login("ops")
    _, tok = connect(client, "ops")
    res = call(client, tok, "propose_purchase_receipt", {"meta": RECEIPT, "source_summary": "同一张小票又发了一次", "lines": [
        {"party_name": "FIVE SPICE PWD", "party_code": "88001", "qty": 10, "unit_price": 5, "amount": 50}]})["structuredContent"]
    assert res["possible_duplicates"]                                                  # 同一个小票号
    rows = client.get(f"/api/batches/{res['confirm_url'].split('batch=')[1]}", headers=ops).json()["rows"]
    assert rows[0]["suspect"] and any("金额对不上" in m for m in rows[0]["messages"])  # 50 + 1.5 ≠ 61.5
    res = call(client, tok, "propose_purchase_receipt", {"meta": {"supplier": "99 Ranch", "purchase_date": "2026-11-12", "total": 8, "payment_method": "个人垫付"},
                                                         "source_summary": "垫付", "lines": [{"party_name": "GINGER", "qty": 2, "unit": "lb", "amount": 8, "usage": "expense"}]})["structuredContent"]
    assert res["summary"] == {"error": 1} and "谁付的" in str(res["errors"])


def test_RCP03_convert_usage_retired_and_uncategorized_needs_choice(client, login):
    """转用途已停用（一个商品一份库存）；还没分类的商品在小票里要选记哪类成本，不选不记。"""
    ops = login("ops")
    _, tok = connect(client, "ops")
    s = next(x for x in M(client, ops)["skus"] if x["name"] == "五香粉")
    w = next(x["id"] for x in M(client, ops)["warehouses"] if x["code"] == "WH597")
    r = client.post(f"/api/inv/skus/{s['id']}/convert-usage", json={"warehouse_id": w, "qty": 1}, headers=ops)
    assert r.status_code == 410 and "一份库存" in r.json()["detail"]
    assert client.post("/api/inv/skus", json={"name": "纸箱", "category": "生产用品"}, headers=ops).status_code == 400  # 物资不进库存
    u = client.post("/api/inv/skus", json={"name": "神秘货 X", "base_unit": "袋"}, headers=ops).json()
    code = next(x["code"] for x in M(client, ops)["skus"] if x["id"] == u["id"])
    res = call(client, tok, "propose_purchase_receipt", {"meta": {**RECEIPT, "receipt_no": "C-99001", "total": 9, "tax": 0}, "source_summary": "x",
                                                         "lines": [{"party_name": "MYSTERY X", "qty": 3, "amount": 9, "sku_code": code}]})["structuredContent"]
    bid = res["confirm_url"].split("batch=")[1]
    row = client.get(f"/api/batches/{bid}", headers=ops).json()["rows"][0]
    assert row["action"] == "stock" and row["category"] is None and any("还没分类" in m for m in row["messages"])
    r = client.post(f"/api/batches/{bid}/apply", json={"selected": [0], "overrides": {"0": {"category": "cogs_vege"}}}, headers=ops).json()
    assert client.get(f"/api/purchasing/pos/{r['result']['po_id']}", headers=ops).json()["category"] == "cogs_vege"
