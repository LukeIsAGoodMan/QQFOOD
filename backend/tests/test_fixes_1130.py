"""11/30 反馈：急单 / 手写 PO 提醒补正式 PO；数量差 10% 以内没关系、差得多提示补送；照片链接过期自动换新。"""
import uuid

from conftest import png


def K():
    return str(uuid.uuid4())


def setup(client, ops, name):
    m = client.get("/api/inv/master", headers=ops).json()
    wh = next(w["id"] for w in m["warehouses"] if w["code"] == "WH597")
    sid = client.post("/api/inv/skus", json={"name": name, "category": "调料", "base_unit": "箱"}, headers=ops).json()["id"]
    client.post("/api/inv/receive", json={"idempotency_key": K(), "sku_id": sid, "warehouse_id": wh, "qty": 500, "lot_code": name}, headers=ops)
    tnt = next(c for c in client.get("/api/orders/customers", headers=ops).json() if c["code"] == "TNT")
    return sid, tnt


def order(client, ops, tnt, sid, qty, **kw):
    r = client.post("/api/orders", json={"customer_id": tnt["id"], "site_id": tnt["sites"][0]["id"], "required_date": "2026-11-30",
                                         "lines": [{"description": "X", "unit": "箱", "qty": qty, "price": 10, "sku_id": sid}], **kw}, headers=ops)
    assert r.status_code == 200, r.text
    return client.get(f"/api/orders/{r.json()['id']}", headers=ops).json()


def test_FX01_rush_order_without_po_reminds_to_get_po(client, login):
    ops, boss = login("ops"), login("boss")
    sid, tnt = setup(client, ops, "FX 急单货")
    a = order(client, ops, tnt, sid, 5)                                            # 急单：没有 PO
    assert a["po_kind"] == "none" and a["needs_po"]
    b = order(client, ops, tnt, sid, 5, po_no="CK-手写-1130")                        # 手写 PO
    assert b["po_kind"] == "handwritten" and b["needs_po"]
    c = order(client, ops, tnt, sid, 5, po_no="623031130")                           # 正式 PO
    assert c["po_kind"] == "formal" and not c["needs_po"]
    br = client.get("/api/brief", headers=boss).json()
    need = next(s for s in br["sections"] if s["key"] == "need_po")["items"]
    assert {a["code"], b["code"]} <= {x["code"] for x in need} and c["code"] not in {x["code"] for x in need}
    # 照样能发货、签收（不因为没有 PO 卡住）
    sh = client.post(f"/api/orders/{a['id']}/ship", json={"idempotency_key": K(), "lines": [{"line_id": a["lines"][0]["id"], "qty": 5}]}, headers=ops)
    assert sh.status_code == 200, sh.text
    # 补到正式 PO → 提醒消失
    r = client.patch(f"/api/orders/{a['id']}", json={"version": client.get(f"/api/orders/{a['id']}", headers=ops).json()["version"], "po_no": "623031131"}, headers=ops).json()
    assert r["po_kind"] == "formal" and not r["needs_po"]
    # 不用补：要写原因（留例外）
    v = client.get(f"/api/orders/{b['id']}", headers=ops).json()["version"]
    assert client.patch(f"/api/orders/{b['id']}", json={"version": v, "po_kind": "waived"}, headers=ops).status_code == 400
    r = client.patch(f"/api/orders/{b['id']}", json={"version": v, "po_kind": "waived", "po_kind_reason": "中央厨房手写单就是正式单"}, headers=ops).json()
    assert r["po_kind"] == "waived" and not r["needs_po"]
    need = next(s for s in client.get("/api/brief", headers=boss).json()["sections"] if s["key"] == "need_po")["items"]
    assert not {a["code"], b["code"]} & {x["code"] for x in need}


