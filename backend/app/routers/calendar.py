"""日历：客户 PO 的送货日 → 排生产 → 提前订货；采购到货、付款到期也在上面。

一张表算清每个商品的供需（按日期先到先用）：
- 需求：没发完的客户订单行（送货日）、已排生产要用的原料（生产日，按配方 = 产量 × 每单位用料）
- 供给：现有库存（所有管账仓的实物）、已排生产的产出（生产日）、没到齐的采购单（预计到货日；没写日期按今天算）
缺口：有配方的产品 → 送货上标「待排生产」；其余（原料、直接转卖的货）→ 「订货」提醒，
      最晚下单日 = 需要日 − 订货提前天数（商品上设，空 = 默认），已经过了就标「已晚」。
排生产只是计划，不动库存；实际生产仍在「切配生产」里记，记了会自动把对应的排产标成已完成。
"""
import math
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..core import audit, can, current_user, get_or_404
from ..db import get_db
from ..models import (AppSetting, CustomerSite, InventoryTxn, POLine, ProductionSchedule, PurchaseOrder, Recipe, SalesOrder, SOLine, Sku, User,
                      Warehouse)

router = APIRouter(prefix="/api/calendar", tags=["calendar"])
SITE_TZ = ZoneInfo("America/Los_Angeles")
DEFAULTS = {"lead_days": 2, "make_days_before": 1}
OPEN_SO = ("confirmed", "partial")
OPEN_PO = ("approved", "ordered", "partial")


def _now():
    return datetime.now(timezone.utc)


def today() -> date:
    return datetime.now(SITE_TZ).date()


def _d(v: str | None, fallback: date | None = None) -> date | None:
    if not v:
        return fallback
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return fallback


def settings(db: Session) -> dict:
    s = db.get(AppSetting, "calendar")
    return {**DEFAULTS, **((s.value or {}) if s else {})}


def can_schedule(u: User) -> bool:
    return can(u, "production.run") or can(u, "order.manage")


def _need_schedule(u):
    if not can_schedule(u):
        raise HTTPException(403, "排生产需要生产或订单权限")


# ---------- 供需计算 ----------
def _on_hand(db: Session) -> dict[str, float]:
    tracked = [w.id for w in db.query(Warehouse).filter(Warehouse.tracked.isnot(False))]
    rows = db.query(InventoryTxn.sku_id, func.sum(InventoryTxn.qty)).filter(
        InventoryTxn.bucket == "on_hand", InventoryTxn.warehouse_id.in_(tracked or [""])).group_by(InventoryTxn.sku_id)
    return {k: float(v or 0) for k, v in rows}


