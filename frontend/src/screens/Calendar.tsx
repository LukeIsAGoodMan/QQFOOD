import { useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { AlertTriangle, ChevronLeft, ChevronRight, Factory, Plus, Settings, ShoppingCart, Truck, PackageCheck, Wallet } from 'lucide-react'
import { get, patch, post, put } from '../lib/api'
import { num, skuLabel } from '../lib/fmt'
import { Badge, Empty, ErrorBox, Field, Modal, Spinner, errMsg, useLoad, useToast } from '../components/ui'

const TYPES: { key: string; label: string; icon: any; cls: string }[] = [
  { key: 'delivery', label: '送货', icon: Truck, cls: 'border-l-sky-500' },
  { key: 'production', label: '生产', icon: Factory, cls: 'border-l-emerald-500' },
  { key: 'buy', label: '订货', icon: ShoppingCart, cls: 'border-l-amber-500' },
  { key: 'arrival', label: '到货', icon: PackageCheck, cls: 'border-l-violet-500' },
  { key: 'payment', label: '付款', icon: Wallet, cls: 'border-l-rose-500' },
]
const T = Object.fromEntries(TYPES.map((x) => [x.key, x]))
const WEEK = ['日', '一', '二', '三', '四', '五', '六']
const money = (n: any) => `$${Number(n || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`

const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const parse = (s: string) => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d) }
const addDays = (s: string, n: number) => { const d = parse(s); d.setDate(d.getDate() + n); return iso(d) }
const monday = (s: string) => { const d = parse(s); d.setDate(d.getDate() - ((d.getDay() + 6) % 7)); return iso(d) }
const label = (s: string) => { const d = parse(s); return `${d.getMonth() + 1}/${d.getDate()} 周${WEEK[d.getDay()]}` }

