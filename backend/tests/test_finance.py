"""财务利润：签收才算收入；卖出去的货按单位成本算原料成本；人工、运输、日常开销；一次性投入单独列。"""
import uuid
from datetime import date


def K():
    return str(uuid.uuid4())


T = date.today().isoformat()
START = date.today().replace(day=1).isoformat()


def P(client, h):
    r = client.get(f"/api/finance/profit?start={START}&end={T}", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def ex(p, k):
    return next(x["amount"] for x in p["expenses"] if x["key"] == k)


def test_FIN01_profit_end_to_end(client, login):
    boss, ops, buyer, staff = login("boss"), login("ops"), login("buyer"), login("staff1")
    assert client.get(f"/api/finance/profit?start={START}&end={T}", headers=staff).status_code == 403
    assert client.get(f"/api/finance/profit?start={START}&end={T}", headers=buyer).status_code == 403
    p0 = P(client, boss)
    m = client.get("/api/inv/master", headers=ops).json()
    wh = next(w["id"] for w in m["warehouses"] if w["code"] == "WH597")
    mk = lambda **b: client.post("/api/inv/skus", json=b, headers=ops).json()["id"]  # noqa: E731
    raw = mk(name="FIN 梅头肉", category="肉类", base_unit="磅")
    fg = mk(name="FIN 咕咾肉丁", category="肉类", base_unit="磅")
    spice = mk(name="FIN 花椒", category="调料", base_unit="袋")
    bun = mk(name="FIN 奶黄包", category="冻货", base_unit="箱")
    # 采购（进库存，不是当期费用）：梅头肉 325 磅 × $2 + 运费 $20；花椒 10 袋 × $5
    client.post("/api/purchasing/pos/quick", json={"supplier": "FIN 肉联", "category": "cogs_meat", "purchase_date": T, "freight": 20,
                                                   "lines": [{"sku_id": raw, "qty": 325, "unit_price": 2, "lot_code": "FIN-R"}]}, headers=buyer)
    client.post("/api/purchasing/pos/quick", json={"supplier": "FIN 调料行", "category": "cogs_seasoning", "purchase_date": T,
                                                   "lines": [{"sku_id": spice, "qty": 10, "unit_price": 5, "lot_code": "FIN-S"}]}, headers=buyer)
    # 转运来的奶黄包：不记成本
    client.post("/api/inv/receive", json={"idempotency_key": K(), "sku_id": bun, "warehouse_id": wh, "qty": 10, "lot_code": "FIN-B"}, headers=ops)
    p1 = P(client, boss)
    assert p1["revenue"] == p0["revenue"] and p1["cogs"] == p0["cogs"]                         # 买货不算成本
    assert round(p1["purchases_into_stock"] - p0["purchases_into_stock"], 2) == 700
    assert round(ex(p1, "purchase_fees") - ex(p0, "purchase_fees"), 2) == 20
    # 生产：325 磅原料 → 300 磅肉丁（损耗 25 磅算进成本：650 / 300）
    lot = next(l["id"] for l in client.get("/api/inv/master", headers=ops).json()["lots"] if l["sku_id"] == raw and l["lot_code"] == "FIN-R")
    r = client.post("/api/production/runs", json={"idempotency_key": K(), "output_sku_id": fg, "lot_code": "FIN-FG", "inputs": [{"lot_id": lot, "sku_id": raw}],
                                                  "box_weights": [50] * 6, "release": True}, headers=login("admin"))  # 完工即放行
    assert r.status_code == 200, r.text
    boxes = [b["id"] for b in r.json()["boxes"]]
    # 客户订单：发货 → 签收（花椒拒收 1 袋）
    tnt = next(c for c in client.get("/api/orders/customers", headers=ops).json() if c["code"] == "TNT")
    so = client.post("/api/orders", json={"customer_id": tnt["id"], "site_id": tnt["sites"][0]["id"], "po_no": "FIN-PO-1", "required_date": T,
                                          "lines": [{"description": "Pork Diced", "unit": "lb", "qty": 300, "price": 3.68, "sku_id": fg},
                                                    {"description": "Sichuan Pepper", "unit": "袋", "qty": 4, "price": 9, "sku_id": spice},
                                                    {"description": "Custard Bun", "unit": "箱", "qty": 2, "price": 30, "sku_id": bun}]}, headers=ops).json()
    o = client.get(f"/api/orders/{so['id']}", headers=ops).json()
    L = {x["sku_id"]: x["id"] for x in o["lines"]}
    sh = client.post(f"/api/orders/{so['id']}/ship", json={"idempotency_key": K(), "lines": [{"line_id": L[fg], "box_ids": boxes}, {"line_id": L[spice], "qty": 4},
                                                                                             {"line_id": L[bun], "qty": 2}]}, headers=ops)
    assert sh.status_code == 200, sh.text
    sid = client.get(f"/api/orders/{so['id']}", headers=ops).json()["shipments"][0]["id"]
    p2 = P(client, boss)
    assert p2["revenue"] == p1["revenue"]                                                       # 发了没签收：不算收入
    assert any(x["id"] == sid and x["amount"] == 1200 for x in p2["shipped_unsigned"]["items"])
    d = client.post(f"/api/orders/shipments/{sid}/deliver", json={"exception_reason": "测试", "rejected": [{"line_id": L[spice], "qty": 1, "reason": "破袋"}]}, headers=ops)
    assert d.status_code == 200, d.text
    p3 = P(client, boss)
    assert round(p3["revenue"] - p1["revenue"], 2) == 1104 + 27                                 # 597 自营：300×3.68 + 3×9（奶黄包是冻货 → 转运代销）
    assert round(p3["transit"]["revenue"] - p1["transit"]["revenue"], 2) == 60
    assert round(p3["cogs"] - p1["cogs"], 2) == 650 + 15                                        # 肉丁 650（含损耗）+ 花椒 3×5；奶黄包 0
    pr = {x["sku"]: x for x in p3["products"] + p3["transit"]["products"]}
    assert pr["FIN 奶黄包"]["segment"] == "transit" and not any(x["sku"] == "FIN 奶黄包" for x in p3["products"])
    assert pr["FIN 咕咾肉丁"]["profit"] == 454 and pr["FIN 咕咾肉丁"]["basis"] == "production" and pr["FIN 咕咾肉丁"]["unit_cost"] == round(650 / 300, 4)
    assert pr["FIN 花椒"]["qty"] == 3 and pr["FIN 花椒"]["profit"] == 12 and pr["FIN 花椒"]["basis"] == "purchase"
    assert pr["FIN 奶黄包"]["cost"] == 0 and pr["FIN 奶黄包"]["basis"] == "none"
    assert p3["transit"]["no_cost_revenue"] >= 60                                             # 没有进价的收入单独提醒
    # 参考成本（例外：想给转运货 / 期初库存估个价）
    assert client.patch(f"/api/finance/skus/{bun}/std-cost", json={"std_cost": 12}, headers=ops).status_code == 403
    assert client.patch(f"/api/finance/skus/{bun}/std-cost", json={"std_cost": 12}, headers=boss).json()["std_cost"] == 12
    b2 = next(x for x in P(client, boss)["transit"]["products"] if x["sku"] == "FIN 奶黄包")
    assert b2["basis"] == "manual" and b2["cost"] == 24
    client.patch(f"/api/finance/skus/{spice}/std-cost", json={"std_cost": 99}, headers=boss)       # 有采购记录的不用参考成本
    assert next(x for x in P(client, boss)["products"] if x["sku"] == "FIN 花椒")["unit_cost"] == 5
    client.patch(f"/api/finance/skus/{bun}/std-cost", json={"std_cost": None}, headers=boss)
    assert not any(x["id"] == sid for x in p3["shipped_unsigned"]["items"])
    # 毛利提醒线：设成 42% → 肉丁（41.1%）提示考虑调价
    assert client.put("/api/finance/settings", json={"margin_alert_pct": 42}, headers=boss).status_code == 200
    pr = {x["sku"]: x for x in P(client, boss)["products"]}
    assert pr["FIN 咕咾肉丁"]["review_price"] and not pr["FIN 花椒"]["review_price"]
    client.put("/api/finance/settings", json={"margin_alert_pct": 15}, headers=boss)
    # 费用：运费单、日常开销（切丁机 = 一次性投入，手套 = 生产材料）、人工
    client.post("/api/purchasing/pos/quick", json={"supplier": "FIN 冷链", "category": "transportation", "purchase_date": T,
                                                   "lines": [{"item_name": "送货", "qty": 1, "unit_price": 150}]}, headers=buyer)
    client.post("/api/purchasing/pos/quick", json={"supplier": "FIN 五金", "category": "daily_expense", "purchase_date": T,
                                                   "lines": [{"item_name": "FIN 切丁机", "qty": 1, "unit_price": 900, "asset_type": "机器"},
                                                             {"item_name": "FIN 手套", "qty": 2, "unit_price": 15, "asset_type": "生产材料"}]}, headers=buyer)
    w = client.post("/api/labor/workers", json={"name": "FIN 工人", "hourly_rate": 20}, headers=ops).json()
    client.post("/api/labor/entries", json={"worker_id": w["id"], "day": T, "clock_in": "07:00", "clock_out": "15:30"}, headers=ops)
    p4 = P(client, boss)
    assert round(ex(p4, "transportation") - ex(p3, "transportation"), 2) == 150
    assert round(ex(p4, "supplies") - ex(p3, "supplies"), 2) == 30
    assert round(ex(p4, "labor") - ex(p3, "labor"), 2) == 160
    assert round(p4["capital_total"] - p3["capital_total"], 2) == 900 and any(x["item"] == "FIN 切丁机" for x in p4["capital_items"])
    assert round(p4["operating_profit"] - p3["operating_profit"], 2) == -340                    # 一次性投入不进经营利润
    assert round(p4["profit_after_capital"] - p3["profit_after_capital"], 2) == -1240
    assert p4["operating_profit"] == round(p4["gross_profit"] - p4["opex"], 2)
    # 趋势
    tr = client.get("/api/finance/trend?months=3", headers=boss).json()
    assert len(tr) == 3 and tr[-1]["month"] == T[:7] and tr[-1]["revenue"] == p4["revenue"]


def test_FIN02_mcp_profit(client, login):
    from test_agent import call, connect, enable
    enable(client, login, "boss")
    _, tok = connect(client, "boss")
    d = call(client, tok, "get_profit", {"start": START, "end": T})["structuredContent"]
    assert "operating_profit" in d and any(p["sku"] == "FIN 咕咾肉丁" for p in d["products"])


def test_FIN03_segment_override_and_transit_moves(client, login):
    """叉烧针是干货但属于 597 自营：商品上改业务线；Vatee 拿走 / 国内干柜运来的数量列在转运代销里。"""
    boss, ops = login("boss"), login("ops")
    m = client.get("/api/inv/master", headers=ops).json()
    W = {w["code"]: w["id"] for w in m["warehouses"]}
    assert {"CN-CONTAINER", "VATEE-SEA", "VATEE-SJ"} <= set(W)
    needle = client.post("/api/inv/skus", json={"name": "FIN 叉烧针", "category": "干货", "base_unit": "盒"}, headers=ops).json()["id"]
    snoopy = client.post("/api/inv/skus", json={"name": "FIN 史努比奶茶瓶", "category": "干货", "base_unit": "箱"}, headers=ops).json()["id"]
    s = next(x for x in client.get("/api/inv/master", headers=ops).json()["skus"] if x["id"] == needle)
    assert s["segment"] == "transit"                                                            # 干货默认转运代销
    assert client.patch(f"/api/inv/skus/{needle}", json={"segment": "乱填"}, headers=ops).status_code == 400
    assert client.patch(f"/api/inv/skus/{needle}", json={"segment": "597"}, headers=ops).json()["segment"] == "597"
    # 国内干柜：奶茶瓶 50 箱 + 一台机器（不进库存，记到场地与物资）
    t = client.post("/api/inv/transfers", json={"from_wh": W["CN-CONTAINER"], "to_wh": W["WH597"], "shipped_now": True, "note": "柜号 FIN-CNTR",
                                                "lines": [{"sku_id": snoopy, "qty": 50, "lot_code": "FIN-CN1"}],
                                                "assets": [{"name": "FIN 真空包装机", "qty": 1, "value": 1200}, {"name": "FIN 不锈钢货架", "qty": 4}]}, headers=ops)
    assert t.status_code == 200, t.text
    tr = t.json()
    assert tr["inbound"] and [a["asset_type"] for a in tr["assets"]] == ["机器", "设备"]
    a = {r["item_name"]: r for r in client.get("/api/purchasing/assets?q=FIN", headers=login("buyer")).json()["rows"]}
    assert a["FIN 真空包装机"]["source"] == "transfer" and a["FIN 真空包装机"]["amount"] == 1200 and a["FIN 不锈钢货架"]["amount"] == 0
    r = client.patch(f"/api/inv/transfers/{tr['id']}/assets/1", json={"asset_type": "场地建设", "asset_note": "冷库"}, headers=ops).json()
    assert r["asset_type"] == "场地建设"
    lid = tr["lines"][0]["id"]
    client.post(f"/api/inv/transfers/{tr['id']}/receive", json={"idempotency_key": K(), "lines": [{"line_id": lid, "qty_received": 50}]}, headers=ops)
    # Vatee 西雅图拿走 10 箱：从 597 扣掉就算转出完成（对方不在本系统，不记在途）
    lot = next(l["id"] for l in client.get("/api/inv/master", headers=ops).json()["lots"] if l["sku_id"] == snoopy)
    o = client.post("/api/inv/transfers", json={"from_wh": W["WH597"], "to_wh": W["VATEE-SEA"], "shipped_now": True,
                                                "lines": [{"sku_id": snoopy, "lot_id": lot, "qty": 10}]}, headers=ops).json()
    assert o["outbound"] and o["status"] == "received"
    rows = [x for x in client.get("/api/inv/stock", headers=ops).json()["rows"] if x["sku_id"] == snoopy]
    assert sum(x["on_hand"] for x in rows) == 40 and sum(x["in_transit"] for x in rows) == 0
    assert client.post("/api/inv/transfers", json={"from_wh": W["VATEE-SEA"], "to_wh": W["CN-CONTAINER"], "lines": [{"sku_id": snoopy, "qty": 1}]},
                       headers=ops).status_code == 400                                          # 两边都不管账
    p = P(client, boss)
    mv = {x["partner"]: x for x in p["transit"]["moves"]}
    assert any(i["sku"] == "FIN 史努比奶茶瓶" and i["qty"] == 50 for i in mv["国内干柜"]["in"]) and mv["国内干柜"]["assets"] == 2
    assert any(i["sku"] == "FIN 史努比奶茶瓶" and i["qty"] == 10 for i in mv["Vatee 西雅图"]["out"])
