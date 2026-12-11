import { useRef, useState } from 'react'
import { fmt } from './api'

type ToolRow = { id: string; name: string; input: unknown; output?: unknown; error?: boolean }
type Turn = {
  question: string
  answer: string
  tools: ToolRow[]
  done: boolean
  verified?: boolean
  unsupported?: string[]
  repaired?: boolean
  cost?: number
  error?: string
}

type Scenario = {
  scenario_id: string
  label: string
  kpis: Record<string, { label: string; unit: string; value: number | null }>
  differences_vs_do_nothing: Record<string, { diff?: number; better?: boolean }>
  changes_applied: { change: string; outcome: string }[]
}
type RunOutput = { fork_time: string; scenarios: Scenario[]; ranking: { scenario_id: string; rank: number }[] }

const EXAMPLES = [
  'The truck to Banská Bystrica due at 12:00 is almost 3 hours late. What happens to today’s outbound orders and what do you recommend?',
  'Ako sme na tom teraz? Stručne.',
]

export default function Chat() {
  const [turns, setTurns] = useState<Turn[]>([])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const conversation = useRef<string | null>(null)
  const end = useRef<HTMLDivElement>(null)

  const update = (fn: (t: Turn) => Turn) =>
    setTurns((all) => [...all.slice(0, -1), fn(all[all.length - 1])])

  async function send(text: string) {
    if (!text.trim() || busy) return
    setBusy(true)
    setInput('')
    setTurns((t) => [...t, { question: text, answer: '', tools: [], done: false }])
    try {
      const r = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ message: text, conversation_id: conversation.current }),
      })
      if (!r.ok || !r.body) {
        const detail = ((await r.json().catch(() => ({}))) as { detail?: string }).detail
        throw new Error(detail ?? `HTTP ${r.status}`)
      }
      const reader = r.body.getReader()
      const dec = new TextDecoder()
      let buf = ''
      for (;;) {
        const { value, done } = await reader.read()
        if (done) break
        buf += dec.decode(value, { stream: true })
        const parts = buf.split('\n\n')
        buf = parts.pop() ?? ''
        for (const part of parts) {
          if (!part.startsWith('data: ')) continue
          const ev = JSON.parse(part.slice(6)) as Record<string, unknown>
          handle(ev)
        }
        end.current?.scrollIntoView({ block: 'end' })
      }
    } catch (e) {
      update((t) => ({ ...t, done: true, error: (e as Error).message }))
    } finally {
      setBusy(false)
    }
  }

  function handle(ev: Record<string, unknown>) {
    switch (ev.type) {
      case 'conversation':
        conversation.current = ev.id as string
        break
      case 'delta':
        update((t) => ({ ...t, answer: t.answer + (ev.text as string) }))
        break
      case 'tool_call':
        update((t) => ({ ...t, answer: '', tools: [...t.tools, { id: ev.id as string, name: ev.name as string, input: ev.input }] }))
        break
      case 'tool_result':
        update((t) => ({
          ...t,
          tools: t.tools.map((x) => (x.id === ev.id ? { ...x, output: ev.output, error: ev.is_error as boolean } : x)),
        }))
        break
      case 'repair':
        update((t) => ({ ...t, answer: '', repaired: true }))
        break
      case 'final':
        update((t) => ({
          ...t,
          answer: ev.answer as string,
          done: true,
          verified: ev.verified as boolean,
          unsupported: ev.unsupported as string[],
          cost: ev.cost_usd as number,
        }))
        break
      case 'error':
        update((t) => ({ ...t, done: true, error: ev.message as string }))
        break
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto p-4">
        {turns.length === 0 && (
          <div className="space-y-2 text-muted">
            <p>Ask the dispatcher about today. It runs the simulation for every number it gives you.</p>
            {EXAMPLES.map((q) => (
              <button key={q} onClick={() => send(q)} className="block w-full rounded border border-line px-3 py-2 text-left text-ink hover:bg-field">
                {q}
              </button>
            ))}
          </div>
        )}
        {turns.map((t, i) => (
          <div key={i} className="space-y-2">
            <p className="font-semibold">{t.question}</p>
            {t.tools.map((x) => (
              <ToolCall key={x.id} row={x} />
            ))}
            {t.answer && <div className="whitespace-pre-wrap leading-relaxed">{t.answer}</div>}
            {!t.done && <p className="text-muted">{t.tools.length ? 'Working' : 'Thinking'}</p>}
            {t.done && !t.error && (
              <p className="text-xs text-muted">
                {t.verified
                  ? 'Every number was found in a tool result.'
                  : `Unverified: ${t.unsupported?.join(', ')} not found in any tool result.`}
                {t.repaired ? ' The first draft was rewritten after the check.' : ''}
                {t.cost !== undefined ? ` Cost so far $${t.cost.toFixed(3)}.` : ''}
              </p>
            )}
            {t.error && <p className="rounded border border-alert px-3 py-2 text-alert">{t.error}</p>}
          </div>
        ))}
        <div ref={end} />
      </div>
      <form
        className="flex gap-2 border-t border-line p-3"
        onSubmit={(e) => {
          e.preventDefault()
          void send(input)
        }}
      >
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask in Slovak or English"
          className="min-w-0 flex-1 rounded border border-line bg-panel px-3 py-2 outline-none focus:border-ink"
        />
        <button disabled={busy} className="rounded bg-ink px-4 py-2 font-semibold text-panel disabled:opacity-40">
          Send
        </button>
      </form>
    </div>
  )
}

