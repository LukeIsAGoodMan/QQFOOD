import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ChevronLeft, ChevronRight, Plus } from 'lucide-react'
import { get, patch, post } from '../lib/api'
import { useAuth } from '../lib/auth'
import { Badge, Empty, Field, Modal, Segmented, Spinner, errMsg, useLoad, useToast } from '../components/ui'

const money = (n: any) => `$${Number(n || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const parse = (s: string) => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d) }
const addDays = (s: string, n: number) => { const d = parse(s); d.setDate(d.getDate() + n); return iso(d) }
const monday = (s: string) => { const d = parse(s); d.setDate(d.getDate() - ((d.getDay() + 6) % 7)); return iso(d) }
const WEEK = ['日', '一', '二', '三', '四', '五', '六']
const label = (s: string) => { const d = parse(s); return `${d.getMonth() + 1}/${d.getDate()} 周${WEEK[d.getDay()]}` }

/** 和后端一样算：下班 − 上班 − 午饭；下班早于上班 = 跨夜。 */
function hoursOf(a: string, b: string, lunch: string) {
  const m = (v: string) => { const x = /^(\d{1,2}):(\d{2})$/.exec(v || ''); return x ? Number(x[1]) * 60 + Number(x[2]) : null }
  const x = m(a), y = m(b)
  if (x === null || y === null) return null
  const mins = (y <= x ? y + 1440 : y) - x - (Number(lunch) || 0)
  return mins > 0 ? Math.round((mins / 60) * 100) / 100 : null
}

export function LaborScreen() {
  const { can } = useAuth()
  const [sp, setSp] = useSearchParams()
  const tab = sp.get('tab') || 'day'
  if (!can('labor.manage')) return <div className="card p-6 text-sm text-slate-500">工时和工资只有老板、主管、财务可以看和录。</div>
  return (
    <div className="mx-auto max-w-3xl">
      <h1 className="mb-3 text-xl font-semibold">工时</h1>
      <Segmented value={tab} onChange={(k) => { const n = new URLSearchParams(sp); n.set('tab', k); setSp(n, { replace: true }) }}
        items={[{ key: 'day', label: '录工时' }, { key: 'summary', label: '汇总与人工' }, { key: 'workers', label: '工人' }]} />
      <div className="mt-3">{tab === 'day' ? <DaySheet /> : tab === 'summary' ? <Summary /> : <Workers />}</div>
    </div>
  )
}

function DaySheet() {
  const toast = useToast()
  const [day, setDay] = useState(iso(new Date()))
  const workers = useLoad(() => get('/api/labor/workers'), [])
  const entries = useLoad(() => get(`/api/labor/entries?start=${day}&end=${day}`), [day])
  const [rows, setRows] = useState<Record<string, any>>({})
  const [edit, setEdit] = useState<any>(null)
  useEffect(() => { setRows({}) }, [day])
  if (!workers.data || !entries.data) return <Spinner />
  const active = entries.data.filter((e: any) => e.status === 'active')
  const done = new Set(active.map((e: any) => e.worker_id))
  const todo = workers.data.filter((w: any) => !done.has(w.id))
  const row = (id: string) => rows[id] || { clock_in: '', clock_out: '', lunch_min: '30' }
  const set = (id: string, p: any) => setRows({ ...rows, [id]: { ...row(id), ...p } })
  const filled = todo.filter((w: any) => row(w.id).clock_in && row(w.id).clock_out)
  const save = async () => {
    try {
      const r = await post('/api/labor/entries/bulk', { day, rows: filled.map((w: any) => ({ worker_id: w.id, day, ...row(w.id), lunch_min: Number(row(w.id).lunch_min) || 0 })) })
      toast(`已保存 ${r.created.length} 人`); setRows({}); entries.reload()
    } catch (e) { toast(errMsg(e), 'err') }
  }
  return (
    <div>
      <div className="mb-3 flex items-center gap-2">
        <button className="btn-ghost btn-sm" aria-label="前一天" onClick={() => setDay(addDays(day, -1))}><ChevronLeft size={18} /></button>
        <input className="input w-auto" type="date" aria-label="日期" value={day} onChange={(e) => e.target.value && setDay(e.target.value)} />
        <button className="btn-ghost btn-sm" aria-label="后一天" onClick={() => setDay(addDays(day, 1))}><ChevronRight size={18} /></button>
        <span className="text-sm text-slate-500">{label(day)}</span>
      </div>
      {active.length > 0 && (
        <div className="mb-3 space-y-1.5">
          <div className="text-sm font-semibold">已录</div>
          {active.map((e: any) => (
            <button key={e.id} onClick={() => setEdit(e)} className="flex w-full items-center gap-2 rounded-lg border border-slate-200 bg-white p-2.5 text-left text-sm active:bg-slate-50">
              <span className="font-medium">{e.worker}</span>
              <span className="text-slate-500">{e.clock_in}–{e.clock_out}{e.overnight && '（跨夜）'} · 午饭 {e.lunch_min} 分</span>
              <span className="ml-auto font-semibold">{e.hours} 小时</span>
            </button>
          ))}
        </div>
      )}
      {todo.length > 0 ? (
        <div className="space-y-2">
          <div className="text-sm font-semibold">{active.length ? '还没录的' : '每人填上下班时间'}</div>
          {todo.map((w: any) => {
            const r = row(w.id)
            const h = hoursOf(r.clock_in, r.clock_out, r.lunch_min)
            return (
              <div key={w.id} role="group" aria-label={w.name} className="rounded-lg border border-slate-200 bg-white p-2.5">
                <div className="mb-1.5 flex items-center text-sm"><span className="font-medium">{w.name}</span><span className="ml-auto text-slate-500">{h !== null ? `${h} 小时` : '没上班就空着'}</span></div>
                <div className="grid grid-cols-[1fr_1fr_4.5rem] gap-2">
                  <label><span className="label">上班</span><input className="input px-2" type="time" value={r.clock_in} onChange={(e) => set(w.id, { clock_in: e.target.value })} /></label>
                  <label><span className="label">下班</span><input className="input px-2" type="time" value={r.clock_out} onChange={(e) => set(w.id, { clock_out: e.target.value })} /></label>
                  <label><span className="label">午饭分钟</span><input className="input px-2" type="number" inputMode="numeric" value={r.lunch_min} onChange={(e) => set(w.id, { lunch_min: e.target.value })} /></label>
                </div>
              </div>
            )
          })}
          <button className="btn-primary w-full sm:w-auto" disabled={!filled.length} onClick={save}>保存（{filled.length} 人）</button>
        </div>
      ) : workers.data.length ? <Empty>今天的都录好了</Empty> : <Empty>先在「工人」里加人和时薪</Empty>}
      <p className="mt-3 text-xs text-slate-400">工时 = 下班 − 上班 − 午饭（默认 30 分钟）。下班早于上班算跨夜。同一个人同一天的时间段不能重叠，防止重复录。</p>
      {edit && <EditEntry e={edit} onClose={() => setEdit(null)} onDone={() => { setEdit(null); entries.reload() }} />}
    </div>
  )
}

function EditEntry({ e, onClose, onDone }: { e: any; onClose: () => void; onDone: () => void }) {
  const toast = useToast()
  const [f, setF] = useState({ clock_in: e.clock_in, clock_out: e.clock_out, lunch_min: String(e.lunch_min), void_reason: '' })
  const h = hoursOf(f.clock_in, f.clock_out, f.lunch_min)
  const go = async (body: any) => { try { await patch(`/api/labor/entries/${e.id}`, { version: e.version, ...body }); onDone() } catch (x) { toast(errMsg(x), 'err') } }
  return (
    <Modal open onClose={onClose} title={`${e.worker} · ${label(e.day)}`}
      footer={<button className="btn-primary" disabled={h === null} onClick={() => go({ clock_in: f.clock_in, clock_out: f.clock_out, lunch_min: Number(f.lunch_min) || 0 })}>保存（{h ?? '—'} 小时）</button>}>
      <div className="space-y-3">
        <div className="grid grid-cols-[1fr_1fr_4.5rem] gap-2">
          <label><span className="label">上班</span><input className="input px-2" type="time" value={f.clock_in} onChange={(x) => setF({ ...f, clock_in: x.target.value })} /></label>
          <label><span className="label">下班</span><input className="input px-2" type="time" value={f.clock_out} onChange={(x) => setF({ ...f, clock_out: x.target.value })} /></label>
          <label><span className="label">午饭分钟</span><input className="input px-2" type="number" inputMode="numeric" value={f.lunch_min} onChange={(x) => setF({ ...f, lunch_min: x.target.value })} /></label>
        </div>
        <div className="text-xs text-slate-500">时薪按录入时的 {money(e.rate)}/小时（以后调薪不影响这一条）</div>
        <div className="flex gap-2 border-t pt-3">
          <input className="input" placeholder="录错了？写原因作废（不会删除）" value={f.void_reason} onChange={(x) => setF({ ...f, void_reason: x.target.value })} />
          <button className="btn-ghost shrink-0 text-red-600" disabled={!f.void_reason.trim()} onClick={() => go({ void_reason: f.void_reason })}>作废</button>
        </div>
      </div>
    </Modal>
  )
}

function Summary() {
  const [start, setStart] = useState(monday(iso(new Date())))
  const [span, setSpan] = useState('7')
  const end = span === 'month' ? iso(new Date(parse(start).getFullYear(), parse(start).getMonth() + 1, 0)) : addDays(start, Number(span) - 1)
  const d = useLoad(() => get(`/api/labor/summary?start=${start}&end=${end}`), [start, end])
  const [open, setOpen] = useState<string | null>(null)
  const shift = (dir: number) => {
    if (span === 'month') { const x = parse(start); setStart(iso(new Date(x.getFullYear(), x.getMonth() + dir, 1))) } else setStart(addDays(start, dir * Number(span)))
  }
  const setSpanFix = (k: string) => { setSpan(k); if (k === 'month') { const x = parse(start); setStart(iso(new Date(x.getFullYear(), x.getMonth(), 1))) } else setStart(monday(start)) }
  return (
    <div>
      <Segmented value={span} onChange={setSpanFix} items={[{ key: '7', label: '一周' }, { key: '14', label: '两周' }, { key: 'month', label: '一个月' }]} />
      <div className="my-3 flex items-center gap-2">
        <button className="btn-ghost btn-sm" aria-label="上一段" onClick={() => shift(-1)}><ChevronLeft size={18} /></button>
        <span className="text-sm">{label(start)} – {label(end)}</span>
        <button className="btn-ghost btn-sm" aria-label="下一段" onClick={() => shift(1)}><ChevronRight size={18} /></button>
      </div>
      {!d.data ? <Spinner /> : (
        <>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {[['人工合计', money(d.data.total.cost)], ['总工时', `${d.data.total.hours} 小时`], ['1.5 倍加班', `${d.data.total.ot} 小时`], ['2 倍', `${d.data.total.dt} 小时`]].map(([k, v]) => (
              <div key={k} className="card p-3"><div className="text-xs text-slate-500">{k}</div><div className="text-lg font-semibold">{v}</div></div>
            ))}
          </div>
          <div className="mt-3 space-y-2">
            {d.data.workers.map((w: any) => (
              <div key={w.worker_id} className="card p-3 text-sm">
                <button className="flex min-h-10 w-full items-center gap-2 text-left" onClick={() => setOpen(open === w.worker_id ? null : w.worker_id)}>
                  <span className="font-medium">{w.name}</span>
                  <span className="text-xs text-slate-500">{w.hours} 小时{w.ot > 0 && ` · 加班 ${w.ot}`}{w.dt > 0 && ` · 2 倍 ${w.dt}`}</span>
                  <span className="ml-auto font-semibold">{money(w.cost)}</span>
                </button>
                {open === w.worker_id && (
                  <table className="mt-2 w-full text-xs">
                    <thead><tr className="text-slate-400"><th className="text-left font-normal">日期</th><th className="text-right font-normal">工时</th><th className="text-right font-normal">正常</th><th className="text-right font-normal">1.5×</th><th className="text-right font-normal">2×</th><th className="text-right font-normal">人工</th></tr></thead>
                    <tbody>{w.days.map((x: any) => <tr key={x.day}><td>{label(x.day)}</td><td className="text-right">{x.hours}</td><td className="text-right">{x.regular}</td><td className="text-right">{x.ot || ''}</td><td className="text-right">{x.dt || ''}</td><td className="text-right">{money(x.cost)}</td></tr>)}</tbody>
                  </table>
                )}
              </div>
            ))}
            {!d.data.workers.length && <Empty>这段时间没有工时</Empty>}
          </div>
          <p className="mt-3 text-xs text-slate-400">按加州规则：每天超过 8 小时的部分 1.5 倍、超过 12 小时 2 倍；一周正常工时超过 40 小时的部分 1.5 倍；一周 7 天都上班，第 7 天前 8 小时 1.5 倍、之后 2 倍。工作周从周一算起。这是人工成本估算，不替代正式工资单。</p>
        </>
      )}
    </div>
  )
}

function Workers() {
  const toast = useToast()
  const [all, setAll] = useState(false)
  const list = useLoad(() => get(`/api/labor/workers${all ? '?include_inactive=true' : ''}`), [all])
  const [dlg, setDlg] = useState<any>(null)
  return (
    <div>
      <div className="mb-3 flex items-center gap-2">
        <button className="btn-primary" onClick={() => setDlg({})}><Plus size={16} />加工人</button>
        <label className="ml-auto flex items-center gap-2 text-sm"><input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />显示已离职</label>
      </div>
      {!list.data ? <Spinner /> : (
        <div className="space-y-2">
          {list.data.map((w: any) => (
            <button key={w.id} onClick={() => setDlg(w)} className="flex w-full items-center gap-2 rounded-lg border border-slate-200 bg-white p-3 text-left text-sm active:bg-slate-50">
              <span className="font-medium">{w.name}</span>{!w.active && <Badge>已离职</Badge>}{w.note && <span className="text-xs text-slate-500">{w.note}</span>}
              <span className="ml-auto font-semibold">{money(w.hourly_rate)}/小时</span>
            </button>
          ))}
          {!list.data.length && <Empty>还没有工人</Empty>}
        </div>
      )}
      {dlg && <WorkerDialog w={dlg} onClose={() => setDlg(null)} onDone={() => { setDlg(null); list.reload() }} toast={toast} />}
    </div>
  )
}

function WorkerDialog({ w, onClose, onDone, toast }: any) {
  const [f, setF] = useState({ name: w.name || '', hourly_rate: w.hourly_rate ? String(w.hourly_rate) : '', note: w.note || '' })
  const save = async (extra: any = {}) => {
    try {
      const body = { name: f.name, hourly_rate: Number(f.hourly_rate), note: f.note, ...extra }
      if (w.id) await patch(`/api/labor/workers/${w.id}`, body); else await post('/api/labor/workers', body)
      onDone()
    } catch (e) { toast(errMsg(e), 'err') }
  }
  return (
    <Modal open onClose={onClose} title={w.id ? `编辑 ${w.name}` : '加工人'}
      footer={<>{w.id && <button className="btn-ghost text-red-600" onClick={() => save({ active: !w.active })}>{w.active ? '离职（停用）' : '恢复在职'}</button>}
        <button className="btn-primary" disabled={!f.name.trim() || !(Number(f.hourly_rate) > 0)} onClick={() => save()}>保存</button></>}>
      <div className="space-y-3">
        <Field label="名字"><input className="input" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
        <Field label="时薪（美元 / 小时）" hint={w.id ? '调薪只影响之后新录的工时' : undefined}><input className="input" type="number" inputMode="decimal" value={f.hourly_rate} onChange={(e) => setF({ ...f, hourly_rate: e.target.value })} /></Field>
        <Field label="备注"><input className="input" placeholder="如 切配、司机" value={f.note} onChange={(e) => setF({ ...f, note: e.target.value })} /></Field>
      </div>
    </Modal>
  )
}