def compute(db: Session) -> dict:
    """全局供需：返回每个送货行的缺口（待排生产）、订货提醒、排产的原料需要。"""
    t = today()
    cfg = settings(db)
    skus = {s.id: s for s in db.query(Sku)}
    recipes = {r.output_sku_id: r for r in db.query(Recipe)}
    supply: dict[str, list] = defaultdict(list)   # sku → [(date, qty, label)]
    demand: dict[str, list] = defaultdict(list)   # sku → [{date, qty, kind, ref...}]
    for sid, q in _on_hand(db).items():
        if q > 1e-9:
            supply[sid].append((t - timedelta(days=36500), q, "现有库存"))
    for po in db.query(PurchaseOrder).filter(PurchaseOrder.status.in_(OPEN_PO)):
        arrive = max(_d(po.expected_date, t), t)  # 没写预计到货 / 已过期没到：按今天算
        for l in db.query(POLine).filter_by(po_id=po.id):
            open_q = l.qty_ordered - l.qty_received
            if l.sku_id and open_q > 1e-9:
                supply[l.sku_id].append((arrive, open_q, f"{po.code} 到货"))
    sched_inputs = {}
    for ps in db.query(ProductionSchedule).filter_by(status="planned"):
        d = _d(ps.day, t)
        supply[ps.sku_id].append((d, ps.qty, f"排产 {ps.day}"))
        r = recipes.get(ps.sku_id)
        ins = []
        for rl in (r.lines if r else []):
            need = ps.qty * rl["per_output"]
            demand[rl["sku_id"]].append({"date": d, "qty": need, "kind": "input", "schedule_id": ps.id,
                                         "label": f"{ps.day} 生产 {skus[ps.sku_id].name if ps.sku_id in skus else ''}"})
            ins.append({"sku_id": rl["sku_id"], "name": skus[rl["sku_id"]].name if rl["sku_id"] in skus else "?", "need": round(need, 2),
                        "unit": skus[rl["sku_id"]].base_unit if rl["sku_id"] in skus else ""})
        sched_inputs[ps.id] = ins
    for so in db.query(SalesOrder).filter(SalesOrder.status.in_(OPEN_SO)):
        d = _d(so.required_date, t)
        for l in db.query(SOLine).filter_by(order_id=so.id):
            rem = (l.qty_ordered - l.qty_shipped - (l.qty_closed or 0)) * (l.factor or 1)
            if l.sku_id and rem > 1e-9:
                demand[l.sku_id].append({"date": d, "qty": rem, "kind": "delivery", "order_id": so.id, "line_id": l.id,
                                         "label": f"PO {so.po_no} 送货 {so.required_date or '（未定日期）'}"})
    short_lines: dict[str, list] = defaultdict(list)  # order_id → [{sku_id, qty}]
    buys = []
    for sid, ds in demand.items():
        sup = sorted(supply.get(sid, []), key=lambda x: x[0])
        ds.sort(key=lambda x: (x["date"], 0 if x["kind"] == "input" else 1))
        k, pool = 0, 0.0
        for dm in ds:
            while k < len(sup) and sup[k][0] <= dm["date"]:
                pool += sup[k][1]
                k += 1
            short = max(dm["qty"] - pool, 0.0)
            pool = max(pool - dm["qty"], 0.0)
            if short <= 1e-6:
                continue
            if dm["kind"] == "delivery" and sid in recipes:
                short_lines[dm["order_id"]].append({"sku_id": sid, "qty": short, "line_id": dm["line_id"]})
            else:
                buys.append({"sku_id": sid, "need_date": dm["date"], "qty": short, "for": dm["label"]})
    # 订货提醒：同一商品同一天需要的合并
    merged: dict[tuple, dict] = {}
    for b in buys:
        key = (b["sku_id"], b["need_date"])
        m = merged.setdefault(key, {**b, "qty": 0.0, "for": []})
        m["qty"] += b["qty"]
        m["for"].append(b["for"])
    out_buys = []
    for (sid, need), b in merged.items():
        s = skus.get(sid)
        lead = s.lead_days if s and s.lead_days is not None else cfg["lead_days"]
        latest = need - timedelta(days=lead)
        cases = math.ceil(b["qty"] / s.purchase_pack - 1e-9) if s and s.purchase_pack else None
        out_buys.append({"sku_id": sid, "sku": s.name if s else "?", "category": s.category if s else "", "unit": s.base_unit if s else "",
                         "need_date": need.isoformat(), "order_by": max(latest, t).isoformat(), "late": latest < t, "lead_days": lead,
                         "short": round(b["qty"], 2), "suggest_cases": cases, "purchase_pack": s.purchase_pack if s else None,
                         "suggest_qty": round(cases * s.purchase_pack, 2) if cases else round(b["qty"], 2), "for": b["for"]})
    return {"short_lines": short_lines, "buys": out_buys, "sched_inputs": sched_inputs, "settings": cfg, "skus": skus}


