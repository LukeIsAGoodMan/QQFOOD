"""2026-11-29 重新设计：采购五类、库存只管成本类货品、场地与物资、账期 / 应付账款。"""
from datetime import date, timedelta

from app.db import SessionLocal
from app.models import AppSetting, PurchaseOrder, Sku
from app.seed import upgrade_redesign
from test_agent import call, connect, enable


def M(client, h):
    return client.get("/api/inv/master", headers=h).json()


def S(client, h):
    return {s["code"]: s["id"] for s in M(client, h)["skus"]}


def day(n=0):
    return (date.today() + timedelta(days=n)).isoformat()


def ordered_po(client, h, supplier, lines, category="cogs_meat", **extra):
    r = client.post("/api/purchasing/pos", json={"supplier": supplier, "category": category, "lines": lines, **extra}, headers=h)
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assert client.post(f"/api/purchasing/pos/{pid}/submit", headers=h).status_code == 200
    assert client.post(f"/api/purchasing/pos/{pid}/order", headers=h).status_code == 200
    return pid


def test_RD01_po_categories_and_line_rules(client, login):
    buyer = login("buyer")
    st = client.get("/api/purchasing/settings", headers=buyer).json()
    assert [c["key"] for c in st["categories"]] == ["cogs_meat", "cogs_vege", "cogs_seasoning", "transportation", "daily_expense"]
    assert [c["stock"] for c in st["categories"]] == [True, True, True, False, False]
    assert st["asset_types"] == ["场地建设", "设备", "生产材料", "机器", "办公用品"]
    sk = S(client, buyer)
    bad = client.post("/api/purchasing/pos", json={"supplier": "X", "category": "原料包材", "lines": [{"item_name": "a", "qty_ordered": 1}]}, headers=buyer)
    assert bad.status_code == 400  # 旧分类不再接受
    # 运输费 / 日常开销不能挂库存商品
    r = client.post("/api/purchasing/pos", json={"supplier": "X", "category": "transportation", "lines": [{"sku_id": sk["RM-BEEF"], "qty_ordered": 1}]}, headers=buyer)
    assert r.status_code == 400 and "不进库存" in r.json()["detail"]
    # 中文 / 英文写法都认；运费单
    r = client.post("/api/purchasing/pos", json={"supplier": "ABC Trucking", "category": "运费", "lines": [{"item_name": "11/20 冷链送货", "qty_ordered": 1, "unit_price": 180}]}, headers=buyer).json()
    po = client.get(f"/api/purchasing/pos/{r['id']}", headers=buyer).json()
    assert po["category"] == "transportation" and po["category_label"].startswith("运输费") and po["stock"] is False
    # 日常开销：物资类型校验、按品名猜
    assert client.post("/api/purchasing/pos", json={"supplier": "HD", "category": "daily_expense",
                                                    "lines": [{"item_name": "x", "qty_ordered": 1, "asset_type": "乱填"}]}, headers=buyer).status_code == 400
    r = client.post("/api/purchasing/pos", json={"supplier": "Home Depot", "category": "daily_expense", "lines": [
        {"item_name": "不锈钢工作台", "qty_ordered": 2, "unit_price": 150}, {"item_name": "油漆", "qty_ordered": 3, "unit_price": 20},
        {"item_name": "神秘工具", "qty_ordered": 1, "unit_price": 5}, {"item_name": "切丁机", "qty_ordered": 1, "unit_price": 900, "asset_type": "machine", "asset_note": "放在切配间"}]},
        headers=buyer).json()
    po = client.get(f"/api/purchasing/pos/{r['id']}", headers=buyer).json()
    assert [l["asset_type"] for l in po["lines"]] == ["设备", "场地建设", "", "机器"] and po["lines"][3]["asset_note"] == "放在切配间"
    # 成本类采购：一行肉一行菜也可以（同一家供应商），每行按商品分类记成本
    r = client.post("/api/purchasing/pos", json={"supplier": "Restaurant Depot", "category": "cogs_meat", "lines": [
        {"sku_id": sk["RM-BEEF"], "qty_ordered": 1, "unit_price": 50}, {"sku_id": sk["PK-TRAY"], "qty_ordered": 1, "unit_price": 10}]}, headers=buyer).json()
    po = client.get(f"/api/purchasing/pos/{r['id']}", headers=buyer).json()
    assert [l["cost_class"] for l in po["lines"]] == ["cogs_meat", "cogs_vege"]


