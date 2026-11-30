"""工人工时：主管录上下班，按时薪 + 加州加班规则算人工。"""
from datetime import date

from app.routers.labor import split_week


def test_LAB01_california_overtime_rules():
    wk = {date(2026, 11, 9 + i): h for i, h in enumerate([10, 13, 8, 8, 8])}
    s = split_week(wk)
    assert s[date(2026, 11, 9)] == {"hours": 10, "regular": 8, "ot": 2, "dt": 0}       # 超过 8 小时 1.5 倍
    assert s[date(2026, 11, 10)] == {"hours": 13, "regular": 8, "ot": 4, "dt": 1}      # 超过 12 小时 2 倍
    s = split_week({**wk, date(2026, 11, 14): 6})
    assert s[date(2026, 11, 14)] == {"hours": 6, "regular": 0, "ot": 6, "dt": 0}       # 一周正常工时已满 40 → 1.5 倍
    s = split_week({**wk, date(2026, 11, 14): 6, date(2026, 11, 15): 9})
    assert s[date(2026, 11, 15)] == {"hours": 9, "regular": 0, "ot": 8, "dt": 1}       # 连上第 7 天：前 8 小时 1.5 倍，之后 2 倍
    s = split_week({date(2026, 11, 9 + i): 9 for i in range(5)})                        # 5 × 9：每天 1 小时加班，正常 40，不再算周加班
    assert sum(x["regular"] for x in s.values()) == 40 and sum(x["ot"] for x in s.values()) == 5


