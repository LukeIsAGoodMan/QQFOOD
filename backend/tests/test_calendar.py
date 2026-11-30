"""日历：送货 → 排生产 → 提前订货；到货、付款也在日历上。"""
import uuid
from datetime import date, timedelta


def K():
    return str(uuid.uuid4())


def day(n=0):
    return (date.today() + timedelta(days=n)).isoformat()


def cal(client, h, start=None, end=None):
    r = client.get(f"/api/calendar?start={start or day(-1)}&end={end or day(20)}", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def evs(c, typ, **match):
    return [e for e in c["events"] if e["type"] == typ and all(e.get(k) == v for k, v in match.items())]


def test_CAL01_delivery_schedule_buy_arrival(client, login):
    ops, staff, buyer = login("ops"), login("staff1"), login("buyer")
    m = client.get("/api/inv/master", headers=ops).json()
    wh = next(w["id"] for w in m["warehouses"] if w["code"] == "WH597")
    mk = lambda **b: client.post("/api/inv/skus", json=b, headers=ops).json()["id"]  # noqa: E731
    raw = mk(name="CAL 鸡腿肉", category="肉类", base_unit="磅", purchase_pack=40)
    fg = mk(name="CAL 鸡丁", category="肉类", base_unit="磅", ship_pack=50)
    soup = mk(name="CAL 汤料", category="调料", base_unit="箱")
    assert client.put(f"/api/production/recipes/{fg}", json={"lines": [{"sku_id": raw, "yield_pct": 95}]}, headers=ops).status_code == 200
    client.post("/api/inv/receive", json={"idempotency_key": K(), "sku_id": soup, "warehouse_id": wh, "qty": 2, "lot_code": "CAL-S"}, headers=ops)
    tnt = next(c for c in client.get("/api/orders/customers", headers=ops).json() if c["code"] == "TNT")
    so = client.post("/api/orders", json={"customer_id": tnt["id"], "site_id": tnt["sites"][0]["id"], "po_no": "CAL-PO-1", "required_date": day(5),
                                          "lines": [{"description": "Chicken Diced", "unit": "lb", "qty": 300, "price": 3.6, "sku_id": fg},
                                                    {"description": "Soup Base", "unit": "箱", "qty": 10, "price": 20, "sku_id": soup}]}, headers=ops).json()
    c = cal(client, ops)
    d = evs(c, "delivery", id=so["id"])[0]
    assert d["date"] == day(5) and d["owing"] and [x["remaining"] for x in d["lines"]] == [300, 10]
    assert d["unscheduled"] == [{"sku_id": fg, "sku": "CAL 鸡丁", "unit": "磅", "qty": 300}]       # 有配方 → 待排生产
    b = evs(c, "buy", sku_id=soup)[0]                                                                  # 直接转卖的货 → 订货（扣掉现有 2 箱）
    assert b["short"] == 8 and b["need_date"] == day(5) and b["order_by"] == day(3) and not b["late"]
    assert not evs(c, "buy", sku_id=raw)                                                               # 还没排生产，不算原料
    # 权限：员工不能排生产
    assert client.post("/api/calendar/schedules/from-order", json={"order_id": so["id"]}, headers=staff).status_code == 403
    # 一键按订单排生产：送货前 1 天
    r = client.post("/api/calendar/schedules/from-order", json={"order_id": so["id"]}, headers=ops).json()["created"]
    assert len(r) == 1 and r[0]["day"] == day(4) and r[0]["qty"] == 300 and r[0]["sku_id"] == fg
    assert client.post("/api/calendar/schedules/from-order", json={"order_id": so["id"]}, headers=ops).status_code == 409  # 不重复排
    c = cal(client, ops)
    assert evs(c, "delivery", id=so["id"])[0]["unscheduled"] == []
    p = evs(c, "production", sku_id=fg)[0]
    assert p["date"] == day(4) and p["boxes"] == 6 and p["inputs"][0]["need"] == round(300 / 0.95, 2) and p["po_no"] == "CAL-PO-1"
    b = evs(c, "buy", sku_id=raw)[0]                                                                   # 原料：300/0.95 → 8 箱 × 40
    assert b["need_date"] == day(4) and b["order_by"] == day(2) and b["suggest_cases"] == 8 and b["suggest_qty"] == 320
    # 商品订货提前天数改成 3 天
    assert client.patch(f"/api/calendar/skus/{raw}/lead-days", json={"lead_days": 3}, headers=staff).status_code == 403
    assert client.patch(f"/api/calendar/skus/{raw}/lead-days", json={"lead_days": 3}, headers=buyer).json()["lead_days"] == 3
    assert evs(cal(client, ops), "buy", sku_id=raw)[0]["order_by"] == day(1)
    # 汤料要 10 天才能到 → 已经晚了，标「已晚」，日期放在今天
    client.patch(f"/api/calendar/skus/{soup}/lead-days", json={"lead_days": 10}, headers=buyer)
    c = cal(client, ops)
    late = evs(c, "buy", sku_id=soup)[0]
    assert late["late"] and late["order_by"] == day(0) and any(x["sku_id"] == soup for x in c["alerts"]["late_buys"])
    # 下了原料采购单（后天到）→ 订货提醒消失，日历上出现到货
    po = client.post("/api/purchasing/pos", json={"supplier": "CAL 肉联", "category": "cogs_meat", "expected_date": day(2),
                                                  "lines": [{"sku_id": raw, "qty_ordered": 320, "unit_price": 0}]}, headers=buyer).json()
    client.post(f"/api/purchasing/pos/{po['id']}/submit", headers=buyer)
    client.post(f"/api/purchasing/pos/{po['id']}/order", headers=buyer)
    c = cal(client, ops)
    assert not evs(c, "buy", sku_id=raw)
    a = evs(c, "arrival", id=po["id"])[0]
    assert a["date"] == day(2) and a["lines"][0]["open"] == 320
    # 到货晚于生产日 → 又要提醒
    pod = client.get(f"/api/purchasing/pos/{po['id']}", headers=buyer).json()
    client.patch(f"/api/purchasing/pos/{po['id']}", json={"version": pod["version"], "expected_date": day(6)}, headers=buyer)
    assert evs(cal(client, ops), "buy", sku_id=raw)
    client.patch(f"/api/purchasing/pos/{po['id']}", json={"version": pod["version"] + 1, "expected_date": day(2)}, headers=buyer)
    # 改排产：挪到第 3 天、数量 280；取消后送货又显示待排
    ps = p["id"]
    r = client.patch(f"/api/calendar/schedules/{ps}", json={"version": p["version"], "day": day(3), "qty": 280}, headers=ops).json()
    assert r["day"] == day(3) and r["qty"] == 280
    assert client.patch(f"/api/calendar/schedules/{ps}", json={"version": p["version"], "qty": 1}, headers=ops).status_code == 409  # 版本过期
    assert evs(cal(client, ops), "delivery", id=so["id"])[0]["unscheduled"][0]["qty"] == 20
    client.patch(f"/api/calendar/schedules/{ps}", json={"version": r["version"], "status": "cancelled"}, headers=ops)
    assert evs(cal(client, ops), "delivery", id=so["id"])[0]["unscheduled"][0]["qty"] == 300
    # 实际生产（切配生产里记）→ 对应排产自动标已完成
    s2 = client.post("/api/calendar/schedules", json={"day": day(3), "sku_id": fg, "qty": 300, "order_id": so["id"]}, headers=ops).json()
    client.post("/api/inv/receive", json={"idempotency_key": K(), "sku_id": raw, "warehouse_id": wh, "qty": 320, "lot_code": "CAL-R"}, headers=ops)
    lot = next(l["id"] for l in client.get("/api/inv/master", headers=ops).json()["lots"] if l["sku_id"] == raw and l["lot_code"] == "CAL-R")
    run = client.post("/api/production/runs", json={"idempotency_key": K(), "output_sku_id": fg, "lot_code": "CAL-FG1", "order_id": so["id"],
                                                    "inputs": [{"lot_id": lot, "sku_id": raw}], "box_weights": [50] * 6}, headers=ops)
    assert run.status_code == 200, run.text
    c = cal(client, ops)
    done = evs(c, "production", id=s2["id"])[0]
    assert done["status"] == "done" and done["batch_id"] == run.json()["run"]["id"]
    assert evs(c, "delivery", id=so["id"])[0]["unscheduled"] == []                                       # 成品库存已有 300
    # 范围限制
    assert client.get(f"/api/calendar?start={day(0)}&end={day(120)}", headers=ops).status_code == 400


def test_CAL02_payments_only_for_purchasing_and_settings(client, login):
    buyer, staff, ops = login("buyer"), login("staff1"), login("ops")
    r = client.post("/api/purchasing/pos/quick", json={"supplier": "CAL 菜商", "category": "cogs_vege", "paid": False, "terms_days": 7, "purchase_date": day(0),
                                                       "lines": [{"item_name": "杂费", "qty": 1, "unit_price": 50}]}, headers=buyer).json()
    assert evs(cal(client, buyer), "payment", id=r["id"])[0]["date"] == day(7)
    assert not evs(cal(client, staff), "payment")                                                      # 员工看不到付款
    assert client.put("/api/calendar/settings", json={"lead_days": 99}, headers=ops).status_code == 400
    assert client.put("/api/calendar/settings", json={"lead_days": 4, "make_days_before": 2}, headers=ops).json() == {"lead_days": 4, "make_days_before": 2}
    assert cal(client, ops)["settings"]["make_days_before"] == 2
    client.put("/api/calendar/settings", json={"lead_days": 2, "make_days_before": 1}, headers=ops)


def test_CAL03_mcp_calendar(client, login):
    from test_agent import call, connect, enable
    enable(client, login, "ops")
    _, tok = connect(client, "ops")
    d = call(client, tok, "get_calendar", {"start": day(-1), "end": day(20), "types": "delivery,production"})["structuredContent"]
    assert d["count"] and {e["type"] for e in d["events"]} <= {"delivery", "production"} and "/calendar" in d["url"]
