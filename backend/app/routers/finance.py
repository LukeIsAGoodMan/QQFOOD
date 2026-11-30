"""财务：利润、每个产品赚多少（老板 / 财务）。

收入：客户签收（确认送货完成）的送货单，按签收日期；实发 − 拒收，× PO 单价。已发未签收的单独列，不算收入。
原料成本：只算卖出去的货（按实际卖出数量 × 单位成本）。
    单位成本：买来的货 = 采购平均进价（已收货的采购行）；自己做的 = 投入原料成本 ÷ 产出（含损耗）；
    两种都有按数量加权。转运来的货（多伦多 / 温哥华）不记成本 = 0，单独标出。
费用：人工（工时，加州加班）、运输费、生产材料 / 办公用品 / 待分类的日常开销、成本类采购单上的税和运费。
一次性投入：场地建设 / 设备 / 机器 —— 单独列，不算进经营利润。
采购肉菜调料的钱不是当期费用（进库存），卖出去才变成原料成本。
"""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..categories import COGS, SEGMENTS, segment_of
from ..core import audit, current_user, require
from ..db import get_db
from ..models import (AppSetting, POLine, ProductionBatch, PurchaseOrder, Receipt, SalesOrder, Shipment, SOLine, Sku, Transfer, TransferLine, User,
                      Warehouse)
from . import labor as lab

router = APIRouter(prefix="/api/finance", tags=["finance"])
CAPITAL = {"场地建设", "设备", "机器"}
SPENT = ("ordered", "partial", "received", "closed")  # 已下单 / 已收货的采购才算花了钱
DEFAULTS = {"margin_alert_pct": 15}
SITE_TZ = ZoneInfo("America/Los_Angeles")


def local_day(ts) -> date | None:
    """系统时间戳（UTC）→ 场地当地日期。"""
    if not ts:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(SITE_TZ).date()


def _d(v) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def settings(db) -> dict:
    s = db.get(AppSetting, "finance")
    return {**DEFAULTS, **((s.value or {}) if s else {})}


def po_day(db, po: PurchaseOrder) -> date | None:
    """采购算哪天：购买日期 > 票据日期 > 首次收货 > 建单日期。"""
    d = _d(po.purchase_date) or _d(po.invoice_date)
    if d:
        return d
    r = db.query(Receipt).filter_by(po_id=po.id, status="posted").order_by(Receipt.posted_at).first()
    if r and r.posted_at:
        return local_day(r.posted_at)
    return local_day(po.created_at)


# ---------- 单位成本 ----------
class Costing:
    """截至某天的每个商品单位成本（基本单位）。"""

    def __init__(self, db: Session, until: date):
        self.db, self.until = db, until
        self.buy_amt, self.buy_qty = defaultdict(float), defaultdict(float)
        for po in db.query(PurchaseOrder).filter(PurchaseOrder.status.in_(SPENT)):
            d = po_day(db, po)
            if d and d > until:
                continue
            for l in db.query(POLine).filter_by(po_id=po.id):
                if l.sku_id and l.qty_received > 1e-9 and l.unit_price > 0:
                    self.buy_amt[l.sku_id] += l.qty_received * l.unit_price
                    self.buy_qty[l.sku_id] += l.qty_received
        self.batches = defaultdict(list)
        for b in db.query(ProductionBatch):
            if b.created_at and local_day(b.created_at) > until:
                continue
            self.batches[b.product_sku_id].append(b)
        self.memo: dict[str, tuple[float, str]] = {}

    def unit(self, sku_id: str, _seen=None) -> tuple[float, str]:
        """(单位成本, 依据)：purchase 采购均价 / production 生产 / mixed 两者 / manual 手动参考成本 / none 没有进价（转运或期初，记 0）。"""
        if sku_id in self.memo:
            return self.memo[sku_id]
        seen = (_seen or set()) | {sku_id}
        amt, qty = self.buy_amt.get(sku_id, 0.0), self.buy_qty.get(sku_id, 0.0)
        p_amt, p_qty = 0.0, 0.0
        for b in self.batches.get(sku_id, []):
            if not b.output_qty or b.output_qty <= 0:
                continue
            c = sum(i["qty"] * (self.unit(i["sku_id"], seen)[0] if i["sku_id"] not in seen else 0.0) for i in b.inputs)
            p_amt += c
            p_qty += b.output_qty
        if qty and p_qty:
            r = ((amt + p_amt) / (qty + p_qty), "mixed")
        elif p_qty:
            r = (p_amt / p_qty, "production")
        elif qty:
            r = (amt / qty, "purchase")
        else:
            sk = self.db.get(Sku, sku_id)
            r = (float(sk.std_cost), "manual") if sk and sk.std_cost is not None else (0.0, "none")
        self.memo[sku_id] = r
        return r