function ToolCall({ row }: { row: ToolRow }) {
  const run = row.name === 'run_scenarios' && row.output && !row.error ? (row.output as RunOutput) : null
  return (
    <details className="rounded border border-line">
      <summary className="flex justify-between px-3 py-1.5 text-muted">
        <span>
          {row.name}
          {row.error ? ' returned an error' : row.output === undefined ? ' running' : ''}
        </span>
        <span>details</span>
      </summary>
      <div className="space-y-2 border-t border-line px-3 py-2 text-xs">
        {run && <Comparison run={run} />}
        <pre className="max-h-64 overflow-auto whitespace-pre-wrap">input {JSON.stringify(row.input, null, 1)}</pre>
        {row.output !== undefined && <pre className="max-h-64 overflow-auto whitespace-pre-wrap">output {JSON.stringify(row.output, null, 1)}</pre>}
      </div>
    </details>
  )
}

const SHOW = ['orders_late', 'trucks_late', 'on_time_pct', 'delivery_late_min', 'fleet_km', 'spare_trucks', 'avg_pick_travel_m']

function Comparison({ run }: { run: RunOutput }) {
  const best = run.ranking[0]?.scenario_id
  return (
    <div className="overflow-x-auto">
      <p className="mb-1 text-muted">Forked at {run.fork_time}. First column is doing nothing; the top-ranked option is in bold.</p>
      <table className="num w-full text-left">
        <thead>
          <tr className="border-b border-line">
            <th className="py-1 pr-2 font-normal text-muted">KPI</th>
            {run.scenarios.map((s) => (
              <th key={s.scenario_id} className={`py-1 pr-2 ${s.scenario_id === best ? 'font-semibold' : 'font-normal'}`}>
                {s.label}
                <span className="block font-normal text-muted">{s.scenario_id}</span>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {SHOW.map((k) => (
            <tr key={k} className="border-b border-line">
              <td className="py-1 pr-2 text-muted">
                {run.scenarios[0].kpis[k]?.label} {run.scenarios[0].kpis[k]?.unit && `(${run.scenarios[0].kpis[k].unit})`}
              </td>
              {run.scenarios.map((s) => (
                <td key={s.scenario_id} className={`py-1 pr-2 ${s.scenario_id === best ? 'font-semibold' : ''}`}>
                  {fmt(s.kpis[k]?.value)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