export function CalendarScreen() {
  const toast = useToast()
  const nav = useNavigate()
  const [sp, setSp] = useSearchParams()
  const start = sp.get('start') || monday(iso(new Date()))
  const end = addDays(start, 13)
  const [show, setShow] = useState<Set<string>>(new Set(TYPES.map((x) => x.key)))
  const [dlg, setDlg] = useState<any>(null)
  const d = useLoad(() => get(`/api/calendar?start=${start}&end=${end}`), [start])
  const go = (s: string) => { const n = new URLSearchParams(sp); n.set('start', s); setSp(n, { replace: true }) }
  const toggle = (k: string) => { const n = new Set(show); n.has(k) ? n.delete(k) : n.add(k); setShow(n.size ? n : new Set(TYPES.map((x) => x.key))) }
  if (d.error) return <ErrorBox error={d.error} onRetry={d.reload} />
  if (!d.data) return <Spinner />
  const c = d.data
  const days: string[] = []
  for (let x = start; x <= end; x = addDays(x, 1)) days.push(x)
  const byDay: Record<string, any[]> = {}
  for (const e of c.events) if (show.has(e.type)) (byDay[e.date] ||= []).push(e)
  const counts = Object.fromEntries(TYPES.map((x) => [x.key, c.events.filter((e: any) => e.type === x.key).length]))
  const act = async (fn: () => Promise<any>, msg?: string) => { try { const r = await fn(); if (msg) toast(msg); d.reload(); return r } catch (e) { toast(errMsg(e), 'err') } }
  const buyDraft = async (e: any) => {
    const r = await act(() => post('/api/production/plan/purchase', { supplier: '待定', expected_date: e.need_date, items: [{ sku_id: e.sku_id, qty: e.suggest_qty, cases: e.suggest_cases }] }))
    if (r?.id) { toast(`已生成采购单草稿 ${r.code}，补上供应商和价格后提交`); nav(`/purchasing?po=${r.id}`) }
  }
  return (
    <div className="mx-auto max-w-3xl">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <h1 className="text-xl font-semibold">日历</h1>
        <div className="ml-auto flex items-center gap-1">
          <button className="btn-ghost btn-sm" aria-label="前两周" onClick={() => go(addDays(start, -14))}><ChevronLeft size={18} /></button>
          <button className="btn-secondary btn-sm" onClick={() => go(monday(iso(new Date())))}>本周</button>
          <button className="btn-ghost btn-sm" aria-label="后两周" onClick={() => go(addDays(start, 14))}><ChevronRight size={18} /></button>
          {c.can.schedule && <button className="btn-ghost btn-sm" aria-label="日历设置" onClick={() => setDlg({ type: 'settings' })}><Settings size={18} /></button>}
        </div>
      </div>
      <div className="mb-2 text-sm text-slate-500">{label(start)} – {label(end)}</div>
      <div className="mb-3 flex flex-wrap gap-1.5" role="group" aria-label="显示哪些">
        {TYPES.map((x) => (
          <button key={x.key} type="button" aria-pressed={show.has(x.key)} onClick={() => toggle(x.key)}
            className={`flex min-h-9 shrink-0 items-center gap-1 rounded-full border px-3 text-sm ${show.has(x.key) ? 'border-brand-600 bg-brand-600 text-white' : 'border-slate-200 bg-white text-slate-500'}`}>
            <x.icon size={14} />{x.label}<span className={show.has(x.key) ? 'text-white/80' : 'text-slate-400'}>{counts[x.key]}</span>
          </button>
        ))}
      </div>
      {(c.alerts.late_buys.length > 0 || c.alerts.unscheduled_orders > 0) && (
        <div className="mb-3 rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
          <div className="flex items-center gap-1 font-semibold"><AlertTriangle size={16} />要处理</div>
          {c.alerts.unscheduled_orders > 0 && <div>{c.alerts.unscheduled_orders} 张客户订单还有产品没排生产</div>}
          {c.alerts.late_buys.map((b: any) => <div key={b.sku_id + b.need_date}>订货已晚：{b.sku} 缺 {num(b.short)} {b.unit}，{b.need_date} 要用（到货要 {b.lead_days} 天）</div>)}
        </div>
      )}
      {c.can.schedule && <button className="btn-secondary mb-3" onClick={() => setDlg({ type: 'new', day: c.today >= start && c.today <= end ? c.today : start })}><Plus size={16} />排生产</button>}
      <div className="space-y-3">
        {days.map((day) => {
          const list = byDay[day] || []
          const isToday = day === c.today
          if (!list.length && !isToday) return null
          return (
            <section key={day} aria-label={label(day)}>
              <div className={`mb-1.5 flex items-center gap-2 text-sm font-semibold ${isToday ? 'text-brand-700' : day < c.today ? 'text-slate-400' : 'text-slate-700'}`}>
                {label(day)}{isToday && <Badge color="green">今天</Badge>}
              </div>
              <div className="space-y-2">
                {list.map((e: any) => <EventCard key={e.type + e.id} e={e} can={c.can} onOpen={(x: any) => setDlg(x)}
                  onSchedule={(id: string) => act(() => post('/api/calendar/schedules/from-order', { order_id: id }), '已排生产（送货前一天，可以改）')}
                  onBuy={buyDraft} onDone={(p: any) => act(() => patch(`/api/calendar/schedules/${p.id}`, { version: p.version, status: 'done' }), '已标记完成')}
                  onPO={(id: string) => nav(`/purchasing?po=${id}`)} />)}
                {!list.length && <div className="rounded-lg border border-dashed border-slate-200 p-3 text-center text-xs text-slate-400">今天没有安排</div>}
              </div>
            </section>
          )
        })}
        {!c.events.length && <Empty>这两周没有送货、生产、订货、到货或付款</Empty>}
      </div>
      <p className="mt-4 text-xs text-slate-400">订货提醒按 已排生产 × 配方 和 直接转卖的送货 倒推，扣掉现有库存和没到齐的采购单；最晚下单日 = 要用的日子 − 订货提前天数（商品上可单独设）。排生产只是计划，实际生产在「生产」页记，记了会自动标完成。</p>
      {dlg?.type === 'new' && <ScheduleDialog day={dlg.day} onClose={() => setDlg(null)} onSaved={() => { setDlg(null); d.reload() }} />}
      {dlg?.type === 'edit' && <ScheduleDialog item={dlg.item} onClose={() => setDlg(null)} onSaved={() => { setDlg(null); d.reload() }} />}
      {dlg?.type === 'lead' && <LeadDialog e={dlg.item} def={c.settings.lead_days} onClose={() => setDlg(null)} onSaved={() => { setDlg(null); d.reload() }} />}
      {dlg?.type === 'settings' && <SettingsDialog s={c.settings} onClose={() => setDlg(null)} onSaved={() => { setDlg(null); d.reload() }} />}
    </div>
  )
}

