import { useEffect, useRef } from 'react'
import type { Frame, LayoutData } from './api'

type Props = { layout: LayoutData; frame: Frame | null; abc: Record<string, string> | null; dark: boolean }

const PAD = 24
const FRONT = 18 // metres in front of the racks: dock doors and pack station

/** Top view of the hub on a 2D canvas: racks shaded by the ABC class they hold,
 * forklifts (squares) and pickers (circles) moving along the aisles, dock doors. */
export default function HubFloor({ layout, frame, abc, dark }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const box = useRef<HTMLDivElement>(null)
  const prev = useRef<Map<string, { x: number; y: number }>>(new Map())
  const target = useRef<Frame | null>(null)
  useEffect(() => {
    target.current = frame
  }, [frame])

  useEffect(() => {
    const el = canvas.current!
    const ctx = el.getContext('2d')!
    let raf = 0
    const css = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim()

    // Group the three levels of a bay into one rack cell for the top view.
    const cells = new Map<string, { x: number; y: number; ids: string[] }>()
    for (const [id, aisle, side, bay, , x, y] of layout.bins) {
      const key = `${aisle}-${side}-${bay}`
      const c = cells.get(key) ?? { x, y, ids: [] }
      c.ids.push(id)
      cells.set(key, c)
    }
    const rackDepth = 1.2

    const draw = () => {
      const w = box.current!.clientWidth
      const h = box.current!.clientHeight
      const dpr = window.devicePixelRatio || 1
      if (el.width !== w * dpr || el.height !== h * dpr) {
        el.width = w * dpr
        el.height = h * dpr
        el.style.width = `${w}px`
        el.style.height = `${h}px`
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      ctx.clearRect(0, 0, w, h)
      // World: x across the aisles, y from the front wall (doors) into the racks.
      // In a wide panel the hub is drawn lying down, front wall on the left.
      const spanY = layout.length + FRONT
      const wide = w > h
      const sw = wide ? spanY : layout.width
      const sh = wide ? layout.width : spanY
      const s = Math.min((w - 2 * PAD) / sw, (h - 2 * PAD) / sh)
      const ox = (w - sw * s) / 2
      const oy = (h - sh * s) / 2
      const P = (x: number, y: number): [number, number] =>
        wide ? [ox + (y + FRONT) * s, oy + x * s] : [ox + x * s, oy + (layout.length - y) * s]
      const rect = (x0: number, y0: number, x1: number, y1: number): [number, number, number, number] => {
        const [ax, ay] = P(x0, y0)
        const [bx, by] = P(x1, y1)
        return [Math.min(ax, bx), Math.min(ay, by), Math.abs(bx - ax), Math.abs(by - ay)]
      }

      const ink = css('--ink')
      const muted = css('--muted')
      const line = css('--line')
      const alert = css('--alert')
      const shade: Record<string, string> = dark
        ? { A: '#d8d8d4', B: '#8a8a86', C: '#4a4b4e' }
        : { A: '#2b2b2b', B: '#8c8c88', C: '#cfcfca' }

      ctx.strokeStyle = line
      ctx.lineWidth = 1
      ctx.strokeRect(...rect(0, 0, layout.width, layout.length))

      for (const c of cells.values()) {
        const classes = c.ids.map((id) => abc?.[id]).filter(Boolean) as string[]
        const best = classes.includes('A') ? 'A' : classes.includes('B') ? 'B' : classes.includes('C') ? 'C' : null
        const left = c.x < layout.aisle_x.reduce((a, b) => (Math.abs(b - c.x) < Math.abs(a - c.x) ? b : a))
        const x0 = left ? c.x - rackDepth : c.x
        const [rx, ry, rw, rh] = rect(x0, c.y - layout.bay_width / 2 + 0.05, x0 + rackDepth, c.y + layout.bay_width / 2 - 0.05)
        ctx.fillStyle = best ? shade[best] : line
        ctx.globalAlpha = best ? 0.35 + 0.65 * (classes.length / c.ids.length) : 0.5
        ctx.fillRect(rx, ry, rw, rh)
        ctx.globalAlpha = 1
      }

      // doors and pack station
      ctx.font = '600 11px "IBM Plex Sans", sans-serif'
      ctx.textBaseline = 'middle'
      for (const d of target.current?.doors ?? []) {
        const geo = layout.doors.find((g) => g.id === d.id)!
        const r = rect(geo.x - 2, geo.y - 1, geo.x + 2, geo.y + 1)
        ctx.fillStyle = d.truck ? ink : 'transparent'
        ctx.strokeStyle = ink
        ctx.fillRect(...r)
        ctx.strokeRect(...r)
        ctx.fillStyle = muted
        const label = d.truck ? `${d.id} ${d.truck}` : d.id
        if (wide) ctx.fillText(label, r[0], r[1] - 9)
        else ctx.fillText(d.id, r[0], r[1] + r[3] + 10)
      }
      const ps = rect(layout.pack_station.x - 3, layout.pack_station.y - 1, layout.pack_station.x + 3, layout.pack_station.y + 1)
      ctx.strokeStyle = muted
      ctx.strokeRect(...ps)
      ctx.fillStyle = muted
      ctx.fillText('Pack station', ps[0] + ps[2] + 4, ps[1] + ps[3] + 8)

      // movers, eased towards the latest position
      for (const m of target.current?.movers ?? []) {
        const p = prev.current.get(m.id) ?? { x: m.x, y: m.y }
        p.x += (m.x - p.x) * 0.25
        p.y += (m.y - p.y) * 0.25
        prev.current.set(m.id, p)
        const [mx, my] = P(p.x, p.y)
        ctx.fillStyle = m.down ? alert : m.busy ? ink : 'transparent'
        ctx.strokeStyle = m.down ? alert : ink
        ctx.lineWidth = 1.5
        if (m.kind === 'forklift') {
          ctx.fillRect(mx - 5, my - 5, 10, 10)
          ctx.strokeRect(mx - 5, my - 5, 10, 10)
        } else {
          ctx.beginPath()
          ctx.arc(mx, my, 4, 0, Math.PI * 2)
          ctx.fill()
          ctx.stroke()
        }
      }
      raf = requestAnimationFrame(draw)
    }
    raf = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(raf)
  }, [layout, abc, dark])

  return (
    <div ref={box} className="relative h-full w-full">
      <canvas ref={canvas} aria-label="Hub floor plan" />
    </div>
  )
}
