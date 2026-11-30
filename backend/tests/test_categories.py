"""库存分类：肉类 / 蔬菜 / 调料 / 冻货（+ 未分类 兜底）；物资（包材、机器、办公用品）不进库存；采购单五类。"""
from app.categories import SKU_CATEGORIES, guess, normalize
from app.db import SessionLocal
from app.models import AppSetting, Sku
from app.seed import upgrade_categories
from test_agent import call, connect, enable
from test_purchasing import _new_po


def master(client, h):
    return client.get("/api/inv/master", headers=h).json()


def test_CAT01_guess_and_normalize():
    from app.categories import guess_asset_type, normalize_po_category
    assert SKU_CATEGORIES == ["肉类", "蔬菜", "调料", "冻货"]
    assert guess("示例 鸡腿肉（原料）", "原料") == "肉类"
    assert guess("大白菜", "原料") == "蔬菜"
    assert guess("香料包", "原料") == "调料"
    assert guess("MLT Soup Base 10kg", "干货") == "调料"
    assert guess("奶黄流沙包", "冻货") == "冻货" and normalize("bakery") == "冻货" and normalize("冻货") == "冻货"
    assert guess("奶黄流沙包", "成品") == "未分类"     # 认不出 → 让人选
    assert normalize("原料肉") == "肉类" and normalize("干货") == "调料" and normalize("meat") == "肉类" and normalize("") == "未分类"
    assert normalize("生产用品") is None and normalize("设备") is None and normalize("乱填") is None  # 物资不进库存
    assert normalize_po_category("COGS-Meat") == "cogs_meat" and normalize_po_category("运费") == "transportation"
    assert normalize_po_category("日常开销 Daily Expense") == "daily_expense" and normalize_po_category("乱填") is None
    assert guess_asset_type("切肉机") == "机器" and guess_asset_type("不锈钢工作台") == "设备" and guess_asset_type("垃圾袋") == "生产材料"


def test_CAT02_migration_moves_old_categories(client, login):
    db = SessionLocal()
    try:
        db.add(Sku(code="OLD-VEG", name="青葱", category="原料", base_unit="磅"))
        db.add(Sku(code="OLD-FG", name="流沙包 B", category="成品", base_unit="磅"))
        mk = db.get(AppSetting, "migration:categories_v1")
        db.delete(mk)
        db.commit()
    finally:
        db.close()
    upgrade_categories()
    m = {s["code"]: s["category"] for s in master(client, login("ops"))["skus"]}
    assert m["OLD-VEG"] == "蔬菜" and m["OLD-FG"] == "未分类"
    assert all(c in SKU_CATEGORIES + ["未分类"] for c in m.values())
    upgrade_categories()  # 只跑一次，不会覆盖人改过的


def test_CAT03_set_category_in_app(client, login):
    ops, staff = login("ops"), login("staff1")
    sid = next(s["id"] for s in master(client, ops)["skus"] if s["code"] == "OLD-FG")
    assert client.patch(f"/api/inv/skus/{sid}", json={"category": "调料"}, headers=staff).status_code == 403
    assert client.patch(f"/api/inv/skus/{sid}", json={"category": "乱填"}, headers=ops).status_code == 400
    r = client.patch(f"/api/inv/skus/{sid}", json={"category": "公司用品"}, headers=ops)
    assert r.status_code == 400 and "场地与物资" in r.json()["detail"]
    assert client.patch(f"/api/inv/skus/{sid}", json={"category": "调料"}, headers=ops).json()["category"] == "调料"
    assert client.patch(f"/api/inv/skus/{sid}", json={"name": "示例 香料包"}, headers=ops).status_code == 409  # 品名唯一
    rows = client.get("/api/inv/stock", headers=ops).json()["rows"]
    assert rows and all("sku_category" in r for r in rows)
    # 新建商品：不给分类 = 未分类；旧写法照样认
    r = client.post("/api/inv/skus", json={"name": "冻虾仁"}, headers=ops).json()
    assert next(s for s in master(client, ops)["skus"] if s["id"] == r["id"])["category"] == "未分类"
    assert client.post("/api/inv/skus", json={"name": "切肉机", "category": "设备"}, headers=ops).status_code == 400  # 机器设备记物资
    assert client.post("/api/inv/skus", json={"name": "青椒", "category": "原料菜"}, headers=ops).status_code == 200
    assert next(s for s in master(client, ops)["skus"] if s["name"] == "青椒")["category"] == "蔬菜"


def test_CAT04_chatgpt_sets_categories(client, login):
    ops = login("ops")
    enable(client, login, "ops")
    _, tok = connect(client, "ops")
    res = call(client, tok, "propose_skus", {"source_summary": "分类整理", "rows": [
        {"name": "冻虾仁", "category": "肉类"},              # 只改分类
        {"name": "牛油火锅底料", "category": "干货", "base_unit": "箱"},
        {"name": "神秘冻品", "base_unit": "箱"},             # 不给 → 未分类，提示
        {"name": "x2", "category": "乱填"},
        {"name": "打包带", "category": "生产用品"}]})["structuredContent"]
    bid = res["confirm_url"].split("batch=")[1]
    b = client.get(f"/api/batches/{bid}", headers=ops).json()
    by = {r["key"]: r for r in b["rows"]}
    assert by["冻虾仁"]["action"] == "update" and by["冻虾仁"]["changes"]["category"] == ["未分类", "肉类"]
    assert by["x2"]["action"] == "error"
    assert by["打包带"]["action"] == "error" and any("场地与物资" in m for m in by["打包带"]["messages"])
    assert any("没分类" in m for m in by["神秘冻品"]["messages"])
    client.post(f"/api/batches/{bid}/apply", json={"selected": [r["index"] for r in b["rows"] if r["action"] in ("new", "update")]}, headers=ops)
    m = {s["name"]: s["category"] for s in master(client, ops)["skus"]}
    assert m["冻虾仁"] == "肉类" and m["牛油火锅底料"] == "调料" and m["神秘冻品"] == "未分类" and "打包带" not in m


def test_CAT05_stock_goods_need_lot(client, login):
    buyer, staff = login("buyer"), login("staff1")
    pid = _new_po(client, buyer, qty=2, price=5, sku_code="RM-BEEF")
    client.post(f"/api/purchasing/pos/{pid}/submit", headers=buyer)
    client.post(f"/api/purchasing/pos/{pid}/order", headers=buyer)
    line = client.get(f"/api/purchasing/pos/{pid}", headers=buyer).json()["lines"][0]["id"]
    r = client.post(f"/api/purchasing/pos/{pid}/receipts", json={"lines": [{"po_line_id": line, "qty": 2}]}, headers=staff)
    assert r.status_code == 400 and "肉类" in r.text
    assert client.post(f"/api/purchasing/pos/{pid}/receipts", json={"lines": [{"po_line_id": line, "qty": 2, "lot_code": "B1"}]}, headers=staff).status_code == 200