def test_FX02_quantity_tolerance(client, login):
    ops, boss = login("ops"), login("boss")
    sid, tnt = setup(client, ops, "FX 容差货")
    o = order(client, ops, tnt, sid, 100, po_no="623031140")
    lid = o["lines"][0]["id"]
    # 多发 8%：在 10% 内，不用写原因
    r = client.post(f"/api/orders/{o['id']}/ship", json={"idempotency_key": K(), "lines": [{"line_id": lid, "qty": 108}]}, headers=ops)
    assert r.status_code == 200, r.text
    assert client.get(f"/api/orders/{o['id']}", headers=ops).json()["lines"][0]["variance"] == {"pct": 8.0, "level": "ok"}
    # 多发 15%：要写原因
    o2 = order(client, ops, tnt, sid, 100, po_no="623031141")
    r = client.post(f"/api/orders/{o2['id']}/ship", json={"idempotency_key": K(), "lines": [{"line_id": o2["lines"][0]["id"], "qty": 115}]}, headers=ops)
    assert r.status_code == 409 and "10%" in r.json()["detail"]
    # 少发 30%：差得多 → 摘要提示补送；少 5% 只标「差异小」
    o3 = order(client, ops, tnt, sid, 100, po_no="623031142")
    client.post(f"/api/orders/{o3['id']}/ship", json={"idempotency_key": K(), "lines": [{"line_id": o3["lines"][0]["id"], "qty": 70}]}, headers=ops)
    d3 = client.get(f"/api/orders/{o3['id']}", headers=ops).json()
    assert d3["lines"][0]["variance"]["level"] == "big_short" and d3["big_variance"]
    o4 = order(client, ops, tnt, sid, 100, po_no="623031143")
    client.post(f"/api/orders/{o4['id']}/ship", json={"idempotency_key": K(), "lines": [{"line_id": o4["lines"][0]["id"], "qty": 95}]}, headers=ops)
    assert client.get(f"/api/orders/{o4['id']}", headers=ops).json()["lines"][0]["variance"]["level"] == "ok"
    short = next(s for s in client.get("/api/brief", headers=boss).json()["sections"] if s["key"] == "short_big")["items"]
    assert any(x["code"] == o3["code"] for x in short) and not any(x["code"] == o4["code"] for x in short)
    # 允许范围可以改
    assert client.put("/api/orders/settings/qty", json={"qty_tolerance_pct": 99}, headers=ops).status_code == 400
    assert client.put("/api/orders/settings/qty", json={"qty_tolerance_pct": 5}, headers=ops).json()["qty_tolerance_pct"] == 5
    assert client.get(f"/api/orders/{o['id']}", headers=ops).json()["lines"][0]["variance"]["level"] == "big_over"
    client.put("/api/orders/settings/qty", json={"qty_tolerance_pct": 10}, headers=ops)


def test_FX03_photo_link_refresh_and_missing_file(client, login):
    from app.db import UPLOAD_DIR
    ops = login("ops")
    up = client.post("/api/evidence/upload", files={"file": ("p.png", png(90210), "image/png")}, data={"purpose": "附件"}, headers=ops).json()
    vid = up.get("version_id") or up.get("version", {}).get("id") or up["evidence"]["current_version_id"]
    r = client.get(f"/api/evidence/versions/{vid}/url", headers=ops).json()
    assert r["url"].startswith(f"/api/files/{vid}?")
    exp = int(r["url"].split("e=")[1].split("&")[0])
    import time
    assert exp - time.time() > 5 * 3600                                              # 链接 6 小时有效
    assert client.get(r["url"]).status_code == 200
    assert client.get(f"/api/evidence/versions/{vid}/url").status_code == 401        # 要登录
    # 原件文件丢了：明确告诉“找不到”，而不是空白
    from app.db import SessionLocal
    from app.models import EvidenceVersion
    db = SessionLocal()
    key = db.get(EvidenceVersion, vid).storage_key
    db.close()
    path = UPLOAD_DIR / key
    data = path.read_bytes()
    path.unlink()
    try:
        g = client.get(r["url"])
        assert g.status_code == 404 and "找不到" in g.json()["detail"]
    finally:
        path.write_bytes(data)
