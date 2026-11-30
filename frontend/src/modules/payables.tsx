import { useState } from 'react'
import { get, patch, put } from '../lib/api'
import { useAuth } from '../lib/auth'
import { Badge, Empty, Modal, Segmented, Spinner, errMsg, useLoad, useToast } from '../components/ui'
import { type ModProps } from './basic'
import { ASSET_TYPES } from './categories'
import { BUCKET_COLOR, PODetail, TERMS, termsLabel } from './purchasing'

const money = (n: any) => (n === null || n === undefined ? '—' : `$${Number(n).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`)

/** 应付账款：按账期算出的应付日，逾期在最前；点开采购单登记付款。 */
export function PayablesModule({ preview }: ModProps) {
  const { can } = useAuth()
  const allowed = can('po.manage') || can('finance.reconcile')
  const [bucket, setBucket] = useState('due')
  const [sel, setSel] = useState<string | null>(null)
  const [terms, setTerms] = useState(false)
  const d = useLoad(() => (preview || !allowed ? Promise.resolve(null) : get('/api/purchasing/payables')), [preview, allowed])
  if (preview) return <div className="text-sm text-slate-400">应付账款：按账期列出该付给供应商的钱（预览不加载数据）</div>
  if (!allowed) return <div className="text-sm text-slate-400">只有采购或财务可以看应付账款</div>
  if (!d.data) return <Spinner />
  const sum = Object.fromEntries(d.data.summary.map((x: any) => [x.bucket, x]))
  const rows = d.data.rows.filter((r: any) => bucket === 'all' || (bucket === 'due' ? ['overdue', 'this_week'].includes(r.bucket) : r.bucket === bucket))
  const tile = (k: string, label: string) => (
    <button key={k} onClick={() => setBucket(k)} aria-pressed={bucket === k}
      className={`rounded-lg border p-2 text-left ${bucket === k ? 'border-brand-600 ring-1 ring-brand-600' : 'border-slate-200'} ${k === 'overdue' && sum.overdue?.count ? 'bg-red-50' : 'bg-white'}`}>
      <div className="text-xs text-slate-500">{label}</div>
      <div className={`font-semibold ${k === 'overdue' && sum[k]?.count ? 'text-red-600' : ''}`}>{money(sum[k]?.amount)}</div>
      <div className="text-[11px] text-slate-400">{sum[k]?.count || 0} 张</div>
    </button>
  )
  return (
    <div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
        {tile('overdue', '已逾期')}{tile('this_week', '7 天内到期')}{tile('later', '以后到期')}{tile('waiting', '待起算')}{tile('no_terms', '未设账期')}
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Segmented value={bucket} onChange={setBucket} items={[{ key: 'due', label: '要付的' }, { key: 'all', label: '全部未付' }]} />
        {can('po.manage') && <button className="btn-ghost btn-sm ml-auto text-brand-700" onClick={() => setTerms(true)}>供应商默认账期</button>}
      </div>
      <div className="mt-3 space-y-2">
        {rows.map((r: any) => (
          <button key={r.id} onClick={() => setSel(r.id)} className="block w-full rounded-lg border border-slate-200 p-3 text-left active:bg-slate-50 sm:hover:bg-slate-50">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{r.supplier}</span>
              <Badge color={BUCKET_COLOR[r.bucket]}>{r.bucket_label}</Badge>
              <span className="ml-auto text-lg font-semibold">{money(r.amount)}</span>
            </div>
            <div className="mt-1 flex flex-wrap gap-x-3 text-xs text-slate-500">
              <span className="font-mono">{r.code}</span><span>{r.terms_label}</span>
              {r.due_date ? <span className={r.bucket === 'overdue' ? 'font-semibold text-red-600' : ''}>应付 {r.due_date}{r.days_left !== null && (r.days_left < 0 ? `（逾期 ${-r.days_left} 天）` : `（还有 ${r.days_left} 天）`)}</span>
                : <span>{r.bucket === 'waiting' ? '开票或到货后起算' : '还没设账期'}</span>}
              <span>{r.category_label}</span><span>{r.payment_label}</span>
            </div>
          </button>
        ))}
        {!rows.length && <Empty>{bucket === 'due' ? '没有逾期或 7 天内要付的' : '没有'}</Empty>}
      </div>
      <p className="mt-2 text-xs text-slate-400">应付日 = 票据日期（没有就用购买日期 / 首次收货日）+ 账期天数；单张可以人工指定。登记付款在采购单里上传付款凭证。</p>
      {sel && <PODetail id={sel} onClose={() => setSel(null)} onChanged={d.reload} />}
      {terms && <SupplierTerms initial={d.data.supplier_terms} onClose={() => { setTerms(false); d.reload() }} />}
    </div>
  )
}

