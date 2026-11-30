"""工人工时：主管 / 老板录上下班时间，按时薪 + 加州加班规则算人工。

工时 = 下班 − 上班 − 午饭（默认 30 分钟，可改）；下班早于上班 = 跨夜。
加州加班（每个工作周从周一算起）：
- 每天：前 8 小时正常；8–12 小时 1.5 倍；超过 12 小时 2 倍
- 每周：正常工时累计超过 40 小时的部分改按 1.5 倍
- 一周 7 天都上班：第 7 天前 8 小时 1.5 倍，超过 8 小时 2 倍
人工 = 时薪 ×（正常 + 1.5 × 加班 + 2 × 双倍）。这是成本估算，不替代正式工资单（餐歇补偿等另算）。
时薪记在每条工时上：以后调薪不改历史。
"""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..core import audit, current_user, get_or_404, require
from ..db import get_db
from ..models import TimeEntry, User, Worker

router = APIRouter(prefix="/api/labor", tags=["labor"])
DAILY_REG, DAILY_DT, WEEKLY_REG = 8.0, 12.0, 40.0


def _now():
    return datetime.now(timezone.utc)


def _day(v: str) -> date:
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        raise HTTPException(400, "日期格式需为 YYYY-MM-DD")


def _hm(v: str) -> int:
    try:
        h, m = str(v).strip().split(":")[:2]
        h, m = int(h), int(m)
        assert 0 <= h <= 23 and 0 <= m <= 59
        return h * 60 + m
    except Exception:
        raise HTTPException(400, f"时间「{v}」格式需为 HH:MM（24 小时制，如 07:30、16:00）")


def calc_hours(clock_in: str, clock_out: str, lunch_min: int) -> float:
    a, b = _hm(clock_in), _hm(clock_out)
    if b <= a:
        b += 24 * 60  # 跨夜
    if lunch_min < 0 or lunch_min > 240:
        raise HTTPException(400, "午饭分钟数需在 0-240 之间")
    mins = b - a - lunch_min
    if mins <= 0:
        raise HTTPException(400, "扣掉午饭后工时需大于 0")
    if mins > 20 * 60:
        raise HTTPException(400, "一段工时超过 20 小时，请核对上下班时间")
    return round(mins / 60, 2)


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def split_week(days: dict[date, float]) -> dict[date, dict]:
    """一个工作周（周一起）的每天工时 → 每天 正常 / 1.5 倍 / 2 倍 工时（加州规则）。"""
    seventh = len([d for d, h in days.items() if h > 0]) == 7
    out, week_reg = {}, 0.0
    for d in sorted(days):
        h = days[d]
        if seventh and d.weekday() == 6:
            reg, ot, dt = 0.0, min(h, DAILY_REG), max(h - DAILY_REG, 0.0)
        else:
            reg, ot, dt = min(h, DAILY_REG), min(max(h - DAILY_REG, 0.0), DAILY_DT - DAILY_REG), max(h - DAILY_DT, 0.0)
        over = max(week_reg + reg - WEEKLY_REG, 0.0)  # 一周正常工时超过 40 → 超出部分改 1.5 倍
        reg -= over
        ot += over
        week_reg += reg
        out[d] = {"hours": round(h, 2), "regular": round(reg, 2), "ot": round(ot, 2), "dt": round(dt, 2)}
    return out