def test_RD02_payment_terms_due_dates_and_payables(client, login):
    buyer, fin = login("buyer"), login("boss")
    sk = S(client, buyer)
    # 供应商默认账期 Net 30：新建采购单自动带上
    assert client.put("/api/purchasing/supplier-terms", json={"supplier": "RD 肉联厂", "days": 400}, headers=buyer).status_code == 400
    assert client.put("/api/purchasing/supplier-terms", json={"supplier": "RD 肉联厂", "days": 30}, headers=buyer).status_code == 200
    pid = ordered_po(client, buyer, "rd 肉联厂", [{"sku_id": sk["RM-BEEF"], "qty_ordered": 2, "unit_price": 100}])
    po = client.get(f"/api/purchasing/pos/{pid}", headers=buyer).json()
    assert po["terms_days"] == 30 and po["terms_label"] == "Net 30" and po["due_date"] is None and po["bucket"] == "waiting"
    # 登记发票（票据日期 40 天前）→ 应付日 = 票据日期 + 30 → 已逾期
    r = client.post(f"/api/purchasing/pos/{pid}/invoice", json={"invoice_no": "INV-1", "invoice_amount": 200, "invoice_date": day(-40)}, headers=buyer).json()
    assert r["due_date"] == day(-10) and r["bucket"] == "overdue" and r["days_left"] == -10 and "票据日期" in r["due_how"]
    # 人工指定应付日（和供应商谈了延期）；改账期不受“已下单不能改金额”限制
    po = client.get(f"/api/purchasing/pos/{pid}", headers=buyer).json()
    r = client.patch(f"/api/purchasing/pos/{pid}", json={"version": po["version"], "due_date": day(5)}, headers=buyer).json()
    assert r["due_date"] == day(5) and r["bucket"] == "this_week" and r["manual_due"]
    r = client.patch(f"/api/purchasing/pos/{pid}", json={"version": r["version"], "due_date": "", "terms_days": 60}, headers=buyer).json()
    assert r["due_date"] == day(20) and r["bucket"] == "later" and not r["manual_due"]
    # 现结（0 天）的小票：已付，不出现在待付
    q = client.post("/api/purchasing/pos/quick", json={"supplier": "99 Ranch", "category": "cogs_vege", "purchase_date": day(-1), "lines": [
        {"sku_id": sk["PK-TRAY"], "qty": 1, "unit_price": 8}]}, headers=buyer).json()
    qp = client.get(f"/api/purchasing/pos/{q['id']}", headers=buyer).json()
    assert qp["bucket"] == "paid" and qp["paid_on"] == day(-1)
    # 挂账的小票：Net 14，从购买日起算
    q2 = client.post("/api/purchasing/pos/quick", json={"supplier": "本地菜商", "category": "cogs_vege", "paid": False, "terms_days": 14, "purchase_date": day(-3),
                                                        "lines": [{"sku_id": sk["PK-TRAY"], "qty": 2, "unit_price": 9}]}, headers=buyer).json()
    assert client.get(f"/api/purchasing/pos/{q2['id']}", headers=buyer).json()["due_date"] == day(11)
    # 应付账款列表：逾期在前，金额按票据，已付的不列
    pay = client.get("/api/purchasing/payables", headers=fin).json()
    codes = [r["code"] for r in pay["rows"]]
    assert qp["code"] not in codes and po["code"] in codes
    row = next(r for r in pay["rows"] if r["code"] == po["code"])
    assert row["amount"] == 200 and row["bucket"] == "later"
    assert next(x for x in pay["summary"] if x["bucket"] == "later")["amount"] >= 200
    assert client.get("/api/purchasing/payables", headers=login("staff1")).status_code == 403
    # 登记付款：记付款日期，移出待付
    r = client.post(f"/api/purchasing/pos/{pid}/payment", json={"status": "paid_pending", "exception_reason": "支票已寄", "paid_on": day(-1)}, headers=buyer).json()
    assert r["paid_on"] == day(-1) and r["bucket"] == "paid"
    assert po["code"] not in [x["code"] for x in client.get("/api/purchasing/payables", headers=fin).json()["rows"]]


