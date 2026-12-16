import type { Currency } from '@/types/marketData'
import type { SIPPlan } from '@/types/portfolio'
import { money, originalMoney } from '../../utils/numberDisplay.ts'

export const statusLabel = { active: '进行中', paused: '已暂停', ended: '已结束' }
const weekdays = ['', '一', '二', '三', '四', '五', '六', '日']

export function frequencyLabel(plan: Pick<SIPPlan, 'frequency' | 'deduction_day'>) {
  const weekday = weekdays[plan.deduction_day ?? 0] ?? ''
  switch (plan.frequency) {
    case 'daily': return '每日'
    case 'weekly': return `每周${weekday}`
    case 'biweekly': return `双周${weekday}`
    case 'monthly': return plan.deduction_day ? `每月${plan.deduction_day}日` : '每月'
  }
}

export function planMoney(value: string, currency: Currency): string {
  return currency === 'CNY' ? money(value) : originalMoney(value, currency)
}

export function progressLabel(plan: SIPPlan): string {
  const { end_count: target, confirmed_count: confirmed, pending_count: pending } = plan
  if (plan.end_type !== 'by_count' || target == null || confirmed == null || pending == null) return ''
  if (confirmed > target) {
    return `目标 ${target} 期，实际完成 ${confirmed} 期${pending ? `，${pending} 笔待确认` : ''}`
  }
  return `${confirmed}/${target} 期已确认，${pending} 笔待确认`
}

export function skipLabel(plan: SIPPlan): string {
  if (!plan.show_last_skip || !plan.last_skip_scheduled_date) return ''
  const day = plan.last_skip_scheduled_date.slice(5)
  if (plan.last_skip_reason === 'fx_unavailable') return `${day} 缺少汇率，未生成扣款记录`
  if (plan.frequency === 'daily') return ''
  switch (plan.last_skip_reason) {
    case 'postpone_exceeded': return `${day} 休市，未执行`
    case 'domestic_holiday': return `${day} 本期跳过`
    case 'overseas_holiday': return `${day} 本期跳过（海外休市）`
    default: return ''
  }
}

export function postponementLabel(plan: SIPPlan): string {
  if (plan.frequency === 'daily' || !plan.current_postponement) return ''
  const { scheduled, execution } = plan.current_postponement
  return `${scheduled.slice(5)} 顺延至 ${execution.slice(5)}`
}
