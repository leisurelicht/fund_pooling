import { requiresCodeQuery } from '../utils/assetCode.ts'

export function assetDetailLocation(code: string) {
  return requiresCodeQuery(code)
    ? { name: 'asset-detail', params: { code: '' }, query: { code } }
    : { name: 'asset-detail', params: { code } }
}
