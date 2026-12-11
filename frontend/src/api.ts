import { useEffect, useRef, useState } from 'react'

export type Vehicle = {
  id: string
  kind: 'linehaul' | 'delivery'
  lat: number
  lon: number
  moving: boolean
  late: boolean
  status: string
}

export type Mover = { id: string; kind: 'forklift' | 'picker'; x: number; y: number; busy: boolean; down: boolean }

export type Truck = {
  id: string
  direction: 'inbound' | 'outbound'
  site: string
  vehicle: string | null
  planned_arrival: string
  expected_arrival: string
  arrived: string | null
  planned_departure: string | null
  departed: string | null
  status: string
  orders: number
  orders_staged: number
  orders_loaded: number
}

export type Action = {
  id: string
  scenario_id: string
  changes: string[]
  rationale: string
  before: Record<string, number | null>
  after: Record<string, number | null>
  status: 'pending' | 'approved' | 'applied' | 'rejected'
  outcomes: [string, string][]
}

export type Frame = {
  t_s: number
  time: string
  playing: boolean
  speed: number
  version: number
  scenario_id: string
  vehicles: Vehicle[]
  movers: Mover[]
  doors: { id: string; truck: string | null; outbound: boolean }[]
  kpis: {
    as_of: string
    hub: Record<string, number | null>
    network: Record<string, number | null>
  }
  trucks: Truck[]
  disruptions: Record<string, string | number>[]
  actions: Action[]
}

export type NetworkNode = {
  id: string
  name: string
  kind: 'hub' | 'depot' | 'supplier' | 'town'
  lat: number
  lon: number
  depot: string | null
}

export type NetworkData = {
  source: string
  hub: string
  nodes: NetworkNode[]
  roads: Record<string, [number, number][]>
  tours: Record<string, string[][]>
}

export type LayoutData = {
  width: number
  length: number
  aisle_x: number[]
  bay_width: number
  levels: number
  bins: [string, number, 'L' | 'R', number, number, number, number][]
  doors: { id: string; x: number; y: number }[]
  pack_station: { x: number; y: number }
}

export type KpiHistory = {
  hub: ({ t_s: number } & Record<string, number | null>)[]
  network: ({ t_s: number } & Record<string, number | null>)[]
}

export async function getJson<T>(url: string): Promise<T> {
  const r = await fetch(url)
  if (!r.ok) throw new Error(`${url}: ${r.status}`)
  return (await r.json()) as T
}

export async function postJson<T>(url: string, body?: unknown): Promise<T> {
  const r = await fetch(url, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error((data as { detail?: string }).detail ?? `${url}: ${r.status}`)
  return data as T
}

/** Live frames from the WebSocket, reconnecting after a drop. */
export function useLive(): { frame: Frame | null; connected: boolean } {
  const [frame, setFrame] = useState<Frame | null>(null)
  const [connected, setConnected] = useState(false)
  const retry = useRef<number | undefined>(undefined)
  useEffect(() => {
    let socket: WebSocket | null = null
    let closed = false
    const open = () => {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      socket = new WebSocket(`${proto}://${location.host}/ws`)
      socket.onopen = () => setConnected(true)
      socket.onmessage = (e) => setFrame(JSON.parse(e.data as string) as Frame)
      socket.onclose = () => {
        setConnected(false)
        if (!closed) retry.current = window.setTimeout(open, 1500)
      }
    }
    open()
    return () => {
      closed = true
      window.clearTimeout(retry.current)
      socket?.close()
    }
  }, [])
  return { frame, connected }
}

export function useFetch<T>(url: string, refreshMs?: number, dep?: unknown): T | null {
  const [data, setData] = useState<T | null>(null)
  useEffect(() => {
    let alive = true
    const load = () =>
      getJson<T>(url)
        .then((d) => alive && setData(d))
        .catch(() => undefined)
    load()
    const id = refreshMs ? window.setInterval(load, refreshMs) : undefined
    return () => {
      alive = false
      window.clearInterval(id)
    }
  }, [url, refreshMs, dep])
  return data
}

export const KPI_LABELS: Record<string, [string, string, 'up' | 'down' | 'none']> = {
  on_time_pct: ['Hub orders on time', '%', 'up'],
  orders_per_hour: ['Orders loaded, last hour', '', 'none'],
  backlog_lines: ['Lines released, not loaded', '', 'none'],
  avg_pick_travel_m: ['Pick travel per line', 'm', 'down'],
  dock_wait_min: ['Dock waiting', 'min', 'down'],
  dock_util_pct: ['Dock utilization', '%', 'none'],
  forklift_util_pct: ['Forklift utilization', '%', 'none'],
  delivery_on_time_pct: ['Customer stops on time', '%', 'up'],
  fleet_km: ['Fleet kilometres', 'km', 'none'],
  linehaul_delay_min: ['Linehaul delay at depot', 'min', 'down'],
  trucks_on_road: ['Trucks on the road', '', 'none'],
}

export function fmt(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined) return '–'
  return v.toLocaleString('en-US', { maximumFractionDigits: digits, minimumFractionDigits: 0 })
}