BASIS = {"purchase": "采购均价", "production": "生产（原料 ÷ 产出，含损耗）", "mixed": "采购 + 生产加权", "manual": "手动参考成本",
         "none": "没有进价（转运来的或期初库存），成本记 0"}


# ---------- 利润 ----------
def profit(db: Session, start: date, end: date) -> dict:
    cfg = settings(db)
    cost = Costing(db, end)
    skus = {s.id: s for s in db.query(Sku)}
    lines = {l.id: l for l in db.query(SOLine)}
    orders = {o.id: o for o in db.query(SalesOrder)}
    prod = defaultdict(lambda: {"qty": 0.0, "revenue": 0.0, "cost": 0.0})
    unmatched = 0.0
    revenue = 0.0
    unsigned = []
    for sh in db.query(Shipment).filter(Shipment.status.in_(("shipped", "delivered", "discrepancy"))):
        if sh.status == "shipped":
            d = _d(sh.shipped_on) or local_day(sh.shipped_at)
            if d and d <= end:
                amt = sum(x.get("qty", 0) * lines[x["line_id"]].price for x in sh.lines if x["line_id"] in lines)
                so = orders.get(sh.order_id)
                unsigned.append({"id": sh.id, "code": sh.code, "po_no": so.po_no if so else "", "shipped_on": d.isoformat(), "amount": round(amt, 2)})
            continue
        d = _d(sh.delivered_on) or local_day(sh.delivered_at)
        if not d or not start <= d <= end:
            continue
        for x in sh.lines:
            l = lines.get(x["line_id"])
            if not l:
                continue
            q = max(x.get("qty", 0) - x.get("rejected", 0), 0)
            amt = q * l.price
            if not l.sku_id:
                revenue += amt
                unmatched += amt
                continue
            base = q * (l.factor or 1)
            uc, _ = cost.unit(l.sku_id)
            p = prod[l.sku_id]
            p["qty"] += base
            p["revenue"] += amt
            p["cost"] += base * uc
    products, transit, cogs = [], [], 0.0
    for sid, p in prod.items():
        s = skus.get(sid)
        uc, basis = cost.unit(sid)
        gp = p["revenue"] - p["cost"]
        m = 100 * gp / p["revenue"] if p["revenue"] else None
        seg = segment_of(s)
        if seg == "597":  # 597 自营：进主利润表
            cogs += p["cost"]
            revenue += p["revenue"]
        (products if seg == "597" else transit).append({"sku_id": sid, "segment": seg, "sku": s.name if s else "?", "category": s.category if s else "", "unit": s.base_unit if s else "",
                         "qty": round(p["qty"], 2), "revenue": round(p["revenue"], 2), "cost": round(p["cost"], 2), "profit": round(gp, 2),
                         "margin_pct": round(m, 1) if m is not None else None, "unit_price": round(p["revenue"] / p["qty"], 4) if p["qty"] else None,
                         "unit_cost": round(uc, 4), "unit_profit": round(gp / p["qty"], 4) if p["qty"] else None, "basis": basis,
                         "basis_label": BASIS[basis], "review_price": m is not None and m < cfg["margin_alert_pct"]})
    products.sort(key=lambda x: -x["profit"])
    transit.sort(key=lambda x: -x["revenue"])
    # 费用
    exp = defaultdict(float)
    capital = defaultdict(float)
    cap_items, buy_in = [], 0.0
    for po in db.query(PurchaseOrder).filter(PurchaseOrder.status.in_(SPENT)):
        d = po_day(db, po)
        if not d or not start <= d <= end:
            continue
        pl = db.query(POLine).filter_by(po_id=po.id).all()
        fees = po.tax + po.freight + po.install_fee
        if po.category in COGS:
            buy_in += sum(l.qty_ordered * l.unit_price for l in pl)
            exp["purchase_fees"] += fees
            exp["other"] += sum(l.qty_ordered * l.unit_price for l in pl if not l.sku_id)  # 成本类单子上不进库存的行（杂费）
        elif po.category == "transportation":
            exp["transportation"] += sum(l.qty_ordered * l.unit_price for l in pl) + fees
        else:  # daily_expense（及旧分类）
            goods = sum(l.qty_ordered * l.unit_price for l in pl) or 1e-9
            for l in pl:
                a = l.qty_ordered * l.unit_price
                share = a + fees * a / goods  # 税、运费按金额分摊到每行
                if l.asset_type in CAPITAL:
                    capital[l.asset_type] += share
                    cap_items.append({"po_id": po.id, "po_code": po.code, "date": d.isoformat(), "item": l.item_name, "type": l.asset_type,
                                      "amount": round(share, 2)})
                else:
                    exp["supplies" if l.asset_type in ("生产材料", "办公用品") else "uncategorized"] += share
    labor = lab.compute(db, start, end)
    exp["labor"] = labor["total"]["cost"]
    opex = sum(exp.values())
    gross = revenue - cogs
    op = gross - opex
    cap_total = sum(capital.values())
    rnd = lambda v: round(v, 2)  # noqa: E731
    return {
        "start": start.isoformat(), "end": end.isoformat(), "revenue": rnd(revenue), "cogs": rnd(cogs), "gross_profit": rnd(gross),
        "gross_margin_pct": round(100 * gross / revenue, 1) if revenue else None,
        "expenses": [{"key": k, "label": lab_, "amount": rnd(exp.get(k, 0))} for k, lab_ in (
            ("labor", "人工（工时）"), ("transportation", "运输费"), ("supplies", "生产材料 / 办公用品"), ("uncategorized", "日常开销（待分类）"),
            ("purchase_fees", "采购单上的税 / 运费"), ("other", "成本类采购里的杂费行"))],
        "opex": rnd(opex), "operating_profit": rnd(op), "operating_margin_pct": round(100 * op / revenue, 1) if revenue else None,
        "capital": [{"type": t, "amount": rnd(capital.get(t, 0))} for t in ("场地建设", "设备", "机器")], "capital_total": rnd(cap_total),
        "capital_items": sorted(cap_items, key=lambda x: x["date"]), "profit_after_capital": rnd(op - cap_total),
        "labor": {"hours": labor["total"]["hours"], "cost": labor["total"]["cost"], "ot": labor["total"]["ot"], "dt": labor["total"]["dt"]},
        "products": products, "unmatched_revenue": rnd(unmatched), "transit": transit_section(db, start, end, transit),
        "no_cost": {"count": len([x for x in products if x["basis"] == "none"]), "revenue": rnd(sum(x["revenue"] for x in products if x["basis"] == "none"))}, "purchases_into_stock": rnd(buy_in),
        "shipped_unsigned": {"count": len(unsigned), "amount": rnd(sum(x["amount"] for x in unsigned)), "items": unsigned[:50]},
        "settings": cfg,
    }


