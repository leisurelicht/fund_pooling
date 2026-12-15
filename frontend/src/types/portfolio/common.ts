export type Venue = 'exchange' | 'otc'
export type Market = 'CN' | 'US'
export type Currency = 'CNY' | 'USD'
export type PriceKind = 'nav' | 'close' | 'iopv'
export type AssetType = 'stock' | 'mix' | 'bond' | 'index' | 'qdii' | 'fof' | 'money' | 'other'

export interface Paginated<T> {
  count: number
  next: string | null
  previous: string | null
  results: T[]
}
