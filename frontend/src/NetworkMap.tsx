import { geoMercator, geoPath } from 'd3-geo'
import type { Feature, FeatureCollection, Geometry } from 'geojson'
import { useMemo, useState } from 'react'
import { feature } from 'topojson-client'
import type { GeometryCollection, Topology } from 'topojson-specification'
import countries50m from 'world-atlas/countries-50m.json'
import type { Frame, NetworkData } from './api'

const W = 900
const H = 560
// ISO numeric ids: Czechia, Slovakia and their neighbours for context
const FOCUS = new Set(['203', '703'])
const NEAR = new Set(['040', '348', '616', '276', '804'])

type Props = {
  net: NetworkData
  frame: Frame | null
  onHub: () => void
  onSite: (id: string) => void
  onVehicle: (id: string) => void
  showTours: boolean
}

export default function NetworkMap({ net, frame, onHub, onSite, onVehicle, showTours }: Props) {
  const [hover, setHover] = useState<string | null>(null)
  const { projection, land } = useMemo(() => {
    const topo = countries50m as unknown as Topology<{ countries: GeometryCollection }>
    const all = feature(topo, topo.objects.countries) as FeatureCollection<Geometry>
    const land = all.features.filter((f) => FOCUS.has(String(f.id)) || NEAR.has(String(f.id)))
    const focus: FeatureCollection<Geometry> = {
      type: 'FeatureCollection',
      features: all.features.filter((f) => FOCUS.has(String(f.id))),
    }
    const projection = geoMercator().fitExtent(
      [
        [16, 16],
        [W - 16, H - 16],
      ],
      focus,
    )
    return { projection, land }
  }, [])
  const path = geoPath(projection)
  const xy = (lat: number, lon: number) => projection([lon, lat]) ?? [0, 0]
  const nodes = useMemo(() => Object.fromEntries(net.nodes.map((n) => [n.id, n])), [net])

  const roadLine = (pts: [number, number][]) =>
    pts.map(([lat, lon], i) => `${i ? 'L' : 'M'}${xy(lat, lon).join(',')}`).join('')
  const mainRoads = Object.entries(net.roads).filter(([k]) => !k.includes(':'))
  const townRoads = Object.entries(net.roads).filter(([k]) => k.includes(':'))

  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="h-full w-full" role="img" aria-label="Network map">
      {land.map((f: Feature<Geometry>) => (
        <path
          key={String(f.id)}
          d={path(f) ?? ''}
          fill={FOCUS.has(String(f.id)) ? 'var(--panel)' : 'var(--field)'}
          stroke="var(--line)"
          strokeWidth={1}
        />
      ))}
      {townRoads.map(([k, pts]) => (
        <path key={k} d={roadLine(pts)} fill="none" stroke="var(--line)" strokeWidth={1} />
      ))}
      {mainRoads.map(([k, pts]) => (
        <path key={k} d={roadLine(pts)} fill="none" stroke="var(--muted)" strokeOpacity={0.55} strokeWidth={1.6} />
      ))}
      {showTours &&
        Object.entries(net.tours).flatMap(([depot, tours]) =>
          tours.map((seq, i) => (
            <polyline
              key={`${depot}-${i}`}
              points={seq.map((id) => xy(nodes[id].lat, nodes[id].lon).join(',')).join(' ')}
              fill="none"
              stroke="var(--ink)"
              strokeOpacity={0.35}
              strokeDasharray="3 3"
              strokeWidth={1}
            />
          )),
        )}
      {net.nodes.map((n) => {
        const [x, y] = xy(n.lat, n.lon)
        if (n.kind === 'town')
          return <circle key={n.id} cx={x} cy={y} r={2.2} fill="var(--muted)" onMouseEnter={() => setHover(n.name)} onMouseLeave={() => setHover(null)} />
        if (n.kind === 'supplier')
          return <rect key={n.id} x={x - 3} y={y - 3} width={6} height={6} fill="none" stroke="var(--muted)" strokeWidth={1.2} onMouseEnter={() => setHover(`${n.name} (supplier)`)} onMouseLeave={() => setHover(null)} />
        const hub = n.kind === 'hub'
        return (
          <g key={n.id} onClick={hub ? onHub : () => onSite(n.id)} className="cursor-pointer">
            {hub ? (
              <rect x={x - 7} y={y - 7} width={14} height={14} fill="var(--ink)" />
            ) : (
              <circle cx={x} cy={y} r={5.5} fill="var(--panel)" stroke="var(--ink)" strokeWidth={2} />
            )}
            <text x={x + 10} y={y + 4} fontSize={13} fontWeight={600} fill="var(--ink)">
              {hub ? 'Žilina hub' : n.name}
            </text>
          </g>
        )
      })}
      {frame?.vehicles.map((v) => {
        const [x, y] = xy(v.lat, v.lon)
        const r = v.kind === 'linehaul' ? 4.5 : 3.2
        return (
          <g
            key={v.id}
            onClick={() => onVehicle(v.id)}
            className="cursor-pointer"
            style={{ transform: `translate(${x}px, ${y}px)`, transition: 'transform 200ms linear' }}
          >
            <circle r={10} fill="transparent" />
            <circle
              r={r}
              fill={v.late ? 'var(--alert)' : v.moving ? 'var(--ink)' : 'var(--panel)'}
              stroke={v.late ? 'var(--alert)' : 'var(--ink)'}
              strokeWidth={1.4}
              onMouseEnter={() => setHover(`${v.id}: ${v.status}`)}
              onMouseLeave={() => setHover(null)}
            />
          </g>
        )
      })}
      {hover && (
        <text x={16} y={H - 14} fontSize={13} fill="var(--ink)">
          {hover}
        </text>
      )}
    </svg>
  )
}
