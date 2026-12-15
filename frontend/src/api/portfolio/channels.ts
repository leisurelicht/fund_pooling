import { request } from '../client'
import type { Channel, Paginated } from '@/types/portfolio'

export async function fetchChannels(
  _params: Record<string, string> = {},
): Promise<Paginated<Channel>> {
  const qs = new URLSearchParams(_params).toString()
  return request(`/portfolio/channels/${qs ? '?' + qs : ''}`)
}

export async function createChannel(
  _payload: Record<string, string>,
): Promise<Channel> {
  return request('/portfolio/channels/', { method: 'POST', body: JSON.stringify(_payload) })
}

export async function updateChannel(
  _id: number,
  _payload: Record<string, unknown>,
): Promise<Channel> {
  return request(`/portfolio/channels/${_id}/`, { method: 'PATCH', body: JSON.stringify(_payload) })
}

export async function deleteChannel(_id: number): Promise<void> {
  return request(`/portfolio/channels/${_id}/`, { method: 'DELETE' })
}
