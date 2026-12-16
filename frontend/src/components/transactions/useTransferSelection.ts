import { computed, ref, watch, type Ref } from 'vue'
import type { Asset } from '@/types/marketData'
import type { HoldingOption, Venue } from '@/types/transactions'

// Dated holdings validate the selected endpoints. Only a channel selection may suggest a new venue.
export function useTransferSelection(asset: Ref<Asset | null>, holdings: Ref<HoldingOption[]>) {
  const fromChannel = ref<number | null>(null)
  const toChannel = ref<number | null>(null)
  const fromVenue = ref<Venue | null>(null)
  const toVenue = ref<Venue | null>(null)
  const assetRows = computed(() => holdings.value.filter(row => row.asset_code === asset.value?.code))
  const channels = computed(() => new Map(assetRows.value.map(row => [row.channel_id, row.channel_name])))
  const sourceRows = computed(() => assetRows.value.filter(row => row.channel_id === fromChannel.value))
  const source = computed(() => sourceRows.value.find(row => row.venue === fromVenue.value))
  const venues = computed<Venue[]>(() => asset.value?.is_listed ? ['otc', 'exchange'] : ['otc'])
  const validDestination = computed(() => toVenue.value && venues.value.includes(toVenue.value) ? toVenue.value : null)
  const sameRow = computed(() => !!source.value && toChannel.value === fromChannel.value && toVenue.value === fromVenue.value)

  function selectSourceChannel(id: number) {
    const rows = assetRows.value.filter(row => row.channel_id === id)
    fromChannel.value = id
    if (!rows.some(row => row.venue === fromVenue.value)) fromVenue.value = rows[0]?.venue ?? null
  }
  watch(channels, options => {
    if (fromChannel.value === null && options.size === 1) selectSourceChannel([...options.keys()][0]!)
  })
  function selectDestinationChannel(id: number | null) {
    if (id === toChannel.value) return
    toChannel.value = id
    const held = assetRows.value.filter(row => row.channel_id === id).map(row => row.venue)
    const preferred = [...held, ...venues.value]
    toVenue.value = preferred.find(venue => venues.value.includes(venue)
      && (id !== fromChannel.value || venue !== fromVenue.value)) ?? null
  }

  return { assetRows, channels, sourceRows, source, venues, fromChannel, fromVenue, toChannel, toVenue,
    validDestination, sameRow, selectSourceChannel, selectDestinationChannel }
}