def compute(db: Session, start: date, end: date, worker_id: str | None = None) -> dict:
    """[start, end] 的工时与人工。加班按完整工作周算（往前往后补到周一 / 周日），只报范围内的天。"""
    w0, w1 = monday(start), monday(end) + timedelta(days=6)
    q = db.query(TimeEntry).filter(TimeEntry.status == "active", TimeEntry.day >= w0.isoformat(), TimeEntry.day <= w1.isoformat())
    if worker_id:
        q = q.filter_by(worker_id=worker_id)
    per: dict[str, dict[date, list]] = defaultdict(lambda: defaultdict(list))
    for e in q:
        per[e.worker_id][_day(e.day)].append(e)
    workers = {w.id: w for w in db.query(Worker)}
    rows, by_day = [], defaultdict(lambda: {"hours": 0.0, "cost": 0.0})
    tot = {"hours": 0.0, "regular": 0.0, "ot": 0.0, "dt": 0.0, "cost": 0.0}
    for wid, days in per.items():
        weeks = defaultdict(dict)
        for d, es in days.items():
            weeks[monday(d)][d] = sum(e.hours for e in es)
        r = {"worker_id": wid, "name": workers[wid].name if wid in workers else "?", "hours": 0.0, "regular": 0.0, "ot": 0.0, "dt": 0.0,
             "cost": 0.0, "days": []}
        for wk, hs in sorted(weeks.items()):
            for d, sp in split_week(hs).items():
                if not start <= d <= end:
                    continue
                es = days[d]
                # 当天可能有几段、时薪可能不同：按工时加权平均时薪
                rate = sum(e.hours * e.rate for e in es) / max(sum(e.hours for e in es), 1e-9)
                cost = round(rate * (sp["regular"] + 1.5 * sp["ot"] + 2 * sp["dt"]), 2)
                r["days"].append({"day": d.isoformat(), **sp, "rate": round(rate, 2), "cost": cost})
                for k in ("hours", "regular", "ot", "dt"):
                    r[k] += sp[k]
                r["cost"] += cost
                by_day[d.isoformat()]["hours"] += sp["hours"]
                by_day[d.isoformat()]["cost"] += cost
        if not r["days"]:
            continue
        for k in ("hours", "regular", "ot", "dt", "cost"):
            r[k] = round(r[k], 2)
            tot[k] += r[k]
        rows.append(r)
    rows.sort(key=lambda x: x["name"])
    return {"start": start.isoformat(), "end": end.isoformat(), "workers": rows, "total": {k: round(v, 2) for k, v in tot.items()},
            "by_day": {k: {"hours": round(v["hours"], 2), "cost": round(v["cost"], 2)} for k, v in sorted(by_day.items())}}


def labor_cost(db: Session, start: date, end: date) -> float:
    return compute(db, start, end)["total"]["cost"]


# ---------- 工人 ----------
def worker_out(w: Worker):
    return {"id": w.id, "name": w.name, "hourly_rate": w.hourly_rate, "active": w.active, "note": w.note}


@router.get("/workers")
def list_workers(include_inactive: bool = False, u: User = Depends(current_user), db: Session = Depends(get_db)):
    require(u, "labor.manage")
    q = db.query(Worker)
    if not include_inactive:
        q = q.filter(Worker.active.isnot(False))
    return [worker_out(w) for w in q.order_by(Worker.name)]


class WorkerIn(BaseModel):
    name: str
    hourly_rate: float
    note: str = ""


@router.post("/workers")
def add_worker(body: WorkerIn, u: User = Depends(current_user), db: Session = Depends(get_db)):
    require(u, "labor.manage")
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "请写名字")
    if not 0 < body.hourly_rate <= 500:
        raise HTTPException(400, "时薪需在 0-500 美元之间")
    if db.query(Worker).filter(Worker.name == name, Worker.active.isnot(False)).first():
        raise HTTPException(409, f"已有在职工人「{name}」")
    w = Worker(name=name, hourly_rate=round(body.hourly_rate, 2), note=body.note.strip()[:300], created_by=u.id)
    db.add(w)
    db.flush()
    audit(db, u, "worker.created", "worker", w.id, name=name, rate=w.hourly_rate)
    db.commit()
    return worker_out(w)


class WorkerPatch(BaseModel):
    name: str | None = None
    hourly_rate: float | None = None
    active: bool | None = None
    note: str | None = None


