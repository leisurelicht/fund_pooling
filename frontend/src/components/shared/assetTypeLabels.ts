import type { AssetType } from '@/types/marketData'

export const assetTypeLabels: Record<AssetType, string> = {
  stock: '股票型', mix: '混合型', bond: '债券型', index: '指数型',
  qdii: 'QDII', fof: 'FOF', money: '货币型', other: '其他',
}