# ---------- 日历 ----------
@router.get("")
def calendar(start: str | None = None, end: str | None = None, u: User = Depends(current_user), db: Session = Depends(get_db)):
    t = today()
    s0 = _d(start, t - timedelta(days=t.weekday()))
    s1 = _d(end, s0 + timedelta(days=13))
    if s1 < s0:
        raise HTTPException(400, "结束日期早于开始日期")
    if (s1 - s0).days > 92:
        raise HTTPException(400, "一次最多看 3 个月")
    c = compute(db)
    skus = c["skus"]
    ev = []
    inr = lambda d: d is not None and s0 <= d <= s1  # noqa: E731
    # 送货
    for so in db.query(SalesOrder).filter(SalesOrder.status != "cancelled"):
        d = _d(so.required_date)
        if not inr(d):
            continue
        lines, owing = [], False
        for l in db.query(SOLine).filter_by(order_id=so.id).order_by(SOLine.line_no):
            rem = max(l.qty_ordered - l.qty_shipped - (l.qty_closed or 0), 0)
            owing = owing or rem > 1e-9
            sk = skus.get(l.sku_id)
            lines.append({"description": l.description, "sku": sk.name if sk else None, "unit": l.order_unit, "qty": l.qty_ordered,
                          "shipped": l.qty_shipped, "remaining": round(rem, 3)})
        shorts = [{"sku_id": x["sku_id"], "sku": skus[x["sku_id"]].name, "unit": skus[x["sku_id"]].base_unit, "qty": round(x["qty"], 2)}
                  for x in c["short_lines"].get(so.id, [])] if so.status in OPEN_SO else []
        site = db.get(CustomerSite, so.site_id) if so.site_id else None
        ev.append({"type": "delivery", "date": d.isoformat(), "id": so.id, "title": f"送货 PO {so.po_no}", "po_no": so.po_no,
                   "site": site.name if site else "", "status": so.status, "owing": owing and so.status in OPEN_SO,
                   "overdue": owing and so.status in OPEN_SO and d < t, "lines": lines, "unscheduled": shorts})
    # 生产
    for ps in db.query(ProductionSchedule).filter(ProductionSchedule.status != "cancelled"):
        d = _d(ps.day)
        if not inr(d):
            continue
        sk = skus.get(ps.sku_id)
        so = db.get(SalesOrder, ps.order_id) if ps.order_id else None
        ev.append({"type": "production", "date": ps.day, "id": ps.id, "title": f"生产 {sk.name if sk else '?'}", "sku_id": ps.sku_id,
                   "sku": sk.name if sk else "?", "qty": ps.qty, "unit": sk.base_unit if sk else "", "status": ps.status, "note": ps.note,
                   "order_id": ps.order_id, "po_no": so.po_no if so else None, "version": ps.version, "batch_id": ps.batch_id,
                   "boxes": math.ceil(ps.qty / sk.ship_pack) if sk and sk.ship_pack else None, "inputs": c["sched_inputs"].get(ps.id, []),
                   "overdue": ps.status == "planned" and d < t})
    # 订货
    for b in c["buys"]:
        if inr(_d(b["order_by"])):
            ev.append({"type": "buy", "date": b["order_by"], "id": f"buy:{b['sku_id']}:{b['need_date']}", "title": f"订货 {b['sku']}", **b})
    # 到货
    for po in db.query(PurchaseOrder).filter(PurchaseOrder.status.in_(("ordered", "partial"))):
        d = _d(po.expected_date)
        if not inr(d):
            continue
        lines = [{"name": l.item_name, "open": round(l.qty_ordered - l.qty_received, 3), "unit": l.unit}
                 for l in db.query(POLine).filter_by(po_id=po.id) if l.qty_ordered - l.qty_received > 1e-9]
        ev.append({"type": "arrival", "date": d.isoformat(), "id": po.id, "title": f"到货 {po.supplier}", "code": po.code,
                   "supplier": po.supplier, "lines": lines, "overdue": d < t})
    # 付款（采购 / 财务才看得到）
    if can(u, "po.manage") or can(u, "finance.reconcile"):
        from .purchasing import PAYABLE_STATUSES, _amount_due, _totals, due_info
        for po in db.query(PurchaseOrder).filter(PurchaseOrder.status.in_(PAYABLE_STATUSES)):
            di = due_info(db, po)
            d = _d(di["due_date"])
            if di["bucket"] == "paid" or not inr(d):
                continue
            total, payable, _ = _totals(po, db.query(POLine).filter_by(po_id=po.id).all())
            ev.append({"type": "payment", "date": d.isoformat(), "id": po.id, "title": f"付款 {po.supplier}", "code": po.code,
                       "supplier": po.supplier, "amount": _amount_due(po, total, payable), "overdue": di["bucket"] == "overdue"})
    order = {"delivery": 0, "production": 1, "buy": 2, "arrival": 3, "payment": 4}
    ev.sort(key=lambda e: (e["date"], order[e["type"]], e["title"]))
    # 范围之外、但已经晚了 / 还没排的，单独提醒
    alerts = {"late_buys": [b for b in c["buys"] if b["late"]],
              "unscheduled_orders": len([k for k, v in c["short_lines"].items() if v])}
    return {"start": s0.isoformat(), "end": s1.isoformat(), "today": t.isoformat(), "events": ev, "settings": c["settings"],
            "alerts": alerts, "can": {"schedule": can_schedule(u), "buy": can(u, "po.manage")}}


