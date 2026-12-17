export const ranges = { month: '近30天', quarter: '近90天', year: '近365天', all: '全部' } as const
export type PerformanceRange = keyof typeof ranges

export interface GainPoint {
  date: string
  total_gain: string | null
  holding_gain: string | null
  realized_gain: string
  missing_price: number
  missing_fx: number
  estimated: boolean
}

export interface MonthGain {
  start: string
  end: string
  gain: string | null
  unavailable_days: number
  estimated: boolean
}

export interface PerformanceReport {
  points: GainPoint[]
  months: MonthGain[]
}
