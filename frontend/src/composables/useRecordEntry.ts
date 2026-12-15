import { computed, reactive, ref, shallowRef, watch } from 'vue'
import { session } from '@/auth/session'
import type { User } from '@/api/auth'
import { ApiError } from '@/api/client'
import { createTransaction, fetchEntryRate, fetchHoldingOptions } from '@/api/portfolio'
import { tradePreview } from '@/components/overview/tradePreview'
import { createRequestId } from '@/components/overview/holdingAction'
import type { Asset, Channel, HoldingAction, HoldingOption, LedgerReceipt, Transaction, TransactionInput, TransferInput, Venue } from '@/types/portfolio'

type EntryKind = 'buy' | 'sell' | 'opening_balance' | HoldingAction | ''
export const ledgerRevision = ref(0)
export const ledgerReceipt = ref<LedgerReceipt | null>(null)
watch(() => session.user, () => {
  ledgerReceipt.value = null
  ledgerRevision.value = 0
}, { flush: 'sync' })

export function publishLedgerReceipt(owner: User | null, row: LedgerReceipt) {
  if (!owner || owner !== session.user) return
  ledgerReceipt.value = row
  ledgerRevision.value++
}

export const shanghaiDate = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date())

/** 回执丢失时，只能以原始参数和原键重试，避免将旧回执当作修改后的保存结果。 */
export function useEntrySubmission<Input extends TransactionInput | TransferInput, Result>(
  create: (data: Input) => Promise<Result>, onSaved: (result: Result) => void,
) {
  const busy = ref(false)
  const error = ref('')
  const pending = shallowRef<Input | null>(null)

  async function send(data: Input) {
    if (busy.value) return
    busy.value = true
    error.value = ''
    let result: Result
    try {
      result = await create(data)
    } catch (e) {
      // 重试时遇到鉴权或限流错误，仍不能确定第一次写入是否成功。
      if (e instanceof ApiError && e.status < 500 && e.status !== 408) {
        if (e.status === 400 || e.status === 409) pending.value = null
        error.value = e.message
      } else {
        pending.value = data
      }
      return
    } finally {
      busy.value = false
    }
    pending.value = null
    onSaved(result)
  }

  function save(data: Input) {
    if (!pending.value) return send({ ...data })
  }
  function retry() {
    if (pending.value) return send(pending.value)
  }
  return { busy, error, pending, save, retry }
}

function emptyForm() {
  return {
    asset: null as Asset | null, channel: null as Channel | null, sip_plan_id: null as number | null,
    venue: 'otc' as Venue, trade_date: shanghaiDate(), amount: '', shares: '', nav: '', fee: '',
    fx_rate: '', realized_gain: '', effective_application_date: '', submitted_at: '', notes: '',
  }
}

export function useRecordEntry(onSaved: (row: Transaction) => void) {
  const show = ref(false)
  const type = ref<EntryKind>('')
  const form = reactive(emptyForm())
  const today = ref(shanghaiDate())
  const { busy, error, pending, save, retry } = useEntrySubmission(createTransaction, onSaved)
  const requestId = ref('')
  const ratesError = ref('')
  const holdingsError = ref('')
  const holdings = ref<HoldingOption[]>([])
  const loadingHoldings = ref(false)
  const retryHoldings = ref(0)
  const retryRate = ref(0)
  let rateEdited = false
  const currency = computed(() => form.asset?.currency)
  const isOpening = computed(() => type.value === 'opening_balance')
  const otcBuy = computed(() => type.value === 'buy' && form.venue === 'otc')
  const otcSell = computed(() => type.value === 'sell' && form.venue === 'otc')
  const channelRestriction = computed(() => form.channel?.is_archived && !(otcBuy.value && form.sip_plan_id)
    ? '归档渠道只可补记原计划的实扣。请选择匹配的定投计划，或更换渠道。' : '')
  const available = computed(() => holdings.value.find(row =>
    row.asset_code === form.asset?.code && row.channel_id === form.channel?.id && row.venue === form.venue,
  )?.available_shares ?? '0.0000')

  watch(type, () => { Object.assign(form, emptyForm()); error.value = '' }, { flush: 'sync' })
  watch(() => [form.asset?.code, form.channel?.id, form.venue], () => { form.sip_plan_id = null }, { flush: 'sync' })
  watch(() => form.asset, asset => { if (!asset?.is_listed) form.venue = 'otc' })
  function editRate(value: string) {
    rateEdited = true
    form.fx_rate = value
  }

  watch([() => form.asset?.code, currency, () => form.trade_date, retryRate], async (
    [assetCode, code, day], [oldAsset, oldCode, oldDay], clean,
  ) => {
    let current = true
    clean(() => { current = false })
    if (assetCode !== oldAsset || code !== oldCode || day !== oldDay) {
      rateEdited = false
      form.fx_rate = ''
    }
    ratesError.value = ''
    if (!code || code === 'CNY' || !day || day > today.value) return
    try {
      const result = await fetchEntryRate(code, day)
      if (current && !rateEdited) form.fx_rate = result.fx_rate ?? ''
    } catch {
      if (current) ratesError.value = '未能加载当日汇率，可重试或手填成交汇率。'
    }
  })
  watch([() => type.value === 'sell', () => form.trade_date, retryHoldings], async ([sell, day], _, clean) => {
    let current = true
    clean(() => { current = false })
    holdings.value = []
    holdingsError.value = ''
    loadingHoldings.value = false
    if (!sell || !day || day > today.value) return
    loadingHoldings.value = true
    try {
      const rows = await fetchHoldingOptions(day)
      if (current) holdings.value = rows
    } catch {
      if (current) holdingsError.value = '可用份额读取失败。'
    } finally {
      if (current) loadingHoldings.value = false
    }
  })

  const preview = computed(() => tradePreview(type.value, form))

  function reset() {
    if (busy.value) return
    show.value = false
    type.value = ''
    Object.assign(form, emptyForm())
    error.value = ''
    pending.value = null
    requestId.value = ''
  }

  function open() {
    if (show.value) return
    today.value = shanghaiDate()
    requestId.value = createRequestId()
    show.value = true
  }

  function submit() {
    if (busy.value || !type.value || !form.asset || !form.channel || channelRestriction.value) return
    return save({
      type: type.value, venue: form.venue, asset_code: form.asset.code, channel_id: form.channel.id,
      trade_date: form.trade_date, fx_rate: currency.value === 'CNY' ? '1' : form.fx_rate,
      client_request_id: requestId.value, notes: form.notes,
      amount: form.amount || undefined, shares: form.shares || undefined,
      nav: isOpening.value ? undefined : form.nav || undefined,
      fee: isOpening.value ? undefined : form.fee || undefined,
      realized_gain: isOpening.value ? form.realized_gain || undefined : undefined,
      sip_plan_id: otcBuy.value ? form.sip_plan_id ?? undefined : undefined,
      effective_application_date: otcBuy.value || otcSell.value ? form.effective_application_date || undefined : undefined,
      submitted_at: (otcBuy.value || otcSell.value) && form.submitted_at ? form.submitted_at + '+08:00' : undefined,
    })
  }

  return { show, open, type, form, today, requestId, busy, error, pending, save, retry, available, channelRestriction, loadingHoldings,
    holdingsError, ratesError, retryHoldings, retryRate, editRate, currency, isOpening, otcBuy, otcSell, preview, submit, reset }
}