function SupplierTerms({ initial, onClose }: { initial: Record<string, any>; onClose: () => void }) {
  const toast = useToast()
  const [list, setList] = useState<Record<string, any>>(initial || {})
  const [f, setF] = useState({ supplier: '', days: '30' })
  const save = async (supplier: string, days: number | null) => {
    try { const r = await put('/api/purchasing/supplier-terms', { supplier, days }); setList(r.supplier_terms); setF({ supplier: '', days: '30' }) } catch (e) { toast(errMsg(e), 'err') }
  }
  return (
    <Modal open onClose={onClose} title="供应商默认账期">
      <div className="space-y-3">
        <p className="text-xs text-slate-500">新建这家供应商的采购单时自动带上，单张可以改。</p>
        {Object.entries(list).map(([k, v]: any) => (
          <div key={k} className="flex items-center gap-2 rounded-lg border border-slate-200 p-2 text-sm">
            <span className="min-w-0 flex-1 truncate">{v.name}</span><Badge color="blue">{termsLabel(v.days)}</Badge>
            <button className="btn-ghost btn-sm text-red-600" onClick={() => save(v.name, null)}>删除</button>
          </div>
        ))}
        {!Object.keys(list).length && <Empty>还没有设置</Empty>}
        <div className="grid grid-cols-[1fr_auto_auto] gap-2">
          <input className="input" placeholder="供应商名" value={f.supplier} onChange={(e) => setF({ ...f, supplier: e.target.value })} />
          <select className="input w-auto" aria-label="账期" value={f.days} onChange={(e) => setF({ ...f, days: e.target.value })}>{TERMS.map((d) => <option key={d} value={d}>{termsLabel(d)}</option>)}</select>
          <button className="btn-primary" disabled={!f.supplier.trim()} onClick={() => save(f.supplier, Number(f.days))}>保存</button>
        </div>
      </div>
    </Modal>
  )
}