@router.patch("/workers/{wid}")
def edit_worker(wid: str, body: WorkerPatch, u: User = Depends(current_user), db: Session = Depends(get_db)):
    """改名、调薪（只影响之后新录的工时）、离职（停用，历史保留）。"""
    require(u, "labor.manage")
    w = get_or_404(db, Worker, wid, "工人不存在")
    diff = {}
    if body.name is not None and body.name.strip() and body.name.strip() != w.name:
        diff["name"] = [w.name, body.name.strip()]
        w.name = body.name.strip()
    if body.hourly_rate is not None and body.hourly_rate != w.hourly_rate:
        if not 0 < body.hourly_rate <= 500:
            raise HTTPException(400, "时薪需在 0-500 美元之间")
        diff["hourly_rate"] = [w.hourly_rate, round(body.hourly_rate, 2)]
        w.hourly_rate = round(body.hourly_rate, 2)
    if body.active is not None and body.active != w.active:
        diff["active"] = [w.active, body.active]
        w.active = body.active
    if body.note is not None and body.note.strip() != w.note:
        diff["note"] = [w.note, body.note.strip()[:300]]
        w.note = body.note.strip()[:300]
    if diff:
        w.updated_at = _now()
        audit(db, u, "worker.updated", "worker", w.id, **diff)
        db.commit()
    return worker_out(w)


# ---------- 工时 ----------
def entry_out(e: TimeEntry, names=None):
    return {"id": e.id, "worker_id": e.worker_id, "worker": (names or {}).get(e.worker_id), "day": e.day, "clock_in": e.clock_in,
            "clock_out": e.clock_out, "lunch_min": e.lunch_min, "hours": e.hours, "rate": e.rate, "note": e.note, "status": e.status,
            "void_reason": e.void_reason, "version": e.version, "overnight": _hm(e.clock_out) <= _hm(e.clock_in)}


@router.get("/entries")
def list_entries(start: str, end: str, worker_id: str | None = None, u: User = Depends(current_user), db: Session = Depends(get_db)):
    require(u, "labor.manage")
    s, e = _day(start), _day(end)
    if (e - s).days > 93:
        raise HTTPException(400, "一次最多看 3 个月")
    q = db.query(TimeEntry).filter(TimeEntry.day >= s.isoformat(), TimeEntry.day <= e.isoformat())
    if worker_id:
        q = q.filter_by(worker_id=worker_id)
    names = {w.id: w.name for w in db.query(Worker)}
    return [entry_out(x, names) for x in q.order_by(TimeEntry.day, TimeEntry.clock_in)]


class EntryIn(BaseModel):
    worker_id: str
    day: str
    clock_in: str
    clock_out: str
    lunch_min: int = 30
    note: str = ""


def _overlap(db, worker_id, day, a, b, exclude=None):
    """同一个人同一天的两段时间不能重叠（防重复录入）。"""
    for x in db.query(TimeEntry).filter_by(worker_id=worker_id, day=day, status="active"):
        if x.id == exclude:
            continue
        xa, xb = _hm(x.clock_in), _hm(x.clock_out)
        xb += 24 * 60 if xb <= xa else 0
        if a < xb and xa < b:
            raise HTTPException(409, f"和已录的 {x.clock_in}–{x.clock_out} 重叠了：是不是录过了？要改请直接改那一条")


def _add(db, u, body: EntryIn) -> TimeEntry:
    w = get_or_404(db, Worker, body.worker_id, "工人不存在")
    d = _day(body.day)
    if d > (datetime.now(timezone.utc) + timedelta(days=1)).date():
        raise HTTPException(400, "不能录将来的工时")
    hours = calc_hours(body.clock_in, body.clock_out, body.lunch_min)
    a, b = _hm(body.clock_in), _hm(body.clock_out)
    _overlap(db, w.id, d.isoformat(), a, b + (24 * 60 if b <= a else 0))
    e = TimeEntry(worker_id=w.id, day=d.isoformat(), clock_in=f"{a // 60:02d}:{a % 60:02d}", clock_out=f"{b // 60:02d}:{b % 60:02d}",
                  lunch_min=body.lunch_min, hours=hours, rate=w.hourly_rate, note=body.note.strip()[:300], created_by=u.id)
    db.add(e)
    db.flush()
    audit(db, u, "time.created", "time_entry", e.id, worker=w.name, day=e.day, hours=hours)
    return e