def transit_section(db: Session, start: date, end: date, items: list[dict]) -> dict:
    """转运代销（干柜干货、冻货、Vatee 相关）：单独记，不进 597 利润表、不分摊人工和费用。
    卖出去的：收入、已知成本（多半没有进价 = 0）；另外列这段时间转进 / 转出的数量（按对方地点）。"""
    whs = {w.id: w for w in db.query(Warehouse)}
    skus = {s.id: s for s in db.query(Sku)}
    moves = defaultdict(lambda: {"in": defaultdict(float), "out": defaultdict(float), "assets": 0, "transfers": set()})
    for t in db.query(Transfer).filter(Transfer.status != "cancelled"):
        d = local_day(t.created_at)
        if not d or not start <= d <= end:
            continue
        src, dst = whs.get(t.from_wh), whs.get(t.to_wh)
        if src and not src.tracked:
            m, way = moves[src.name], "in"
        elif dst and not dst.tracked:
            m, way = moves[dst.name], "out"
        else:
            continue  # 自己的仓库之间调拨，不算
        hit = False
        for l in db.query(TransferLine).filter_by(transfer_id=t.id):
            if segment_of(skus.get(l.sku_id)) != "transit":
                continue  # 597 自营的货（如多伦多来的香料）照常进库存，不列在这里
            m[way][l.sku_id] += l.qty_shipped if way == "out" else (l.qty_shipped or l.qty_requested)
            hit = True
        if t.assets:
            m["assets"] += len(t.assets)
            hit = True
        if hit:
            m["transfers"].add(t.code)
    fmt = lambda dd: [{"sku_id": k, "sku": skus[k].name if k in skus else "?", "unit": skus[k].base_unit if k in skus else "", "qty": round(v, 2)}  # noqa: E731
                      for k, v in sorted(dd.items(), key=lambda x: -x[1]) if v > 1e-9]
    rev = sum(x["revenue"] for x in items)
    cst = sum(x["cost"] for x in items)
    return {"label": SEGMENTS["transit"], "revenue": round(rev, 2), "cost": round(cst, 2), "gross": round(rev - cst, 2), "products": items,
            "no_cost_revenue": round(sum(x["revenue"] for x in items if x["basis"] == "none"), 2),
            "moves": [{"partner": k, "in": fmt(v["in"]), "out": fmt(v["out"]), "assets": v["assets"], "transfers": sorted(v["transfers"])}
                      for k, v in sorted(moves.items()) if v["transfers"]]}