# ---------- 排生产 ----------
class ScheduleIn(BaseModel):
    day: str
    sku_id: str
    qty: float
    order_id: str | None = None
    note: str = ""


def sched_out(db, ps: ProductionSchedule):
    sk = db.get(Sku, ps.sku_id)
    return {"id": ps.id, "day": ps.day, "sku_id": ps.sku_id, "sku": sk.name if sk else None, "qty": ps.qty, "unit": sk.base_unit if sk else "",
            "order_id": ps.order_id, "note": ps.note, "status": ps.status, "batch_id": ps.batch_id, "version": ps.version}


def _check_day(v: str) -> str:
    d = _d(v)
    if not d:
        raise HTTPException(400, "日期格式需为 YYYY-MM-DD")
    return d.isoformat()


@router.post("/schedules")
def add_schedule(body: ScheduleIn, u: User = Depends(current_user), db: Session = Depends(get_db)):
    _need_schedule(u)
    get_or_404(db, Sku, body.sku_id, "产品不存在")
    if body.qty <= 0:
        raise HTTPException(400, "数量需大于 0")
    if body.order_id:
        get_or_404(db, SalesOrder, body.order_id, "订单不存在")
    ps = ProductionSchedule(day=_check_day(body.day), sku_id=body.sku_id, qty=round(body.qty, 3), order_id=body.order_id,
                            note=body.note.strip()[:500], created_by=u.id)
    db.add(ps)
    db.flush()
    audit(db, u, "schedule.created", "schedule", ps.id, day=ps.day, sku=ps.sku_id, qty=ps.qty, order=ps.order_id)
    db.commit()
    return sched_out(db, ps)


class SchedulePatch(BaseModel):
    version: int
    day: str | None = None
    qty: float | None = None
    note: str | None = None
    status: str | None = None  # planned | done | cancelled


@router.patch("/schedules/{sid}")
def edit_schedule(sid: str, body: SchedulePatch, u: User = Depends(current_user), db: Session = Depends(get_db)):
    _need_schedule(u)
    ps = get_or_404(db, ProductionSchedule, sid, "排产不存在")
    if body.version != ps.version:
        raise HTTPException(409, "这条排产已被别人改过，请刷新")
    diff = {}
    if body.day is not None and _check_day(body.day) != ps.day:
        diff["day"] = [ps.day, _check_day(body.day)]
        ps.day = diff["day"][1]
    if body.qty is not None and body.qty != ps.qty:
        if body.qty <= 0:
            raise HTTPException(400, "数量需大于 0")
        diff["qty"] = [ps.qty, body.qty]
        ps.qty = round(body.qty, 3)
    if body.note is not None and body.note.strip() != ps.note:
        diff["note"] = [ps.note, body.note.strip()[:500]]
        ps.note = diff["note"][1]
    if body.status is not None and body.status != ps.status:
        if body.status not in ("planned", "done", "cancelled"):
            raise HTTPException(400, "状态需为 planned / done / cancelled")
        diff["status"] = [ps.status, body.status]
        ps.status = body.status
    if diff:
        ps.version += 1
        ps.updated_at = _now()
        audit(db, u, "schedule.updated", "schedule", ps.id, **diff)
        db.commit()
    return sched_out(db, ps)


