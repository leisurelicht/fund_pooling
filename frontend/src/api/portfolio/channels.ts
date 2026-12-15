import { request } from '../client'
import type { Channel, Paginated } from '@/types/portfolio'

export async function fetchChannels(
  params: Record<string, string> = {},
): Promise<Paginated<Channel>> {
  const qs = new URLSearchParams(params).toString()
  return request(`/portfolio/channels/${qs ? '?' + qs : ''}`)
}

export async function createChannel(
  { name, type }: Pick<Channel, 'name' | 'type'>,
): Promise<Channel> {
  return request('/portfolio/channels/', { method: 'POST', body: JSON.stringify({ name, type }) })
}

export async function updateChannel(
  id: number,
  data: Partial<Pick<Channel, 'name' | 'is_default' | 'is_archived'>>,
): Promise<Channel> {
  return request(`/portfolio/channels/${id}/`, { method: 'PATCH', body: JSON.stringify(data) })
}

export async function deleteChannel(_id: number): Promise<void> {
  return request(`/portfolio/channels/${_id}/`, { method: 'DELETE' })
}