def test_RD03_site_assets_register(client, login):
    buyer, staff = login("buyer"), login("staff1")
    q = client.post("/api/purchasing/pos/quick", json={"supplier": "Costco 物资", "purchase_date": "2026-11-20", "lines": [
        {"item_name": "RD 推车", "qty": 2, "unit_price": 89}, {"item_name": "RD 打印纸", "qty": 1, "unit_price": 12},
        {"item_name": "RD 某某", "qty": 1, "unit_price": 3}]}, headers=buyer).json()
    a = client.get("/api/purchasing/assets?q=RD ", headers=buyer).json()
    by = {r["item_name"]: r for r in a["rows"]}
    assert by["RD 推车"]["asset_type"] == "设备" and by["RD 推车"]["amount"] == 178 and by["RD 推车"]["date"] == "2026-11-20"
    assert by["RD 打印纸"]["asset_type"] == "办公用品" and by["RD 某某"]["asset_type"] == ""
    assert {x["label"] for x in a["summary"]} >= {"设备", "办公用品", "待分类"}
    only = client.get("/api/purchasing/assets?type=设备&q=RD ", headers=buyer).json()["rows"]
    assert [r["item_name"] for r in only] == ["RD 推车"]
    lid = by["RD 某某"]["line_id"]
    assert client.patch(f"/api/purchasing/po-lines/{lid}/asset", json={"asset_type": "机器"}, headers=staff).status_code == 403
    assert client.patch(f"/api/purchasing/po-lines/{lid}/asset", json={"asset_type": "乱填"}, headers=buyer).status_code == 400
    r = client.patch(f"/api/purchasing/po-lines/{lid}/asset", json={"asset_type": "场地建设", "asset_note": "冷库门修理"}, headers=buyer).json()
    assert r == {"line_id": lid, "asset_type": "场地建设", "asset_note": "冷库门修理"}
    # 成本类采购行不记物资
    sk = S(client, buyer)
    c = client.post("/api/purchasing/pos/quick", json={"supplier": "x", "category": "cogs_meat", "lines": [{"sku_id": sk["RM-BEEF"], "qty": 1, "lot_code": "A"}]}, headers=buyer).json()
    cl = client.get(f"/api/purchasing/pos/{c['id']}", headers=buyer).json()["lines"][0]["id"]
    assert client.patch(f"/api/purchasing/po-lines/{cl}/asset", json={"asset_type": "设备"}, headers=buyer).status_code == 400
    assert not any(r["item_name"] == "示例 冷冻牛肉卷" for r in client.get("/api/purchasing/assets", headers=buyer).json()["rows"])


def test_RD04_migration_moves_old_data_once(client, login):
    db = SessionLocal()
    try:
        db.add(Sku(code="RD-OLD-BOX", name="旧 纸箱", category="生产用品", base_unit="箱"))
        db.add(Sku(code="RD-OLD-SAUCE", name="旧 辣椒酱", category="干货", base_unit="箱"))
        db.add(PurchaseOrder(code="PO-RD-OLD", supplier="旧", category="设备", created_by="x"))
        mk = db.get(AppSetting, "migration:redesign_v1")
        if mk:
            db.delete(mk)
        db.commit()
    finally:
        db.close()
    upgrade_redesign()
    db = SessionLocal()
    try:
        assert db.query(Sku).filter_by(code="RD-OLD-BOX").one().category == "未分类"
        assert db.query(Sku).filter_by(code="RD-OLD-SAUCE").one().category == "调料"
        assert db.query(PurchaseOrder).filter_by(code="PO-RD-OLD").one().category == "daily_expense"
        moved = db.get(AppSetting, "migration:redesign_v1").value
        assert moved["skus"]["RD-OLD-BOX"] == ["生产用品", "未分类"] and moved["pos"]["PO-RD-OLD"] == ["设备", "daily_expense"]
    finally:
        db.close()
    upgrade_redesign()  # 只跑一次
    ops = login("ops")
    pages = client.get("/api/pages", headers=ops).json()
    assert pages  # 页面照常


def test_RD05_mcp_payables_and_assets(client, login):
    enable(client, login, "boss")
    _, tok = connect(client, "boss")
    d = call(client, tok, "list_payables", {})["structuredContent"]
    assert {x["bucket"] for x in d["summary"]} == {"overdue", "this_week", "later", "waiting", "no_terms", "paid"}
    assert all("url" in r for r in d["payables"])
    a = call(client, tok, "list_site_assets", {"asset_type": "设备"})["structuredContent"]
    assert a["items"] and all(r["asset_type"] == "设备" for r in a["items"])
    pos = call(client, tok, "list_purchase_orders", {})["structuredContent"]["purchase_orders"]
    assert pos and "category_label" in pos[0] and "terms_label" in pos[0]
