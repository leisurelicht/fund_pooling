import type { Paginated } from '@/types/pagination'
import type { Currency } from '@/types/marketData'

export type SipFrequency = 'daily' | 'weekly' | 'biweekly' | 'monthly'

export interface SIPPlansResponse extends Paginated<SIPPlan> {
  page?: number
  /** 上海业务日的中国交易日历已降级为工作日判断。 */
  calendar_expired: boolean
  /** 当前用户匹配筛选的全部计划非空且均为已结束。 */
  all_ended: boolean
  due_plan_count: number
}

export interface SIPPlan {
  id: number
  version: string
  asset_code: string
  asset_name: string
  currency: Currency
  channel_id: number
  channel_name: string
  amount: string
  frequency: SipFrequency
  deduction_day: number | null
  on_non_trading: 'postpone' | 'skip'
  start_date: string
  end_type: 'unlimited' | 'by_count' | 'by_date'
  end_count: number | null
  end_date: string | null
  status: 'active' | 'paused' | 'ended'
  next_deduction_date: string | null
  next_scheduled_date: string | null
  current_postponement: { scheduled: string; execution: string } | null
  total_invested: string
  due_unconfirmed: number
  confirmed_count?: number
  pending_count?: number
  last_skip_reason: string | null
  last_skip_scheduled_date: string | null
  show_last_skip: boolean
}

export type SIPPlanTerms = Pick<SIPPlan,
  'amount' | 'frequency' | 'deduction_day' | 'on_non_trading' | 'end_type' | 'end_count' | 'end_date'
>
export type SIPPlanInput = SIPPlanTerms & Pick<SIPPlan, 'asset_code' | 'channel_id' | 'start_date'>

export interface SIPCreateRequest {
  id: string
  status: 'pending' | 'completed' | 'cancelled' | 'expired'
  terms: SIPPlanInput
  asset_name: string
  currency: Currency
  channel_name: string
  created_at: string
  expires_at: string
  plan_id: number | null
}
