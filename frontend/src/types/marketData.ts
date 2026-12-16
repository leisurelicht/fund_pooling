/** 所有账本共用的资产字典、价格和汇率。 */
export type Market = 'CN' | 'US'
export type Currency = 'CNY' | 'USD'
export type PriceKind = 'nav' | 'close' | 'iopv'
export type AssetType = 'stock' | 'mix' | 'bond' | 'index' | 'qdii' | 'fof' | 'money' | 'other'

export interface Asset {
  code: string
  name: string
  type: AssetType
  currency: Currency
  market: Market
  is_listed: boolean
  manager?: string | null
  risk_level?: string | null
  status: 'normal' | 'liquidated' | 'suspended'
}

export type ChartPriceKind = Extract<PriceKind, 'nav' | 'close'>

export interface PricePoint {
  date: string
  price: string
  source: 'auto' | 'manual'
}

export interface AssetPrice extends PricePoint {
  kind: PriceKind
}

export interface FxRate {
  date: string
  base: string
  quote: 'CNY'
  rate: string
  source: 'manual' | 'auto'
}
