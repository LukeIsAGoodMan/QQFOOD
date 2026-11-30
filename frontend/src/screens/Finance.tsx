import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { AlertTriangle, ChevronLeft, ChevronRight, Settings } from 'lucide-react'
import { get, patch, put } from '../lib/api'
import { useAuth } from '../lib/auth'
import { num } from '../lib/fmt'
import { Badge, Empty, Field, Modal, Segmented, Spinner, errMsg, useLoad, useToast } from '../components/ui'

const money = (n: any) => { const v = Number(n || 0); return `${v < 0 ? '−' : ''}$${Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` }
const pct = (v: any) => (v === null || v === undefined ? '—' : `${v}%`)
const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`

function period(kind: string, offset: number) {
  const now = new Date()
  if (kind === 'year') {
    const y = now.getFullYear() + offset
    return { start: `${y}-01-01`, end: offset === 0 ? iso(now) : `${y}-12-31`, label: `${y} 年${offset === 0 ? '（至今）' : ''}` }
  }
  const s = new Date(now.getFullYear(), now.getMonth() + offset, 1)
  const e = new Date(s.getFullYear(), s.getMonth() + 1, 0)
  return { start: iso(s), end: offset === 0 ? iso(now) : iso(e), label: `${s.getFullYear()} 年 ${s.getMonth() + 1} 月${offset === 0 ? '（至今）' : ''}` }
}

export function FinanceScreen() {
  const { can } = useAuth()
  const nav = useNavigate()
  const [kind, setKind] = useState('month')
  const [off, setOff] = useState(0)
  const [cfg, setCfg] = useState(false)
  const [std, setStd] = useState<any>(null)
  const p = period(kind, off)
  const d = useLoad(() => (can('finance.view') ? get(`/api/finance/profit?start=${p.start}&end=${p.end}`) : Promise.resolve(null)), [p.start, p.end])
  const tr = useLoad(() => (can('finance.view') ? get('/api/finance/trend?months=6') : Promise.resolve(null)), [])
  if (!can('finance.view')) return <div className="card p-6 text-sm text-slate-500">利润和成本只有老板和财务可以看。</div>
  const r = d.data
  return (
    <div className="mx-auto max-w-3xl">
      <div className="mb-3 flex items-center gap-2">
        <h1 className="text-xl font-semibold">财务</h1>
        <button className="btn-ghost btn-sm ml-auto" aria-label="财务设置" onClick={() => setCfg(true)}><Settings size={18} /></button>
      </div>
      <Segmented value={kind} onChange={(k) => { setKind(k); setOff(0) }} items={[{ key: 'month', label: '按月' }, { key: 'year', label: '按年' }]} />
      <div className="my-3 flex items-center gap-2">
        <button className="btn-ghost btn-sm" aria-label="上一段" onClick={() => setOff(off - 1)}><ChevronLeft size={18} /></button>
        <span className="text-sm font-medium">{p.label}</span>
        <button className="btn-ghost btn-sm" aria-label="下一段" disabled={off >= 0} onClick={() => setOff(off + 1)}><ChevronRight size={18} /></button>
      </div>
      {!r ? <Spinner /> : (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Tile k="597 收入（已签收）" v={money(r.revenue)} />
            <Tile k="毛利" v={money(r.gross_profit)} sub={`毛利率 ${pct(r.gross_margin_pct)}`} />
            <Tile k="经营利润" v={money(r.operating_profit)} sub={`利润率 ${pct(r.operating_margin_pct)}`} bad={r.operating_profit < 0} />
            <Tile k="扣一次性投入后" v={money(r.profit_after_capital)} sub={`投入 ${money(r.capital_total)}`} bad={r.profit_after_capital < 0} />
          </div>

          {r.no_cost.count > 0 && (
            <div className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
              <div className="flex items-center gap-1 font-semibold"><AlertTriangle size={16} />{r.no_cost.count} 个产品没有进价，成本按 0 算</div>
              <div className="text-xs">涉及收入 {money(r.no_cost.revenue)}，利润会偏高。多半是转运来的货或期初库存；想按估价算，在下面产品上点「设参考成本」。</div>
            </div>
          )}
          <section className="card p-3 sm:p-4" aria-label="利润表">
            <h2 className="mb-2 font-semibold">597 利润表</h2>
            <p className="mb-1 text-xs text-slate-500">只算 597 自营：直接转卖的肉、菜、调料、叉烧针等，加上 597 自己加工的肉和菜。干柜干货、冻货、Vatee 相关的在下面「转运代销」单独看。</p>
            <Row k="收入" v={r.revenue} strong />
            <Row k="− 原料成本（卖出去的货）" v={-r.cogs} />
            <Row k="= 毛利" v={r.gross_profit} strong line />
            {r.expenses.filter((x: any) => x.amount).map((x: any) => <Row key={x.key} k={`− ${x.label}`} v={-x.amount} />)}
            <Row k="= 经营利润" v={r.operating_profit} strong line />
            {r.capital.filter((x: any) => x.amount).map((x: any) => <Row key={x.type} k={`− 一次性投入：${x.type}`} v={-x.amount} muted />)}
            <Row k="= 扣一次性投入后" v={r.profit_after_capital} strong line />
            <div className="mt-2 space-y-0.5 text-xs text-slate-500">
              <div>人工 {num(r.labor.hours)} 小时{r.labor.ot > 0 && `（加班 ${num(r.labor.ot)}${r.labor.dt > 0 ? `，2 倍 ${num(r.labor.dt)}` : ''}）`}，按时薪 + 加州加班算。</div>
              <div>本期买进库存的肉菜调料 {money(r.purchases_into_stock)}：进库存，卖出去才算成本。</div>
              {r.unmatched_revenue > 0 && <div className="text-amber-700">有 {money(r.unmatched_revenue)} 收入的订单行没对上商品，算不了成本。</div>}
            </div>
          </section>

          <section aria-label="每个产品">
            <h2 className="mb-2 font-semibold">597 每个产品赚多少</h2>
            <div className="space-y-2">
              {r.products.map((x: any) => (
                <div key={x.sku_id} className={`card p-3 text-sm ${x.review_price ? 'border-l-4 border-l-red-500' : ''}`}>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{x.sku}</span>
                    {x.review_price && <Badge color="red">毛利 {pct(x.margin_pct)}，考虑调价</Badge>}
                    {x.basis === 'none' && <Badge color="yellow">没有进价，成本记 0</Badge>}
                    {x.basis === 'manual' && <Badge color="blue">参考成本</Badge>}
                    <span className={`ml-auto font-semibold ${x.profit < 0 ? 'text-red-600' : ''}`}>{money(x.profit)}</span>
                  </div>
                  <div className="mt-1 grid grid-cols-3 gap-1 text-center text-xs">
                    <div className="rounded bg-slate-50 py-1"><div className="text-slate-400">卖出</div><div className="font-semibold">{num(x.qty)} {x.unit}</div></div>
                    <div className="rounded bg-slate-50 py-1"><div className="text-slate-400">收入 / 成本</div><div className="font-semibold">{money(x.revenue)} / {money(x.cost)}</div></div>
                    <div className="rounded bg-slate-50 py-1"><div className="text-slate-400">毛利率</div><div className="font-semibold">{pct(x.margin_pct)}</div></div>
                  </div>
                  <div className="mt-1 text-xs text-slate-500">每{x.unit}：卖 {money(x.unit_price)} · 成本 {money(x.unit_cost)} · 赚 {money(x.unit_profit)}　<span className="text-slate-400">成本依据：{x.basis_label}</span>
                    {['none', 'manual'].includes(x.basis) && <button className="btn-ghost btn-sm ml-1 text-brand-700" onClick={() => setStd(x)}>设参考成本</button>}</div>
                </div>
              ))}
              {!r.products.length && <Empty>这段时间没有签收的送货</Empty>}
            </div>
            <p className="mt-2 text-xs text-slate-400">原料成本 = 卖出数量 × 单位成本；自己做的产品单位成本 = 投入原料成本 ÷ 产出（损耗已算进去）。人工没有分到每个产品，只算在总利润里。低于毛利提醒线（{r.settings.margin_alert_pct}%）的标红。</p>
          </section>

          <section className="card p-3 text-sm sm:p-4" aria-label="转运代销">
            <h2 className="font-semibold">转运代销（干柜干货 / 冻货 / Vatee）</h2>
            <p className="text-xs text-slate-500">单独记，不进 597 利润表，不分摊人工和费用。大多没有进价（成本按 0）。</p>
            <div className="mt-2 grid grid-cols-3 gap-1 text-center text-xs">
              {[['卖出收入', r.transit.revenue], ['已知成本', r.transit.cost], ['差额', r.transit.gross]].map(([k, v]: any) => (
                <div key={k} className="rounded bg-slate-50 py-1.5"><div className="text-slate-400">{k}</div><div className="font-semibold">{money(v)}</div></div>
              ))}
            </div>
            {r.transit.products.length > 0 && <div className="mt-2 space-y-1">{r.transit.products.map((x: any) => (
              <div key={x.sku_id} className="flex flex-wrap gap-x-2 border-t pt-1 text-xs"><span className="font-medium">{x.sku}</span><span className="text-slate-500">卖 {num(x.qty)} {x.unit}</span>
                <span className="ml-auto">{money(x.revenue)}{x.basis !== 'none' && ` · 成本 ${money(x.cost)}`}</span></div>
            ))}</div>}
            {r.transit.moves.length > 0 && <div className="mt-3">
              <div className="text-xs font-semibold text-slate-600">这段时间转进 / 转出</div>
              {r.transit.moves.map((m: any) => (
                <div key={m.partner} className="mt-1 rounded bg-slate-50 p-2 text-xs">
                  <div className="font-medium">{m.partner} <span className="font-normal text-slate-400">{m.transfers.join('、')}</span></div>
                  {m.in.length > 0 && <div>转进：{m.in.map((x: any) => `${x.sku} ${num(x.qty)} ${x.unit}`).join('、')}</div>}
                  {m.out.length > 0 && <div>转出：{m.out.map((x: any) => `${x.sku} ${num(x.qty)} ${x.unit}`).join('、')}</div>}
                  {m.assets > 0 && <div className="text-slate-500">另有设备 / 机器等 {m.assets} 件（记在场地与物资）</div>}
                </div>
              ))}
            </div>}
            {!r.transit.products.length && !r.transit.moves.length && <div className="mt-2 text-xs text-slate-400">这段时间没有</div>}
          </section>

          {r.shipped_unsigned.count > 0 && (
            <section className="card p-3 text-sm" aria-label="已发未签收">
              <div className="flex items-center gap-2 font-semibold"><AlertTriangle size={16} className="text-amber-600" />已发出、客户还没签收：{r.shipped_unsigned.count} 张 {money(r.shipped_unsigned.amount)}</div>
              <p className="text-xs text-slate-500">签收后才算收入。去订单里「确认本次送货完成」。</p>
              <div className="mt-1 space-y-0.5 text-xs">{r.shipped_unsigned.items.map((x: any) => <div key={x.id}>{x.code} · PO {x.po_no} · {x.shipped_on} 发出 · {money(x.amount)}</div>)}</div>
              <button className="btn-secondary btn-sm mt-2" onClick={() => nav('/orders')}>去订单</button>
            </section>
          )}

          {r.capital_items.length > 0 && (
            <section className="card p-3 text-sm" aria-label="一次性投入">
              <h2 className="mb-1 font-semibold">一次性投入（场地建设 / 设备 / 机器）</h2>
              {r.capital_items.map((x: any, i: number) => (
                <div key={i} className="flex gap-2 border-t py-1.5 text-xs first:border-t-0"><span>{x.date}</span><span>{x.item}</span><Badge>{x.type}</Badge><span className="ml-auto font-semibold">{money(x.amount)}</span></div>
              ))}
            </section>
          )}
        </div>
      )}
      {tr.data && (
        <section className="card mt-4 p-3 text-sm" aria-label="最近 6 个月">
          <h2 className="mb-2 font-semibold">最近 6 个月（597；转运代销只列收入）</h2>
          <table className="w-full text-xs">
            <thead><tr className="text-slate-400"><th className="text-left font-normal">月份</th><th className="text-right font-normal">收入</th><th className="text-right font-normal">原料</th><th className="text-right font-normal">人工</th><th className="text-right font-normal">经营利润</th><th className="text-right font-normal">转运代销</th></tr></thead>
            <tbody>{tr.data.map((x: any) => (
              <tr key={x.month} className="border-t"><td className="py-1.5">{x.month}</td><td className="text-right">{money(x.revenue)}</td><td className="text-right">{money(x.cogs)}</td><td className="text-right">{money(x.labor)}</td>
                <td className={`text-right font-semibold ${x.operating_profit < 0 ? 'text-red-600' : ''}`}>{money(x.operating_profit)}</td><td className="text-right text-slate-500">{money(x.transit_revenue)}</td></tr>
            ))}</tbody>
          </table>
        </section>
      )}
      {std && <StdCost x={std} onClose={() => setStd(null)} onSaved={() => { setStd(null); d.reload() }} />}
      {cfg && r && <FinanceSettings cur={r.settings.margin_alert_pct} onClose={() => setCfg(false)} onSaved={() => { setCfg(false); d.reload() }} />}
    </div>
  )
}

function Tile({ k, v, sub, bad }: { k: string; v: string; sub?: string; bad?: boolean }) {
  return <div className="card p-3"><div className="text-xs text-slate-500">{k}</div><div className={`text-lg font-semibold ${bad ? 'text-red-600' : ''}`}>{v}</div>{sub && <div className="text-[11px] text-slate-400">{sub}</div>}</div>
}

function Row({ k, v, strong, line, muted }: { k: string; v: number; strong?: boolean; line?: boolean; muted?: boolean }) {
  return (
    <div className={`flex items-baseline gap-2 py-1 text-sm ${line ? 'border-t' : ''} ${muted ? 'text-slate-500' : ''}`}>
      <span className={strong ? 'font-semibold' : ''}>{k}</span>
      <span className={`ml-auto tabular-nums ${strong ? 'font-semibold' : ''} ${v < 0 && strong ? 'text-red-600' : ''}`}>{money(v)}</span>
    </div>
  )
}

function FinanceSettings({ cur, onClose, onSaved }: { cur: number; onClose: () => void; onSaved: () => void }) {
  const toast = useToast()
  const [v, setV] = useState(String(cur))
  const save = async () => { try { await put('/api/finance/settings', { margin_alert_pct: Number(v) }); onSaved() } catch (e) { toast(errMsg(e), 'err') } }
  return (
    <Modal open onClose={onClose} title="财务设置" footer={<button className="btn-primary" onClick={save}>保存</button>}>
      <Field label="毛利提醒线（%）：产品毛利率低于这个就标红，提示考虑调价"><input className="input" type="number" inputMode="decimal" value={v} onChange={(e) => setV(e.target.value)} /></Field>
    </Modal>
  )
}

function StdCost({ x, onClose, onSaved }: { x: any; onClose: () => void; onSaved: () => void }) {
  const toast = useToast()
  const [v, setV] = useState(x.basis === 'manual' ? String(x.unit_cost) : '')
  const save = async (val: number | null) => { try { await patch(`/api/finance/skus/${x.sku_id}/std-cost`, { std_cost: val }); onSaved() } catch (e) { toast(errMsg(e), 'err') } }
  return (
    <Modal open onClose={onClose} title={`${x.sku}：参考成本`}
      footer={<>{x.basis === 'manual' && <button className="btn-ghost" onClick={() => save(null)}>清除（按 0 算）</button>}<button className="btn-primary" disabled={v === ''} onClick={() => save(Number(v))}>保存</button></>}>
      <div className="space-y-2">
        <Field label={`每${x.unit}成本（美元）`}><input className="input" type="number" inputMode="decimal" value={v} onChange={(e) => setV(e.target.value)} /></Field>
        <p className="text-xs text-slate-500">只在这个商品没有任何采购、生产记录时用。以后有了真实进价，自动改用进价。</p>
      </div>
    </Modal>
  )
}
