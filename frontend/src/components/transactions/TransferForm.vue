<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { createTransfer, fetchHoldingOptions } from '@/api/portfolio'
import { session } from '@/auth/session'
import AssetSearchSelect from '@/components/shared/AssetSearchSelect.vue'
import ChannelDropdown from '@/components/shared/ChannelDropdown.vue'
import { createRequestId } from '@/utils/requestId'
import EntryRetry from '@/components/entry/EntryRetry.vue'
import { shareCount } from '@/utils/numberDisplay'
import { shanghaiDate } from '@/utils/date'
import { useEntrySubmission } from '@/composables/useEntrySubmission'
import { publishLedgerReceipt } from '@/stores/ledger'
import { useTransferSelection } from './useTransferSelection'
import type { Asset, HoldingOption, Venue } from '@/types/portfolio'

const emit = defineEmits<{ close: [] }>()
const owner = session.user
const requestId = createRequestId()
const today = shanghaiDate()
const day = ref(today)
const asset = ref<Asset | null>(null)
const shares = ref('')
const fee = ref('0')
const { busy, error: saveError, pending, save, retry: retrySave } = useEntrySubmission(createTransfer, ([out]) => {
  if (out) publishLedgerReceipt(owner, out)
  emit('close')
})
const loading = ref(false)
const loadError = ref('')
const retry = ref(0)
const holdings = ref<HoldingOption[]>([])
const { assetRows, channels, sourceRows, source, venues, fromChannel, fromVenue, toChannel, toVenue,
  validDestination, sameRow, selectSourceChannel, selectDestinationChannel } = useTransferSelection(asset, holdings)
const needsSource = computed(() => asset.value && !loading.value && !loadError.value && day.value && day.value <= today
  && fromChannel.value !== null && !source.value)
const venueName = (venue: Venue) => venue === 'exchange' ? '场内' : '场外'

watch([day, retry], async ([date], _, clean) => {
  let current = true
  clean(() => { current = false })
  holdings.value = []
  loadError.value = ''
  loading.value = false
  if (!date || date > today) return
  loading.value = true
  try {
    const rows = await fetchHoldingOptions(date)
    if (current) holdings.value = rows
  } catch {
    if (current) loadError.value = '持仓读取失败。'
  } finally {
    if (current) loading.value = false
  }
}, { immediate: true })
function venueValue(event: Event): Venue {
  return (event.target as HTMLSelectElement).value as Venue
}
function submit() {
  if (busy.value || !source.value || !toChannel.value || !validDestination.value || sameRow.value || !asset.value) return
  return save({
    asset_code: asset.value.code, from_channel_id: source.value.channel_id, from_venue: source.value.venue,
    to_channel_id: toChannel.value, to_venue: validDestination.value, shares: shares.value, trade_date: day.value,
    fee: fee.value || undefined, client_request_id: requestId,
  })
}
</script>

<template>
  <Teleport to="body">
    <div class="backdrop" @click.self="!busy && emit('close')" @keydown.esc="!busy && emit('close')">
      <form role="dialog" aria-modal="true" aria-labelledby="transfer-title" @submit.prevent="submit">
        <h2 id="transfer-title">持仓转移</h2>
        <fieldset :disabled="busy || !!pending">
          <label for="transfer-asset">资产</label>
          <AssetSearchSelect input-id="transfer-asset" @select="asset = $event" @clear="asset = null" />
          <label>日期<input v-model="day" type="date" :max="today" required /></label>
          <p v-if="loadError" role="alert">{{ loadError }} <button type="button" @click="retry++">重试</button></p>
          <p v-else-if="loading" role="status">正在读取当日持仓…</p>
          <p v-else-if="asset && !assetRows.length" role="status">该资产当日没有持仓。</p>
          <div class="row">
            <label>转出渠道<select :value="channels.has(fromChannel ?? -1) ? fromChannel : ''" required
              @change="selectSourceChannel(Number(($event.target as HTMLSelectElement).value))">
              <option value="" disabled>选择渠道</option>
              <option v-for="[id, name] in channels" :key="id" :value="id">{{ name }}</option>
            </select></label>
            <label>转出场所<select :value="source?.venue ?? ''" required @change="fromVenue = venueValue($event)">
              <option value="" disabled>选择场所</option>
              <option v-for="row in sourceRows" :key="row.venue" :value="row.venue">{{ venueName(row.venue) }}</option>
            </select></label>
          </div>
          <p v-if="source" role="status">当日可用 {{ shareCount(source.available_shares) }} 份</p>
          <p v-else-if="needsSource && assetRows.length" role="status">原转出持仓在所选日期不可用，请重新选择转出渠道或场所。</p>
          <fieldset class="row" :disabled="loading || !asset || !!loadError">
            <div><label for="transfer-to">转入渠道</label><ChannelDropdown :model-value="toChannel" input-id="transfer-to" @update:model-value="selectDestinationChannel" /></div>
            <label>转入场所<select :value="validDestination ?? ''" required @change="toVenue = venueValue($event)">
              <option value="" disabled>选择场所</option>
              <option v-for="venue in venues" :key="venue" :value="venue">{{ venueName(venue) }}</option>
            </select></label>
          </fieldset>
          <p v-if="asset && toChannel && !validDestination" role="status">请为该资产选择转入场所。</p>
          <p v-if="sameRow" role="alert">请选择不同的转入渠道或场所。</p>
          <label>转移份额<input v-model="shares" inputmode="numeric" pattern="[1-9][0-9]{0,13}" required title="请输入正整数份额" /></label>
          <label>结转成本<input readonly placeholder="提交后由系统计算" /></label>
          <label>转托管费（{{ asset?.currency ?? '原币' }}）<input v-model="fee" inputmode="decimal" pattern="[0-9]+(\.[0-9]{1,2})?" /></label>
          <p v-if="saveError" role="alert">{{ saveError }}</p>
          <footer v-if="!pending">
            <button type="button" @click="emit('close')">取消</button>
            <button type="submit" :disabled="busy || !source || !toChannel || !validDestination || sameRow">{{ busy ? '保存中…' : '确认转移' }}</button>
          </footer>
        </fieldset>
        <EntryRetry v-if="pending" :entry="pending" :busy="busy" @retry="retrySave" @close="emit('close')" />
      </form>
    </div>
  </Teleport>
</template>

<style scoped>
.backdrop { position: fixed; inset: 0; z-index: 202; display: grid; place-items: center; padding: 12px; background: #0006; }
form { box-sizing: border-box; width: min(460px, 100%); max-height: 92dvh; overflow: auto; padding: 20px; color: var(--text); background: var(--surface); border-radius: 12px; }
h2 { margin: 0 0 14px; font-size: 20px; }
fieldset { display: grid; gap: 8px; padding: 0; border: 0; }
.row { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
label { display: grid; gap: 4px; font-size: 14px; }
input, select, button { box-sizing: border-box; padding: 8px 10px; border: 1px solid var(--border); border-radius: 6px; font: inherit; background: var(--surface); color: var(--text); }
input:read-only { background: var(--surface-muted); }
footer { display: flex; justify-content: end; gap: 8px; margin-top: 6px; }
button { cursor: pointer; }
button[type="submit"] { background: var(--accent); color: var(--on-accent, white); }
button:disabled { opacity: 0.5; cursor: default; }
p { margin: 0; font-size: 13px; color: var(--text-muted); }
[role="alert"] { color: var(--error); }
</style>