@router.post("/entries")
def add_entry(body: EntryIn, u: User = Depends(current_user), db: Session = Depends(get_db)):
    require(u, "labor.manage")
    e = _add(db, u, body)
    db.commit()
    return entry_out(e, {e.worker_id: db.get(Worker, e.worker_id).name})


class BulkIn(BaseModel):
    day: str
    rows: list[EntryIn]


@router.post("/entries/bulk")
def add_bulk(body: BulkIn, u: User = Depends(current_user), db: Session = Depends(get_db)):
    """一天一张表：所有人一次保存。任何一行有问题整张不保存，并指出是谁。"""
    require(u, "labor.manage")
    made = []
    names = {w.id: w.name for w in db.query(Worker)}
    for r in body.rows:
        r.day = body.day
        try:
            made.append(_add(db, u, r))
        except HTTPException as ex:
            db.rollback()
            raise HTTPException(ex.status_code, f"{names.get(r.worker_id, '?')}：{ex.detail}")
    db.commit()
    return {"created": [entry_out(e, names) for e in made]}


class EntryPatch(BaseModel):
    version: int
    clock_in: str | None = None
    clock_out: str | None = None
    lunch_min: int | None = None
    note: str | None = None
    void_reason: str | None = None  # 给了 = 作废这一条（录错了 / 重复）


@router.patch("/entries/{eid}")
def edit_entry(eid: str, body: EntryPatch, u: User = Depends(current_user), db: Session = Depends(get_db)):
    """改上下班时间 / 午饭（时薪保持录入时的）；作废要写原因，不删除。"""
    require(u, "labor.manage")
    e = get_or_404(db, TimeEntry, eid, "工时不存在")
    if body.version != e.version:
        raise HTTPException(409, "这条工时已被别人改过，请刷新")
    if e.status != "active":
        raise HTTPException(409, "已作废的工时不能再改")
    diff = {}
    if body.void_reason is not None:
        if not body.void_reason.strip():
            raise HTTPException(400, "作废需写原因")
        e.status, e.void_reason = "voided", body.void_reason.strip()[:300]
        diff["status"] = ["active", "voided"]
    else:
        ci, co = body.clock_in or e.clock_in, body.clock_out or e.clock_out
        lm = e.lunch_min if body.lunch_min is None else body.lunch_min
        hours = calc_hours(ci, co, lm)
        a, b = _hm(ci), _hm(co)
        _overlap(db, e.worker_id, e.day, a, b + (24 * 60 if b <= a else 0), exclude=e.id)
        for k, v in (("clock_in", f"{a // 60:02d}:{a % 60:02d}"), ("clock_out", f"{b // 60:02d}:{b % 60:02d}"), ("lunch_min", lm), ("hours", hours)):
            if getattr(e, k) != v:
                diff[k] = [getattr(e, k), v]
                setattr(e, k, v)
        if body.note is not None and body.note.strip() != e.note:
            diff["note"] = [e.note, body.note.strip()[:300]]
            e.note = body.note.strip()[:300]
    if diff:
        e.version += 1
        e.updated_by, e.updated_at = u.id, _now()
        audit(db, u, "time.updated", "time_entry", e.id, **diff)
        db.commit()
    return entry_out(e, {e.worker_id: db.get(Worker, e.worker_id).name})


@router.get("/summary")
def summary(start: str, end: str, worker_id: str | None = None, u: User = Depends(current_user), db: Session = Depends(get_db)):
    """一段时间（一周 / 两周 / 一个月）每人工时：正常、1.5 倍、2 倍，人工合计。"""
    require(u, "labor.manage")
    s, e = _day(start), _day(end)
    if e < s or (e - s).days > 93:
        raise HTTPException(400, "日期范围需在 3 个月以内")
    return compute(db, s, e, worker_id)
