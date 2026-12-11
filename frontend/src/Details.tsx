import { type ReactNode, useEffect, useState } from 'react'
import { fmt, useFetch } from './api'

export type Detail = { type: 'load' | 'site'; id: string }

type State = 'ok' | 'watch' | 'act'
type Gauge = { label: string; value: number; unit: string; state: State }

type OrderRow = {
  id: string
  customer: string
  received: string
  lines: number
  units: number
  short_units: number
  pallets: number
  kg: number
  eur: number
  status: string
  rush: boolean
}

type Totals = { orders: number; lines: number; units: number; pallets: number; kg: number; eur: number }

type AppointmentLoad = {
  id: string
  direction: 'inbound' | 'outbound'
  site: string
  carrier: string
  status: string
  vehicle?: string | null
  planned_departure?: string | null
  orders?: OrderRow[]
  orders_later?: number
  capacity_pallets?: number
  totals?: Totals
  pallets?: number
  eur?: number
  products?: { product: string; name: string; pallets: number; units: number; eur: number }[]
}

type Stop = {
  id: string
  customer: string
  town: string
  window: string
  pallets: number
  status: string
  arrived: string | null
  late_min: number | null
  orders: { id: string; lines: number; units: number; kg: number; eur: number }[]
}

type Load =
  | ({ kind?: undefined } & AppointmentLoad)
  | { kind: 'linehaul'; id: string; status: string; runs: AppointmentLoad[] }
  | {
      kind: 'delivery'
      id: string
      depot: string
      status: string
      stops: Stop[]
      totals: { stops: number; delivered: number; orders: number; pallets: number; eur: number }
    }

type SiteView = {
  kind: 'hub' | 'depot'
  as_of: string
  state: State
  gauges: Gauge[]
  stock: Record<string, number>
  today: Record<string, number>
  abc?: { abc: string; products: number; pallets: number; units: number; eur: number; below_cover: number }[]
  refill?: {
    product: string
    name: string
    abc: string
    units: number
    daily_demand: number
    cover_days: number
    order_pallets: number
    unit_eur: number
    order_eur: number
  }[]
  fleet?: Record<string, number>
  linehauls?: { id: string; vehicle: string; orders: number; status: string }[]
  customers_tomorrow?: { customer: string; town: string; orders: number; pallets: number; eur: number }[]
  top_products?: { product: string; name: string; abc: string; units: number; kg: number; eur: number }[]
}

type Site = { id: string; name: string; now: SiteView; end: SiteView }

export type SiteTile = {
  id: string
  name: string
  kind: 'hub' | 'depot'
  pallets_now: number
  pallets_end: number
  eur_now: number
  eur_end: number
  state_now: State
  state_end: State
}

const STATE_TEXT: Record<State, string> = { ok: 'On track', watch: 'Check', act: 'Act now' }
const STATE_CLASS: Record<State, string> = { ok: 'text-muted', watch: 'text-warn', act: 'text-alert' }
const SITE_NAME: Record<string, string> = {
  ZA: 'Žilina hub',
  BA: 'Bratislava',
  KE: 'Košice',
  BB: 'Banská Bystrica',
  BRNO: 'Brno',
  OSTRAVA: 'Ostrava',
}
const eur = (v: number | undefined, digits = 0) =>
  v === undefined
    ? '–'
    : `€${v.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`
const cap = (t: string) => t.charAt(0).toUpperCase() + t.slice(1)
const unitFor = (g: Gauge) => (g.value === 1 && g.unit.endsWith('s') ? g.unit.slice(0, -1) : g.unit)
const siteName = (id: string, fallback = id) => SITE_NAME[id] ?? fallback

