import assert from 'node:assert/strict'
import test from 'node:test'
import { nextTick, ref } from 'vue'
import { useTransferSelection } from '../src/components/transactions/useTransferSelection.ts'

test('重读持仓或切换来源场所时保留有效的转出和转入场所', async () => {
  const asset = ref({ code: 'LOF', is_listed: true })
  const holdings = ref([])
  const selection = useTransferSelection(asset, holdings)
  const both = ['otc', 'exchange'].map(venue => ({
    asset_code: 'LOF', channel_id: 1, channel_name: 'A', venue, available_shares: '50',
  }))

  holdings.value = both
  await nextTick()
  selection.fromVenue.value = 'exchange'
  selection.selectDestinationChannel(2)
  selection.toVenue.value = 'exchange'

  holdings.value = []
  await nextTick()
  assert.equal(selection.source.value, undefined)
  holdings.value = [...both]
  await nextTick()
  assert.equal(selection.source.value.venue, 'exchange')
  assert.equal(selection.validDestination.value, 'exchange')

  selection.fromVenue.value = 'otc'
  await nextTick()
  assert.equal(selection.validDestination.value, 'exchange')
  selection.fromVenue.value = 'exchange'
  holdings.value = [both[0]]
  await nextTick()
  assert.equal(selection.source.value, undefined)
  assert.equal(selection.validDestination.value, 'exchange')
})

test('换转入渠道时建议对应场所，同渠道同场所要求重选', async () => {
  const asset = ref({ code: 'LOF', is_listed: true })
  const holdings = ref([
    { asset_code: 'LOF', channel_id: 1, channel_name: 'A', venue: 'otc' },
    { asset_code: 'LOF', channel_id: 2, channel_name: 'B', venue: 'exchange' },
  ])
  const selection = useTransferSelection(asset, holdings)
  selection.selectSourceChannel(1)
  selection.selectDestinationChannel(2)
  assert.equal(selection.validDestination.value, 'exchange')
  selection.selectDestinationChannel(1)
  assert.equal(selection.validDestination.value, 'exchange')
  selection.toVenue.value = 'otc'
  assert.equal(selection.sameRow.value, true)
  selection.selectDestinationChannel(1)
  assert.equal(selection.sameRow.value, true)
  selection.selectDestinationChannel(2)
  asset.value = { code: 'OTC', is_listed: false }
  await nextTick()
  assert.equal(selection.validDestination.value, null)
})
