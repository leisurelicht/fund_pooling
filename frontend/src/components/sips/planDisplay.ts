import type { SIPPlan } from '@/types/portfolio'

export const statusLabel = { active: '进行中', paused: '已暂停', ended: '已结束' }
const weekdays = ['', '一', '二', '三', '四', '五', '六', '日']

export function frequencyLabel(plan: SIPPlan) {
  const weekday = weekdays[plan.deduction_day ?? 0] ?? ''
  switch (plan.frequency) {
    case 'daily': return '每日'
    case 'weekly': return `每周${weekday}`
    case 'biweekly': return `双周${weekday}`
    case 'monthly': return plan.deduction_day ? `每月 ${plan.deduction_day} 日` : '每月'
  }
}