// ------------------------------------------------------------------ tiles
export function SiteTiles({ version, onOpen }: { version?: number; onOpen: (d: Detail) => void }) {
  const tiles = useFetch<SiteTile[]>('/api/sites', 5000, version)
  if (!tiles) return <p className="text-muted">Loading warehouses.</p>
  return (
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-6">
      {tiles.map((t) => (
        <button
          key={t.id}
          onClick={() => onOpen({ type: 'site', id: t.id })}
          className="rounded border border-line bg-panel px-3 py-2 text-left hover:border-ink"
        >
          <span className="block font-semibold">{siteName(t.id, t.name)}</span>
          <span className="num block text-muted">
            {fmt(t.pallets_now, 0)} pallets now, {fmt(t.pallets_end, 0)} at day end
          </span>
          <span className="num block text-muted">
            {eur(t.eur_now)} now, {eur(t.eur_end)} at day end
          </span>
          <span className={`block text-xs font-semibold ${STATE_CLASS[t.state_end]}`}>
            Day end: {STATE_TEXT[t.state_end]}
          </span>
        </button>
      ))}
    </div>
  )
}

// ----------------------------------------------------------------- drawer
export function DetailDrawer({
  detail,
  version,
  onOpen,
  onClose,
}: {
  detail: Detail
  version?: number
  onOpen: (d: Detail) => void
  onClose: () => void
}) {
  useEffect(() => {
    const key = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [onClose])
  return (
    <div className="fixed inset-0 z-30 flex justify-end bg-black/40" onClick={onClose}>
      <div
        className="flex h-full w-full max-w-3xl flex-col bg-panel shadow-xl"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-label={detail.type === 'site' ? 'Warehouse detail' : 'Load detail'}
      >
        <div className="flex items-center border-b border-line px-4 py-2">
          <h2 className="font-semibold">
            {detail.type === 'site' ? siteName(detail.id) : `What ${detail.id} carries`}
          </h2>
          <button onClick={onClose} className="ml-auto rounded border border-line px-3 py-1 hover:bg-field">
            Close
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
          {detail.type === 'site' ? (
            <SiteDetail id={detail.id} version={version} onOpen={onOpen} />
          ) : (
            <LoadDetail id={detail.id} version={version} />
          )}
        </div>
      </div>
    </div>
  )
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mb-5">
      <h3 className="mb-1.5 font-semibold">{title}</h3>
      {children}
    </section>
  )
}

function Facts({ items }: { items: [string, string][] }) {
  return (
    <dl className="num grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-3">
      {items.map(([k, v]) => (
        <div key={k} className="border-b border-line py-1">
          <dt className="text-xs text-muted">{k}</dt>
          <dd className="font-semibold">{v}</dd>
        </div>
      ))}
    </dl>
  )
}