/** 场地与物资：日常开销买的东西（场地建设 / 设备 / 生产材料 / 机器 / 办公用品），不进库存。 */
export function AssetsModule({ preview }: ModProps) {
  const { can } = useAuth()
  const toast = useToast()
  const [type, setType] = useState<string | null>(null)
  const [q, setQ] = useState('')
  const [sel, setSel] = useState<string | null>(null)
  const [busy, setBusy] = useState('')
  const d = useLoad(() => (preview ? Promise.resolve(null) : get(`/api/purchasing/assets?${type !== null ? `type=${encodeURIComponent(type)}&` : ''}q=${encodeURIComponent(q)}`)), [preview, type, q])
  if (preview) return <div className="text-sm text-slate-400">场地建设、设备、生产材料、机器、办公用品（预览不加载数据）</div>
  if (!d.data) return <Spinner />
  const setAsset = async (r: any, asset_type: string) => {
    setBusy(r.line_id)
    const url = r.source === 'transfer' ? `/api/inv/transfers/${r.transfer_id}/assets/${r.line_id.split(':')[2]}` : `/api/purchasing/po-lines/${r.line_id}/asset`
    try { await patch(url, { asset_type }); d.reload() } catch (e) { toast(errMsg(e), 'err') } finally { setBusy('') }
  }
  const total = d.data.summary.reduce((a: number, x: any) => a + x.amount, 0)
  return (
    <div>
      <div className="-mx-4 mb-3 flex gap-1.5 overflow-x-auto px-4 pb-1" role="group" aria-label="物资类型">
        <button type="button" aria-pressed={type === null} onClick={() => setType(null)}
          className={`flex min-h-9 shrink-0 items-center gap-1 whitespace-nowrap rounded-full border px-3 text-sm ${type === null ? 'border-brand-600 bg-brand-600 text-white' : 'border-slate-200 bg-white'}`}>全部 {money(total)}</button>
        {d.data.summary.filter((x: any) => x.count || x.type).map((x: any) => (
          <button key={x.type || 'todo'} type="button" aria-pressed={type === x.type} onClick={() => setType(x.type)}
            className={`flex min-h-9 shrink-0 items-center gap-1 whitespace-nowrap rounded-full border px-3 text-sm ${type === x.type ? 'border-brand-600 bg-brand-600 text-white' : x.type ? 'border-slate-200 bg-white' : 'border-dashed border-slate-300 bg-white text-slate-500'}`}>
            {x.label}<span className={type === x.type ? 'text-white/80' : 'text-slate-400'}>{money(x.amount)}</span>
          </button>
        ))}
      </div>
      <input className="input mb-3" placeholder="搜品名、商家、采购单号" value={q} onChange={(e) => setQ(e.target.value)} />
      <div className="space-y-2">
        {d.data.rows.map((r: any) => (
          <div key={r.line_id} className="rounded-lg border border-slate-200 p-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{r.item_name}</span>
              {r.source === 'transfer' ? <Badge color="purple">转运来的</Badge> : !r.has_doc && <Badge color="yellow">缺票据</Badge>}
              <span className="ml-auto font-semibold">{r.source === 'transfer' && !r.valued ? <span className="text-xs font-normal text-slate-500">不记成本</span> : money(r.amount)}</span>
            </div>
            <div className="mt-1 flex flex-wrap gap-x-3 text-xs text-slate-500">
              <span>{r.date || '—'}</span><span>{r.supplier}</span><span>{r.qty} {r.unit}{r.unit_price !== null && ` × ${money(r.unit_price)}`}</span>
              {r.po_id ? <button className="-my-2 inline-flex min-h-9 items-center px-1 font-mono text-brand-700 underline" onClick={() => setSel(r.po_id)}>{r.po_code}</button> : <span className="font-mono">{r.po_code}</span>}
              {r.asset_note && <span>{r.asset_note}</span>}
            </div>
            {can('po.manage') || (r.source === 'transfer' && can('inventory.transfer')) ? (
              <div className="mt-2 flex flex-wrap gap-1.5" role="group" aria-label={`${r.item_name} 物资类型`}>
                {ASSET_TYPES.map((t) => (
                  <button key={t} type="button" disabled={busy === r.line_id} aria-pressed={r.asset_type === t} onClick={() => setAsset(r, t)}
                    className={`min-h-9 rounded-full border px-3 text-xs ${r.asset_type === t ? 'border-violet-600 bg-violet-600 text-white' : 'border-slate-200'}`}>{t}</button>
                ))}
              </div>
            ) : <div className="mt-1"><Badge color="purple">{r.asset_type || '待分类'}</Badge></div>}
          </div>
        ))}
        {!d.data.rows.length && <Empty>还没有。日常开销的采购（补录小票选「日常开销」）会出现在这里。</Empty>}
      </div>
      <p className="mt-2 text-xs text-slate-400">这些东西不进库存，只记买了什么、花了多少钱、凭证在哪。肉、菜、调料走成本类采购进库存。</p>
      {sel && <PODetail id={sel} onClose={() => setSel(null)} onChanged={d.reload} />}
    </div>
  )
}