def test_LAB02_entries_summary_permissions(client, login):
    boss, ops, staff, buyer = login("boss"), login("ops"), login("staff1"), login("buyer")
    assert client.get("/api/labor/workers", headers=staff).status_code == 403
    assert client.get("/api/labor/workers", headers=buyer).status_code == 403
    assert client.post("/api/labor/workers", json={"name": "阿强", "hourly_rate": 0}, headers=ops).status_code == 400
    w = client.post("/api/labor/workers", json={"name": "阿强", "hourly_rate": 20}, headers=ops).json()
    assert client.post("/api/labor/workers", json={"name": "阿强", "hourly_rate": 20}, headers=ops).status_code == 409
    w2 = client.post("/api/labor/workers", json={"name": "小李", "hourly_rate": 18.5}, headers=boss).json()
    # 一天一张表：两人一起录；午饭默认 30 分钟
    week = ["2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13", "2026-11-14", "2026-11-15"]
    shifts = [("06:00", "16:30"), ("05:00", "18:30"), ("07:00", "15:30"), ("07:00", "15:30"), ("07:00", "15:30"), ("07:00", "13:30"), ("07:00", "16:30")]
    for d, (a, b) in zip(week, shifts):
        rows = [{"worker_id": w["id"], "day": d, "clock_in": a, "clock_out": b}]
        if d == "2026-11-09":
            rows.append({"worker_id": w2["id"], "day": d, "clock_in": "8:00", "clock_out": "12:00", "lunch_min": 0})
        r = client.post("/api/labor/entries/bulk", json={"day": d, "rows": rows}, headers=ops)
        assert r.status_code == 200, r.text
    es = client.get("/api/labor/entries?start=2026-11-09&end=2026-11-15", headers=ops).json()
    mine = [e for e in es if e["worker_id"] == w["id"]]
    assert [e["hours"] for e in mine] == [10, 13, 8, 8, 8, 6, 9] and mine[0]["rate"] == 20 and mine[0]["lunch_min"] == 30
    assert next(e for e in es if e["worker_id"] == w2["id"])["clock_in"] == "08:00"
    # 重复 / 重叠录入被拦下（整张表不保存，指出是谁）
    r = client.post("/api/labor/entries/bulk", json={"day": "2026-11-09", "rows": [
        {"worker_id": w2["id"], "day": "x", "clock_in": "13:00", "clock_out": "17:00", "lunch_min": 0},
        {"worker_id": w["id"], "day": "x", "clock_in": "15:00", "clock_out": "17:00", "lunch_min": 0}]}, headers=ops)
    assert r.status_code == 409 and "阿强" in r.json()["detail"] and "重叠" in r.json()["detail"]
    assert len(client.get("/api/labor/entries?start=2026-11-09&end=2026-11-09", headers=ops).json()) == 2
    # 汇总：阿强 正常 40、1.5 倍 20、2 倍 2 → 20 × (40 + 30 + 4) = 1480；小李 4 小时 × 18.5 = 74
    s = client.get("/api/labor/summary?start=2026-11-09&end=2026-11-15", headers=boss).json()
    a = next(x for x in s["workers"] if x["name"] == "阿强")
    assert (a["hours"], a["regular"], a["ot"], a["dt"], a["cost"]) == (62, 40, 20, 2, 1480)
    assert next(x for x in s["workers"] if x["name"] == "小李")["cost"] == 74 and s["total"]["cost"] == 1554
    assert s["by_day"]["2026-11-09"] == {"hours": 14, "cost": 294}                     # 阿强 8×20 + 2×30 = 220，小李 74
    # 只看后半周：加班仍按整周算
    s2 = client.get("/api/labor/summary?start=2026-11-14&end=2026-11-15", headers=boss).json()
    assert next(x for x in s2["workers"] if x["name"] == "阿强")["cost"] == 20 * (6 * 1.5 + 8 * 1.5 + 2)
    # 调薪只影响之后新录的
    client.patch(f"/api/labor/workers/{w['id']}", json={"hourly_rate": 22}, headers=ops)
    assert client.get("/api/labor/summary?start=2026-11-09&end=2026-11-15", headers=boss).json()["total"]["cost"] == 1554
    e = client.post("/api/labor/entries", json={"worker_id": w["id"], "day": "2026-11-16", "clock_in": "22:00", "clock_out": "06:30"}, headers=ops).json()
    assert e["hours"] == 8 and e["rate"] == 22 and e["overnight"]                                  # 跨夜
    # 改时间、作废（写原因，不删除）
    e2 = client.patch(f"/api/labor/entries/{e['id']}", json={"version": e["version"], "clock_out": "07:30"}, headers=ops).json()
    assert e2["hours"] == 9
    assert client.patch(f"/api/labor/entries/{e['id']}", json={"version": e2["version"], "void_reason": ""}, headers=ops).status_code == 400
    v = client.patch(f"/api/labor/entries/{e['id']}", json={"version": e2["version"], "void_reason": "录错人"}, headers=ops).json()
    assert v["status"] == "voided"
    assert client.get("/api/labor/summary?start=2026-11-16&end=2026-11-16", headers=boss).json()["total"]["hours"] == 0
    # 格式校验
    bad = client.post("/api/labor/entries", json={"worker_id": w["id"], "day": "2026-11-17", "clock_in": "7点", "clock_out": "15:00"}, headers=ops)
    assert bad.status_code == 400 and "HH:MM" in bad.json()["detail"]
    assert client.post("/api/labor/entries", json={"worker_id": w["id"], "day": "2026-11-17", "clock_in": "07:00", "clock_out": "07:20"}, headers=ops).status_code == 400
    # 离职：停用，历史保留
    client.patch(f"/api/labor/workers/{w2['id']}", json={"active": False}, headers=ops)
    assert all(x["id"] != w2["id"] for x in client.get("/api/labor/workers", headers=ops).json())
    assert any(x["id"] == w2["id"] for x in client.get("/api/labor/workers?include_inactive=true", headers=ops).json())


def test_LAB03_mcp_summary_role_checked(client, login):
    from test_agent import call, connect, enable
    enable(client, login, "boss")
    _, tok = connect(client, "boss")
    d = call(client, tok, "get_labor_summary", {"start": "2026-11-09", "end": "2026-11-15"})["structuredContent"]
    assert d["total"]["cost"] == 1554 and "days" not in d["workers"][0]