function Table({ head, rows, align }: { head: string[]; rows: ReactNode[][]; align?: string }) {
  return (
    <div className="overflow-x-auto">
      <table className="num w-full min-w-[480px] text-left">
        <thead>
          <tr className="border-b border-line text-muted">
            {head.map((h, i) => (
              <th key={h} className={`py-1 pr-3 font-normal ${align?.[i] === 'r' ? 'text-right' : ''}`}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, k) => (
            <tr key={k} className="border-b border-line last:border-0 align-top">
              {r.map((c, i) => (
                <td key={i} className={`py-1 pr-3 ${align?.[i] === 'r' ? 'text-right' : ''}`}>
                  {c}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// ------------------------------------------------------------------ loads
function LoadDetail({ id, version }: { id: string; version?: number }) {
  const load = useFetch<Load>(`/api/loads/${encodeURIComponent(id)}`, 3000, version)
  if (!load) return <p className="text-muted">Loading.</p>
  if (load.kind === 'linehaul')
    return (
      <>
        <p className="mb-3 text-muted">Linehaul truck, now: {load.status}.</p>
        {load.runs.length === 0 && <p>No run on this truck: a spare truck took it over.</p>}
        {load.runs.map((r) => (
          <Appointment key={r.id} a={r} />
        ))}
      </>
    )
  if (load.kind === 'delivery') return <Tour t={load} />
  return <Appointment a={load} />
}

function Appointment({ a }: { a: AppointmentLoad }) {
  if (a.direction === 'inbound')
    return (
      <Section title={`${a.id} from ${a.site}, ${a.carrier}`}>
        <p className="mb-2 text-muted">
          {cap(a.status)}. {fmt(a.pallets, 0)} pallets for the hub racks, worth {eur(a.eur)}.
        </p>
        <Table
          head={['Product', 'Pallets', 'Units', 'Value']}
          align="lrrr"
          rows={(a.products ?? []).map((p) => [`${p.product} ${p.name}`, p.pallets, fmt(p.units, 0), eur(p.eur)])}
        />
      </Section>
    )
  const t = a.totals
  return (
    <Section title={`${a.id} to ${siteName(a.site)}, ${a.carrier}`}>
      <p className="mb-2 text-muted">
        {cap(a.status)}. Planned departure {a.planned_departure}
        {a.vehicle ? `, truck ${a.vehicle}` : ''}.
      </p>
      {t && (
        <Facts
          items={[
            ['Orders', fmt(t.orders, 0)],
            ['Order lines', fmt(t.lines, 0)],
            ['Units', fmt(t.units, 0)],
            ['Pallet places', a.capacity_pallets ? `${fmt(t.pallets, 0)} of ${a.capacity_pallets}` : fmt(t.pallets, 0)],
            ['Weight', `${fmt(t.kg, 0)} kg`],
            ['Value', eur(t.eur)],
          ]}
        />
      )}
      <div className="mt-3">
        {a.orders && a.orders.length > 0 ? (
          <Table
            head={['Order', 'Customer', 'Received', 'Lines', 'Units', 'Pallets', 'kg', 'Value', 'Status']}
            align="lllrrrrrl"
            rows={a.orders.map((o) => [
              <span key="id" className="font-semibold">
                {o.id}
                {o.rush && <span className="ml-1 text-alert">rush</span>}
              </span>,
              o.customer,
              o.received,
              o.lines,
              o.short_units ? (
                <span key="u" className="text-alert" title={`${o.short_units} units short`}>
                  {o.units}
                </span>
              ) : (
                o.units
              ),
              o.pallets < 0.1 ? '<0.1' : fmt(o.pallets, 1),
              fmt(o.kg, 0),
              eur(o.eur),
              o.status,
            ])}
          />
        ) : (
          <p className="text-muted">No orders for this truck received yet.</p>
        )}
        <p className="mt-2 text-muted">
          Pallet places count the goods' volume and weight. Small orders share mixed pallets, so one order can take less than a pallet.
        </p>
        {(a.orders_later ?? 0) > 0 && (
          <p className="mt-2 text-muted">
            {a.orders_later} more orders for this truck come in later today. They are listed once received.
          </p>
        )}
      </div>
    </Section>
  )
}

function Tour({ t }: { t: Extract<Load, { kind: 'delivery' }> }) {
  return (
    <>
      <p className="mb-3 text-muted">
        Delivery truck of {siteName(t.depot)}, now: {t.status}. It delivers the orders the hub shipped yesterday.
      </p>
      <Facts
        items={[
          ['Customer stops', fmt(t.totals.stops, 0)],
          ['Delivered', fmt(t.totals.delivered, 0)],
          ['Orders', fmt(t.totals.orders, 0)],
          ['Pallets', fmt(t.totals.pallets, 0)],
          ['Value', eur(t.totals.eur)],
        ]}
      />
      <div className="mt-3">
        <Table
          head={['Stop', 'Customer and orders', 'Window', 'Pallets', 'Status']}
          align="lllrl"
          rows={t.stops.map((s, i) => [
            i + 1,
            <div key="c">
              <span className="font-semibold">{s.customer}</span>, {s.town}
              <span className="block text-xs text-muted">
                {s.orders.map((o) => `${o.id} (${o.lines} lines, ${eur(o.eur)})`).join(', ')}
              </span>
            </div>,
            s.window,
            s.pallets,
            s.status === 'delivered' ? (
              <span key="s" className={s.late_min ? 'text-alert' : ''}>
                delivered {s.arrived}
                {s.late_min ? `, ${s.late_min} min late` : ''}
              </span>
            ) : (
              s.status
            ),
          ])}
        />
      </div>
    </>
  )
}

// ------------------------------------------------------------------ sites
function SiteDetail({ id, version, onOpen }: { id: string; version?: number; onOpen: (d: Detail) => void }) {
  const site = useFetch<Site>(`/api/sites/${id}`, 5000, version)
  const [when, setWhen] = useState<'end' | 'now'>('end')
  if (!site) return <p className="text-muted">Loading.</p>
  const v = site[when]
  return (
    <>
      <div className="mb-3 flex gap-1">
        {(['end', 'now'] as const).map((w) => (
          <button
            key={w}
            onClick={() => setWhen(w)}
            className={`rounded px-3 py-1 ${when === w ? 'bg-ink text-panel' : 'border border-line hover:bg-field'}`}
          >
            {w === 'end' ? `End of day (${site.end.as_of})` : `Now (${site.now.as_of})`}
          </button>
        ))}
      </div>
      <Section title="Gauges">
        <Gauges gauges={v.gauges} />
      </Section>
      {v.kind === 'hub' ? <HubBody v={v} /> : <DepotBody v={v} onOpen={onOpen} />}
      <p className="text-xs text-muted">
        {when === 'end'
          ? 'End of day is the live scenario simulated to the end of the shift, with every change approved so far. '
          : ''}
        Values use the synthetic list prices of the data generator, one fixed price per product.
      </p>
    </>
  )
}

function Gauges({ gauges }: { gauges: Gauge[] }) {
  return (
    <div className="space-y-2">
      {gauges.map((g) => {
        const pct = g.unit === '%'
        return (
          <div key={g.label}>
            <div className="flex items-baseline gap-2">
              <span className="text-muted">{g.label}</span>
              <span className="num ml-auto whitespace-nowrap font-semibold">
                {fmt(g.value)} {unitFor(g)}
              </span>
              <span className={`w-16 text-right text-xs font-semibold ${STATE_CLASS[g.state]}`}>{STATE_TEXT[g.state]}</span>
            </div>
            {pct && (
              <div className="mt-1 h-1.5 w-full bg-field">
                <div
                  className={`h-full ${g.state === 'act' ? 'bg-alert' : g.state === 'watch' ? 'bg-warn' : 'bg-ink'}`}
                  style={{ width: `${Math.min(100, g.value)}%` }}
                />
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

function HubBody({ v }: { v: SiteView }) {
  const s = v.stock
  const t = v.today
  return (
    <>
      <Section title="Stock in the racks">
        <Facts
          items={[
            ['Pallets', fmt(s.pallets, 0)],
            ['Bins in use', `${fmt(s.bin_fill_pct)} % of ${fmt(s.bins, 0)}`],
            ['Units', fmt(s.units, 0)],
            ['Weight', `${fmt(s.kg, 0)} kg`],
            ['Stock value', eur(s.eur)],
            ['Products in stock', fmt(s.products_in_stock, 0)],
          ]}
        />
      </Section>
      <Section title="Today">
        <Facts
          items={[
            ['Pallets put away', fmt(t.pallets_put_away, 0)],
            ['Inbound trucks unloaded', `${t.inbound_trucks_done} of ${t.inbound_trucks}`],
            ['Orders shipped', fmt(t.orders_shipped, 0)],
            ['Lines picked', fmt(t.lines_picked, 0)],
            ['Units short at picking', fmt(t.short_units, 0)],
          ]}
        />
      </Section>
      <Section title="By ABC class">
        <Table
          head={['Class', 'Products', 'Pallets', 'Units', 'Value', 'Under one day']}
          align="lrrrrr"
          rows={(v.abc ?? []).map((g) => [
            g.abc,
            g.products,
            fmt(g.pallets, 0),
            fmt(g.units, 0),
            eur(g.eur),
            <span key="b" className={g.below_cover ? 'text-alert' : ''}>
              {g.below_cover}
            </span>,
          ])}
        />
      </Section>
      <Section title="Refill: products with less than one day of stock">
        {v.refill && v.refill.length > 0 ? (
          <>
            <p className="mb-2 text-muted">
              Pallets to order bring a product back to 3.5 days of demand, the level the hub is stocked for. The
              whole refill order is worth <span className="font-semibold text-ink">{eur(s.refill_eur)}</span>.
            </p>
            <Table
              head={['Product', 'Class', 'Units left', 'Demand per day', 'Days left', 'Pallets to order', 'Unit price', 'Order value']}
              align="llrrrrrr"
              rows={v.refill.map((r) => [
                `${r.product} ${r.name}`,
                r.abc,
                fmt(r.units, 0),
                fmt(r.daily_demand),
                <span key="d" className={r.cover_days === 0 ? 'text-alert' : ''}>
                  {fmt(r.cover_days, 2)}
                </span>,
                <span key="p" className="font-semibold">
                  {r.order_pallets}
                </span>,
                eur(r.unit_eur, 2),
                eur(r.order_eur),
              ])}
            />
          </>
        ) : (
          <p className="text-muted">Every product has at least one day of stock.</p>
        )}
      </Section>
    </>
  )
}

function DepotBody({ v, onOpen }: { v: SiteView; onOpen: (d: Detail) => void }) {
  const s = v.stock
  const t = v.today
  const f = v.fleet ?? {}
  return (
    <>
      <Section title="Stock at the depot">
        <p className="mb-2 text-muted">
          A depot holds what the hub sent today for tomorrow's deliveries, plus today's stops not delivered yet.
        </p>
        <Facts
          items={[
            ['Pallets on hand', fmt(s.pallets, 0)],
            ['For tomorrow', fmt(s.pallets_for_tomorrow, 0)],
            ['Left from today', fmt(s.pallets_left_today, 0)],
            ['Orders from the hub', fmt(s.orders, 0)],
            ['Units', fmt(s.units, 0)],
            ['Weight', `${fmt(s.kg, 0)} kg`],
            ['Value on hand', eur(s.eur)],
            ['Value from the hub', eur(s.eur_from_hub)],
          ]}
        />
      </Section>
      <Section title="Tomorrow's delivery trucks">
        <p>
          {fmt(s.pallets_for_tomorrow, 0)} pallets for {f.delivery_trucks} trucks of {f.pallets_per_truck} pallets (
          {f.capacity_pallets} in total).{' '}
          {f.extra_trucks_needed ? (
            <span className="font-semibold text-alert">
              Book {f.extra_trucks_needed} more delivery truck{f.extra_trucks_needed > 1 ? 's' : ''}.
            </span>
          ) : (
            'The fleet is enough.'
          )}
        </p>
      </Section>
      <Section title="Today's customer stops">
        <Facts
          items={[
            ['Planned', fmt(t.stops_planned, 0)],
            ['Delivered', fmt(t.stops_delivered, 0)],
            ['Late', fmt(t.stops_late, 0)],
            ['Pallets delivered', fmt(t.pallets_delivered, 0)],
          ]}
        />
      </Section>
      <Section title="Linehauls from the hub">
        <Table
          head={['Run', 'Truck', 'Orders', 'Status']}
          align="llrl"
          rows={(v.linehauls ?? []).map((l) => [
            <button key="b" onClick={() => onOpen({ type: 'load', id: l.id })} className="font-semibold underline">
              {l.id}
            </button>,
            l.vehicle,
            l.orders,
            l.status,
          ])}
        />
      </Section>
      <Section title="Customers to deliver tomorrow">
        {v.customers_tomorrow && v.customers_tomorrow.length > 0 ? (
          <Table
            head={['Customer', 'Town', 'Orders', 'Pallets', 'Value']}
            align="llrrr"
            rows={v.customers_tomorrow.map((c) => [c.customer, c.town, c.orders, c.pallets, eur(c.eur)])}
          />
        ) : (
          <p className="text-muted">Nothing from the hub has arrived yet.</p>
        )}
      </Section>
      {v.top_products && v.top_products.length > 0 && (
        <Section title="Most units waiting, by product">
          <Table
            head={['Product', 'Class', 'Units', 'kg', 'Value']}
            align="llrrr"
            rows={v.top_products.map((p) => [`${p.product} ${p.name}`, p.abc, fmt(p.units, 0), fmt(p.kg, 0), eur(p.eur)])}
          />
        </Section>
      )}
    </>
  )
}