def _range(start, end):
    s, e = _d(start), _d(end)
    if not s or not e:
        raise HTTPException(400, "日期格式需为 YYYY-MM-DD")
    if e < s or (e - s).days > 370:
        raise HTTPException(400, "日期范围需在一年以内")
    return s, e


@router.get("/profit")
def get_profit(start: str, end: str, u: User = Depends(current_user), db: Session = Depends(get_db)):
    require(u, "finance.view")
    return profit(db, *_range(start, end))


@router.get("/trend")
def trend(months: int = 6, u: User = Depends(current_user), db: Session = Depends(get_db)):
    """最近几个月每月：收入、原料成本、人工、经营利润、一次性投入。"""
    require(u, "finance.view")
    months = max(1, min(months, 24))
    t = datetime.now(SITE_TZ).date()
    out = []
    y, m = t.year, t.month
    for _ in range(months):
        s = date(y, m, 1)
        e = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
        p = profit(db, s, min(e, t))
        out.append({"month": f"{y}-{m:02d}", "transit_revenue": p["transit"]["revenue"], "revenue": p["revenue"], "cogs": p["cogs"], "labor": p["labor"]["cost"], "opex": p["opex"],
                    "operating_profit": p["operating_profit"], "capital_total": p["capital_total"]})
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return list(reversed(out))


class StdCostIn(BaseModel):
    std_cost: float | None = None  # 空 = 清除


@router.patch("/skus/{sid}/std-cost")
def set_std_cost(sid: str, body: StdCostIn, u: User = Depends(current_user), db: Session = Depends(get_db)):
    """参考成本：只在这个商品没有任何采购 / 生产记录时用（比如期初库存、转运来的货想按估价算）。"""
    require(u, "finance.view")
    from ..core import get_or_404
    s = get_or_404(db, Sku, sid, "商品不存在")
    if body.std_cost is not None and not 0 <= body.std_cost <= 100000:
        raise HTTPException(400, "参考成本需在 0-100000 之间")
    old = s.std_cost
    s.std_cost = body.std_cost
    audit(db, u, "sku.std_cost", "sku", s.id, std_cost=[old, body.std_cost])
    db.commit()
    return {"id": s.id, "std_cost": s.std_cost}


class SettingsIn(BaseModel):
    margin_alert_pct: float


@router.put("/settings")
def put_settings(body: SettingsIn, u: User = Depends(current_user), db: Session = Depends(get_db)):
    require(u, "finance.view")
    if not -100 <= body.margin_alert_pct <= 100:
        raise HTTPException(400, "毛利提醒线需在 -100% 到 100% 之间")
    s = db.get(AppSetting, "finance") or AppSetting(key="finance", value={})
    s.value, s.updated_by, s.updated_at = {**(s.value or {}), "margin_alert_pct": body.margin_alert_pct}, u.id, datetime.now(timezone.utc)
    db.merge(s)
    audit(db, u, "settings.finance", "setting", "finance", margin_alert_pct=body.margin_alert_pct)
    db.commit()
    return settings(db)