function EventCard({ e, can, onOpen, onSchedule, onBuy, onDone, onPO }: any) {
  const t = T[e.type]
  return (
    <div role="group" aria-label={e.title} className={`card border-l-4 p-3 text-sm ${t.cls}`}>
      <div className="flex flex-wrap items-center gap-2">
        <t.icon size={16} className="shrink-0 text-slate-500" />
        <span className="font-medium">{e.title}</span>
        {e.type === 'delivery' && <>{e.site && <span className="text-xs text-slate-500">{e.site}</span>}
          {e.overdue ? <Badge color="red">逾期未送完</Badge> : e.owing ? <Badge color="blue">待送</Badge> : <Badge color="green">已送完</Badge>}</>}
        {e.type === 'production' && (e.status === 'done' ? <Badge color="green">已完成</Badge> : e.overdue ? <Badge color="red">过了日子还没做</Badge> : <Badge color="blue">已排</Badge>)}
        {e.type === 'buy' && (e.late ? <Badge color="red">已晚</Badge> : <Badge color="yellow">最晚这天下单</Badge>)}
        {(e.type === 'arrival' || e.type === 'payment') && e.overdue && <Badge color="red">逾期</Badge>}
        {e.type === 'payment' && <span className="ml-auto font-semibold">{money(e.amount)}</span>}
      </div>
      {e.type === 'delivery' && (
        <>
          <ul className="mt-1.5 space-y-0.5 text-xs text-slate-600">
            {e.lines.map((l: any, i: number) => <li key={i}>{l.sku || l.description}：{num(l.qty)} {l.unit}{l.shipped > 0 && `（已发 ${num(l.shipped)}，还差 ${num(l.remaining)}）`}</li>)}
          </ul>
          {e.unscheduled.length > 0 && (
            <div className="mt-2 flex flex-wrap items-center gap-2 rounded bg-amber-50 p-2 text-xs text-amber-900">
              <span>还没排生产：{e.unscheduled.map((x: any) => `${x.sku} ${num(x.qty)} ${x.unit}`).join('、')}</span>
              {can.schedule && <button className="btn-primary btn-sm ml-auto" onClick={() => onSchedule(e.id)}>排生产</button>}
            </div>
          )}
        </>
      )}
      {e.type === 'production' && (
        <>
          <div className="mt-1 text-xs text-slate-600">{num(e.qty)} {e.unit}{e.boxes && ` · 约 ${e.boxes} 箱`}{e.po_no && ` · PO ${e.po_no}`}{e.note && ` · ${e.note}`}</div>
          {e.inputs.length > 0 && e.status !== 'done' && <div className="mt-1 text-xs text-slate-500">要用：{e.inputs.map((x: any) => `${x.name} ${num(x.need)} ${x.unit}`).join('、')}</div>}
          {can.schedule && e.status === 'planned' && (
            <div className="mt-2 flex gap-2">
              <button className="btn-secondary btn-sm" onClick={() => onOpen({ type: 'edit', item: e })}>改</button>
              <button className="btn-ghost btn-sm" onClick={() => onDone(e)}>标记完成</button>
            </div>
          )}
        </>
      )}
      {e.type === 'buy' && (
        <>
          <div className="mt-1 text-xs text-slate-600">缺 <b>{num(e.short)} {e.unit}</b>{e.suggest_cases ? `，建议买 ${e.suggest_cases} 箱（${num(e.suggest_qty)} ${e.unit}）` : ''} · {e.need_date} 要用 · 到货要 {e.lead_days} 天</div>
          <div className="mt-0.5 text-xs text-slate-400">用于：{e.for.join('；')}</div>
          <div className="mt-2 flex flex-wrap gap-2">
            {can.buy && <button className="btn-primary btn-sm" onClick={() => onBuy(e)}><ShoppingCart size={14} />生成采购单草稿</button>}
            {can.buy && <button className="btn-ghost btn-sm" onClick={() => onOpen({ type: 'lead', item: e })}>改到货天数</button>}
          </div>
        </>
      )}
      {e.type === 'arrival' && (
        <button className="mt-1 block w-full text-left text-xs text-slate-600" onClick={() => onPO(e.id)}>
          <span className="font-mono text-brand-700 underline">{e.code}</span> · {e.lines.map((l: any) => `${l.name} ${num(l.open)} ${l.unit}`).join('、')}
        </button>
      )}
      {e.type === 'payment' && (
        <button className="mt-1 inline-flex min-h-9 items-center text-xs" onClick={() => onPO(e.id)}><span className="font-mono text-brand-700 underline">{e.code}</span></button>
      )}
    </div>
  )
}

