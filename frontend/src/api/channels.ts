import { ledgerRequest } from './ledger'
import type { Channel, NewUserChannel, UserChannel, UserChannelUpdate } from '@/types/channels'
import type { Paginated } from '@/types/pagination'

export function fetchChannelPresets(): Promise<Channel[]> {
  return ledgerRequest('/channels/presets/')
}

export function fetchUserChannels(
  params: Record<string, string> = {},
): Promise<Paginated<UserChannel>> {
  const qs = new URLSearchParams(params).toString()
  return ledgerRequest(`/channels/${qs ? '?' + qs : ''}`)
}

export function createUserChannel(data: NewUserChannel): Promise<UserChannel> {
  const body = 'preset_id' in data
    ? { preset_id: data.preset_id, alias: data.alias }
    : { name: data.name, type: data.type }
  return ledgerRequest('/channels/', { method: 'POST', body: JSON.stringify(body) })
}

export function updateUserChannel(id: number, data: UserChannelUpdate): Promise<UserChannel> {
  return ledgerRequest(`/channels/${id}/`, { method: 'PATCH', body: JSON.stringify(data) })
}

export function deleteUserChannel(id: number): Promise<void> {
  return ledgerRequest(`/channels/${id}/`, { method: 'DELETE' })
}