class AutoIn(BaseModel):
    order_id: str
    day: str | None = None  # 不填 = 送货日前 N 天（日历设置），不早于今天


@router.post("/schedules/from-order")
def schedule_from_order(body: AutoIn, u: User = Depends(current_user), db: Session = Depends(get_db)):
    """把一张客户订单还没排上的生产量一次排好（扣掉现有成品和已排的）。"""
    _need_schedule(u)
    so = get_or_404(db, SalesOrder, body.order_id, "订单不存在")
    c = compute(db)
    shorts = c["short_lines"].get(so.id, [])
    if not shorts:
        raise HTTPException(409, "这张订单的产品都已经有库存或已排生产，不用再排")
    t = today()
    day = _check_day(body.day) if body.day else max(_d(so.required_date, t) - timedelta(days=c["settings"]["make_days_before"]), t).isoformat()
    by_sku: dict[str, float] = defaultdict(float)
    for x in shorts:
        by_sku[x["sku_id"]] += x["qty"]
    made = []
    for sid, q in by_sku.items():
        ps = ProductionSchedule(day=day, sku_id=sid, qty=round(q, 3), order_id=so.id, note=f"按 PO {so.po_no} 排", created_by=u.id)
        db.add(ps)
        db.flush()
        audit(db, u, "schedule.created", "schedule", ps.id, day=day, sku=sid, qty=ps.qty, order=so.id, auto=True)
        made.append(ps)
    db.commit()
    return {"created": [sched_out(db, p) for p in made]}


def mark_done_by_run(db: Session, sku_id: str, order_id: str | None, batch_id: str, schedule_id: str | None = None):
    """记了实际生产 → 把对应的排产标成已完成（指定的那条；否则同订单 / 最早的一条同产品排产）。"""
    q = db.query(ProductionSchedule).filter_by(sku_id=sku_id, status="planned")
    ps = db.get(ProductionSchedule, schedule_id) if schedule_id else None
    if ps is None and order_id:
        ps = q.filter_by(order_id=order_id).order_by(ProductionSchedule.day).first()
    if ps is None:
        ps = q.order_by(ProductionSchedule.day).first()
    if ps is not None and ps.status == "planned":
        ps.status, ps.batch_id, ps.version, ps.updated_at = "done", batch_id, ps.version + 1, _now()
    return ps


# ---------- 设置 ----------
class SettingsIn(BaseModel):
    lead_days: int | None = None
    make_days_before: int | None = None


@router.put("/settings")
def put_settings(body: SettingsIn, u: User = Depends(current_user), db: Session = Depends(get_db)):
    _need_schedule(u)
    cur = settings(db)
    for k in ("lead_days", "make_days_before"):
        v = getattr(body, k)
        if v is not None:
            if not 0 <= v <= 60:
                raise HTTPException(400, "天数需在 0-60 之间")
            cur[k] = v
    s = db.get(AppSetting, "calendar") or AppSetting(key="calendar", value={})
    s.value, s.updated_by, s.updated_at = cur, u.id, _now()
    db.merge(s)
    audit(db, u, "settings.calendar", "setting", "calendar", **cur)
    db.commit()
    return cur


class LeadIn(BaseModel):
    lead_days: int | None = None  # 空 = 用默认


@router.patch("/skus/{sid}/lead-days")
def set_lead(sid: str, body: LeadIn, u: User = Depends(current_user), db: Session = Depends(get_db)):
    if not (can(u, "po.manage") or can(u, "inventory.master")):
        raise HTTPException(403, "需要采购或商品主档权限")
    s = get_or_404(db, Sku, sid, "商品不存在")
    if body.lead_days is not None and not 0 <= body.lead_days <= 120:
        raise HTTPException(400, "天数需在 0-120 之间")
    old = s.lead_days
    s.lead_days = body.lead_days
    audit(db, u, "sku.lead_days", "sku", s.id, lead_days=[old, body.lead_days])
    db.commit()
    return {"id": s.id, "lead_days": s.lead_days}