function ScheduleDialog({ day, item, onClose, onSaved }: { day?: string; item?: any; onClose: () => void; onSaved: () => void }) {
  const toast = useToast()
  const setup = useLoad(() => (item ? Promise.resolve(null) : get('/api/production/setup')), [])
  const [f, setF] = useState<any>(item ? { day: item.date, qty: String(item.qty), note: item.note || '' } : { day, sku_id: '', qty: '', note: '' })
  const save = async () => {
    try {
      if (item) await patch(`/api/calendar/schedules/${item.id}`, { version: item.version, day: f.day, qty: Number(f.qty), note: f.note })
      else await post('/api/calendar/schedules', { day: f.day, sku_id: f.sku_id, qty: Number(f.qty), note: f.note })
      onSaved()
    } catch (e) { toast(errMsg(e), 'err') }
  }
  const cancel = async () => {
    try { await patch(`/api/calendar/schedules/${item.id}`, { version: item.version, status: 'cancelled' }); onSaved() } catch (e) { toast(errMsg(e), 'err') }
  }
  const recipes = new Set((setup.data?.recipes || []).map((r: any) => r.output_sku_id))
  const skus = (setup.data?.skus || []).slice().sort((a: any, b: any) => Number(recipes.has(b.id)) - Number(recipes.has(a.id)))
  return (
    <Modal open onClose={onClose} title={item ? `改排产：${item.sku}` : '排生产'}
      footer={<>{item && <button className="btn-ghost text-red-600" onClick={cancel}>取消这次生产</button>}<button className="btn-primary" disabled={!f.day || !(Number(f.qty) > 0) || (!item && !f.sku_id)} onClick={save}>保存</button></>}>
      <div className="space-y-3">
        <Field label="哪天做"><input className="input" type="date" value={f.day} onChange={(e) => setF({ ...f, day: e.target.value })} /></Field>
        {!item && <Field label="产品"><select className="input" value={f.sku_id} onChange={(e) => setF({ ...f, sku_id: e.target.value })}>
          <option value="">选产品</option>{skus.map((s: any) => <option key={s.id} value={s.id}>{skuLabel(s)}{recipes.has(s.id) ? '' : '（没设配方）'}</option>)}</select></Field>}
        <Field label={`做多少${item ? `（${item.unit}）` : '（产品基本单位，如 磅）'}`}><input className="input" type="number" inputMode="decimal" value={f.qty} onChange={(e) => setF({ ...f, qty: e.target.value })} /></Field>
        <Field label="备注"><input className="input" value={f.note} onChange={(e) => setF({ ...f, note: e.target.value })} /></Field>
        <p className="text-xs text-slate-400">排生产只是计划，不改库存；有配方的产品会按出成率算出要用多少原料，缺的会出现在「订货」。</p>
      </div>
    </Modal>
  )
}

function LeadDialog({ e, def, onClose, onSaved }: { e: any; def: number; onClose: () => void; onSaved: () => void }) {
  const toast = useToast()
  const [v, setV] = useState(String(e.lead_days))
  const save = async (val: number | null) => { try { await patch(`/api/calendar/skus/${e.sku_id}/lead-days`, { lead_days: val }); onSaved() } catch (x) { toast(errMsg(x), 'err') } }
  return (
    <Modal open onClose={onClose} title={`${e.sku}：订货到货要几天`} footer={<><button className="btn-ghost" onClick={() => save(null)}>用默认（{def} 天）</button><button className="btn-primary" onClick={() => save(Number(v))}>保存</button></>}>
      <Field label="下单到货的天数"><input className="input" type="number" inputMode="numeric" value={v} onChange={(x) => setV(x.target.value)} /></Field>
    </Modal>
  )
}

function SettingsDialog({ s, onClose, onSaved }: { s: any; onClose: () => void; onSaved: () => void }) {
  const toast = useToast()
  const [f, setF] = useState({ lead_days: String(s.lead_days), make_days_before: String(s.make_days_before) })
  const save = async () => { try { await put('/api/calendar/settings', { lead_days: Number(f.lead_days), make_days_before: Number(f.make_days_before) }); onSaved() } catch (e) { toast(errMsg(e), 'err') } }
  return (
    <Modal open onClose={onClose} title="日历设置" footer={<button className="btn-primary" onClick={save}>保存</button>}>
      <div className="space-y-3">
        <Field label="默认订货提前天数（下单到货要几天；商品上可单独设）"><input className="input" type="number" inputMode="numeric" value={f.lead_days} onChange={(e) => setF({ ...f, lead_days: e.target.value })} /></Field>
        <Field label="一键排生产：送货前几天做"><input className="input" type="number" inputMode="numeric" value={f.make_days_before} onChange={(e) => setF({ ...f, make_days_before: e.target.value })} /></Field>
      </div>
    </Modal>
  )
}
