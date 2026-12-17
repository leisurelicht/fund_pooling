import { request } from './client'
import { countKeys, type LedgerCounts } from '@/types/dataManagement'

export class DataReceiptError extends Error {}

function readCounts(data: LedgerCounts, ownerId: number): LedgerCounts {
  if (data?.user_id !== ownerId) {
    throw new DataReceiptError('当前登录账号已变化，请刷新页面后再操作。')
  }
  if (!countKeys.every(key => Number.isSafeInteger(data[key]) && data[key] >= 0)) {
    throw new DataReceiptError('未收到完整的账本统计，请重试。')
  }
  return data
}

export async function fetchDataStats(ownerId: number): Promise<LedgerCounts> {
  const result = await request<LedgerCounts>('/data-management/stats/', {
    headers: { 'X-User-Id': String(ownerId) }, cache: 'no-store',
  })
  return readCounts(result, ownerId)
}

export async function clearData(data: { confirm_text: string; user_id: number }): Promise<LedgerCounts> {
  const result = await request<LedgerCounts>('/data-management/clear/', {
    method: 'POST', headers: { 'X-User-Id': String(data.user_id) }, body: JSON.stringify(data),
  })
  return readCounts(result, data.user_id)
}
