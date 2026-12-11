import { useEffect, useState } from 'react'
import Chat from './Chat'
import { type Detail, DetailDrawer, SiteTiles } from './Details'
import HubFloor from './HubFloor'
import NetworkMap from './NetworkMap'
import { Actions, Disruptions, Kpis, Trucks } from './Panels'
import { type KpiHistory, type LayoutData, type NetworkData, postJson, useFetch, useLive } from './api'

const SPEEDS = [10, 60, 300]

export default function App() {
  const { frame, connected } = useLive()
  const net = useFetch<NetworkData>('/api/network', undefined, frame?.version)
  const layout = useFetch<LayoutData>('/api/layout')
  const abc = useFetch<Record<string, string>>('/api/bins', 5000)
  const history = useFetch<KpiHistory>('/api/kpi_history', 5000)
  const [view, setView] = useState<'network' | 'hub'>('network')
  const [tours, setTours] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [detail, setDetail] = useState<Detail | null>(null)
  const [dark, setDark] = useState(() => matchMedia('(prefers-color-scheme: dark)').matches)

  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark)
  }, [dark])

  const time = (body: object) => {
    setError(null)
    postJson('/api/time', body).catch((e: Error) => setError(e.message))
  }

  return (
    <div className="flex min-h-full flex-col lg:h-full">
      <header className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-line bg-panel px-4 py-2">
        <h1 className="text-base font-semibold">Logistics control tower</h1>
        <span className="text-muted">Žilina hub and five depots, simulated day</span>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <span className="num text-lg font-semibold">{frame?.time ?? '--:--'}</span>
          <button onClick={() => time({ playing: !frame?.playing })} className="rounded border border-line px-3 py-1 hover:bg-field">
            {frame?.playing ? 'Pause' : 'Play'}
          </button>
          {SPEEDS.map((s) => (
            <button
              key={s}
              onClick={() => time({ speed: s })}
              className={`rounded px-2 py-1 ${frame?.speed === s ? 'bg-ink text-panel' : 'border border-line hover:bg-field'}`}
            >
              x{s}
            </button>
          ))}
          <button onClick={() => time({ jump: 'next_disruption' })} className="rounded border border-line px-3 py-1 hover:bg-field">
            Next disruption
          </button>
          <button onClick={() => time({ jump: 'start', playing: false })} className="rounded border border-line px-3 py-1 hover:bg-field">
            Restart day
          </button>
          <button onClick={() => setDark((d) => !d)} className="rounded border border-line px-3 py-1 hover:bg-field">
            {dark ? 'Light' : 'Dark'}
          </button>
        </div>
      </header>
      {(!connected || error) && (
        <p className="border-b border-alert px-4 py-1.5 text-alert">{error ?? 'Not connected to the backend. Retrying.'}</p>
      )}
      <main className="grid flex-1 grid-cols-1 lg:min-h-0 lg:grid-cols-[minmax(0,1fr)_420px]">
        <section className="flex flex-col lg:min-h-0 lg:overflow-y-auto">
          <div className="flex items-center gap-1 whitespace-nowrap border-b border-line px-4 pt-2">
            {(['network', 'hub'] as const).map((v) => (
              <button
                key={v}
                onClick={() => setView(v)}
                className={`border-b-2 px-3 py-1.5 ${view === v ? 'border-ink font-semibold' : 'border-transparent text-muted'}`}
              >
                {v === 'network' ? 'Network map' : 'Hub floor plan'}
              </button>
            ))}
            {view === 'network' && (
              <label className="ml-auto hidden items-center gap-1.5 pb-1 text-muted sm:flex">
                <input type="checkbox" checked={tours} onChange={(e) => setTours(e.target.checked)} />
                Planned delivery tours
              </label>
            )}
          </div>
          <div className="h-[300px] shrink-0 border-b border-line bg-bg sm:h-[56vh] sm:min-h-[320px] lg:h-[58vh]">
            {view === 'network' && net && (
              <NetworkMap
                net={net}
                frame={frame}
                onHub={() => setView('hub')}
                onSite={(id) => setDetail({ type: 'site', id })}
                onVehicle={(id) => setDetail({ type: 'load', id })}
                showTours={tours}
              />
            )}
            {view === 'hub' && layout && <HubFloor layout={layout} frame={frame} abc={abc} dark={dark} />}
          </div>
          <p className="px-4 py-1.5 text-xs text-muted">
            {view === 'network'
              ? `Filled dots are trucks on the road, red ones will miss their plan. Click a truck for its orders, a depot for its stock. Roads: ${net?.source ?? ''}.`
              : 'Rack shade shows the ABC class stored there (darker is faster moving). Squares are forklifts, circles pickers, red is broken down.'}
          </p>
          {frame && (
            <div className="grid grid-cols-1 gap-6 px-4 py-3 md:grid-cols-2">
              <div className="md:col-span-2">
                <h2 className="mb-1 font-semibold">Warehouses</h2>
                <SiteTiles version={frame.version} onOpen={setDetail} />
              </div>
              <div>
                <h2 className="mb-1 font-semibold">KPIs at {frame.kpis.as_of}</h2>
                <Kpis frame={frame} history={history} />
              </div>
              <div className="space-y-5">
                <div>
                  <h2 className="mb-1 font-semibold">Waiting for approval</h2>
                  <Actions actions={frame.actions} />
                </div>
                <div>
                  <h2 className="mb-1 font-semibold">Disruptions</h2>
                  <Disruptions frame={frame} />
                </div>
              </div>
              <div className="md:col-span-2">
                <h2 className="mb-1 font-semibold">Outbound trucks still at or due at the hub</h2>
                <Trucks frame={frame} onOpen={(id) => setDetail({ type: 'load', id })} />
              </div>
            </div>
          )}
        </section>
        <aside className="flex h-[80vh] flex-col border-t border-line bg-panel lg:h-auto lg:min-h-0 lg:border-l lg:border-t-0">
          <h2 className="border-b border-line px-4 py-2 font-semibold">Dispatcher</h2>
          <div className="min-h-0 flex-1">
            <Chat />
          </div>
        </aside>
      </main>
      {detail && (
        <DetailDrawer detail={detail} version={frame?.version} onOpen={setDetail} onClose={() => setDetail(null)} />
      )}
    </div>
  )
}
