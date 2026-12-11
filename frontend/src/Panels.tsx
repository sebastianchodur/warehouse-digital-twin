import { useState } from 'react'
import { type Action, type Frame, type KpiHistory, KPI_LABELS, fmt, postJson } from './api'

export function Kpis({ frame, history }: { frame: Frame; history: KpiHistory | null }) {
  const values = { ...frame.kpis.hub, ...frame.kpis.network }
  const series = (k: string) => {
    const src = k in frame.kpis.hub ? history?.hub : history?.network
    return (src ?? []).map((s) => s[k]).filter((v): v is number => typeof v === 'number')
  }
  const needsAction = (k: string, v: number | null) =>
    v !== null && ((k === 'on_time_pct' && v < 95) || (k === 'delivery_on_time_pct' && v < 95) || (k === 'dock_wait_min' && v > 15))
  return (
    <table className="num w-full">
      <tbody>
        {Object.entries(KPI_LABELS).map(([k, [label, unit]]) => {
          const v = values[k] ?? null
          return (
            <tr key={k} className="border-b border-line last:border-0">
              <td className="py-1.5 pr-2 text-muted">{label}</td>
              <td className="w-20 py-1.5">
                <Spark values={series(k)} />
              </td>
              <td className={`py-1.5 text-right font-semibold ${needsAction(k, v) ? 'text-alert' : ''}`}>
                {fmt(v)}
                {v !== null && unit ? ` ${unit}` : ''}
              </td>
            </tr>
          )
        })}
      </tbody>
    </table>
  )
}

function Spark({ values }: { values: number[] }) {
  if (values.length < 2) return null
  const w = 72
  const h = 18
  const lo = Math.min(...values)
  const hi = Math.max(...values)
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * w},${hi === lo ? h / 2 : h - ((v - lo) / (hi - lo)) * h}`)
  return (
    <svg width={w} height={h} aria-hidden>
      <polyline points={pts.join(' ')} fill="none" stroke="var(--muted)" strokeWidth={1.2} />
    </svg>
  )
}

const minutes = (hhmm: string) => {
  const m = /^(\d{2}):(\d{2})$/.exec(hhmm)
  return m ? Number(m[1]) * 60 + Number(m[2]) : Number.NaN
}

export function Trucks({ frame, onOpen }: { frame: Frame; onOpen: (id: string) => void }) {
  const open = frame.trucks.filter((t) => t.direction === 'outbound' && !t.departed)
  return (
    <div className="overflow-x-auto">
    <table className="num w-full min-w-[520px] text-left">
      <thead>
        <tr className="border-b border-line text-muted">
          <th className="py-1 pr-2 font-normal">Outbound truck</th>
          <th className="py-1 pr-2 font-normal">Arrival plan / expected</th>
          <th className="py-1 pr-2 font-normal">Departure</th>
          <th className="py-1 font-normal">Status</th>
        </tr>
      </thead>
      <tbody>
        {open.map((t) => {
          const late = !t.arrived && minutes(t.expected_arrival) - minutes(t.planned_arrival) > 15
          return (
            <tr key={t.id} className="border-b border-line last:border-0">
              <td className="whitespace-nowrap py-1 pr-2">
                <button onClick={() => onOpen(t.id)} className="font-semibold underline">
                  {t.id}
                </button>
              </td>
              <td className="py-1 pr-2">
                {t.planned_arrival} / <span className={late ? 'font-semibold text-alert' : ''}>{t.arrived ?? t.expected_arrival}</span>
              </td>
              <td className="py-1 pr-2">{t.planned_departure}</td>
              <td className="py-1 text-muted">
                {t.status}, {t.orders_loaded}/{t.orders} loaded
              </td>
            </tr>
          )
        })}
      </tbody>
    </table>
    </div>
  )
}

export function Disruptions({ frame }: { frame: Frame }) {
  if (!frame.disruptions.length) return <p className="text-muted">No disruptions known yet.</p>
  return (
    <ul className="space-y-1">
      {frame.disruptions.map((d) => (
        <li key={String(d.id)}>
          <span className="text-muted">{d.known_since} </span>
          {d.kind === 'late_truck'
            ? `${d.target} (${d.note}) late by ${d.delay_min} min, expected ${d.expected_arrival} instead of ${d.planned_arrival}`
            : d.kind === 'forklift_breakdown'
              ? `Forklift breakdown for ${d.duration_min ?? '?'} min`
              : String(d.description ?? d.note ?? d.kind)}
        </li>
      ))}
    </ul>
  )
}

const KPI_ROWS: [string, string][] = [
  ['orders_late', 'Hub orders late'],
  ['on_time_pct', 'Hub orders on time, %'],
  ['delivery_late_min', 'Late minutes at customers'],
  ['spare_trucks', 'Spare trucks booked'],
  ['fleet_km', 'Fleet kilometres'],
]

export function Actions({ actions }: { actions: Action[] }) {
  const [open, setOpen] = useState<Action | null>(null)
  const [error, setError] = useState<string | null>(null)
  const pending = actions.filter((a) => a.status === 'pending')
  const decided = actions.filter((a) => a.status !== 'pending').slice(0, 3)
  const decide = async (a: Action, verb: 'approve' | 'reject') => {
    setError(null)
    try {
      await postJson(`/api/actions/${a.id}/${verb}`)
      setOpen(null)
    } catch (e) {
      setError((e as Error).message)
    }
  }
  return (
    <div className="space-y-2">
      {pending.length === 0 && <p className="text-muted">No action waiting for approval.</p>}
      {pending.map((a) => (
        <div key={a.id} className="rounded border border-ink p-3">
          <p className="font-semibold">{a.changes.join('; ')}</p>
          <p className="text-muted">
            {a.id}, from scenario {a.scenario_id}
          </p>
          <button onClick={() => setOpen(a)} className="mt-2 rounded bg-ink px-3 py-1.5 font-semibold text-panel">
            Review and approve
          </button>
        </div>
      ))}
      {decided.map((a) => (
        <p key={a.id} className="text-muted">
          {a.id} {a.status}: {a.changes.join('; ')}
        </p>
      ))}
      {open && (
        <div className="fixed inset-0 z-20 flex items-center justify-center bg-black/40 p-4" onClick={() => setOpen(null)}>
          <div className="w-full max-w-lg rounded bg-panel p-5" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Approve action">
            <h2 className="text-lg font-semibold">Approve {open.changes.join('; ')}?</h2>
            <p className="mt-1 text-muted">{open.rationale}</p>
            <table className="num mt-3 w-full text-left">
              <thead>
                <tr className="border-b border-line text-muted">
                  <th className="py-1 font-normal">Rest of the day</th>
                  <th className="py-1 text-right font-normal">Without</th>
                  <th className="py-1 text-right font-normal">With the action</th>
                </tr>
              </thead>
              <tbody>
                {KPI_ROWS.map(([k, label]) => (
                  <tr key={k} className="border-b border-line">
                    <td className="py-1">{label}</td>
                    <td className="py-1 text-right">{fmt(open.before[k])}</td>
                    <td className="py-1 text-right font-semibold">{fmt(open.after[k])}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="mt-2 text-xs text-muted">Values from scenario {open.scenario_id}. Approving applies the action to the live day now.</p>
            {error && <p className="mt-2 text-alert">{error}</p>}
            <div className="mt-4 flex justify-end gap-2">
              <button onClick={() => decide(open, 'reject')} className="rounded border border-line px-3 py-1.5">
                Reject
              </button>
              <button onClick={() => decide(open, 'approve')} className="rounded bg-ink px-3 py-1.5 font-semibold text-panel">
                Approve
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
