import { Sparkline } from '../charts/Sparkline'

interface Props {
  label: string
  value: string
  unit?: string
  note?: string
  noteTone?: 'default' | 'good'
  trend?: number[]
}

/** label · value · optional note · optional 12-point trend.
 *
 * The value uses the font's proportional figures: `tabular-nums` gives every
 * digit the width of a zero, which makes a number like 121 look loose at this
 * size. Tabular is for columns that must align vertically, not for headlines.
 */
export function StatTile({ label, value, unit, note, noteTone = 'default', trend }: Props) {
  return (
    <div className="card stat-tile">
      <div className="label">{label}</div>
      <div className="value">
        {value}
        {unit ? <span className="unit">{unit}</span> : null}
      </div>
      {note ? <div className={`note${noteTone === 'good' ? ' good' : ''}`}>{note}</div> : null}
      {trend && trend.length > 1 ? (
        <div className="spark">
          <Sparkline values={trend} />
        </div>
      ) : null}
    </div>
  )
}
