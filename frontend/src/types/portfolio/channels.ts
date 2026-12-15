export interface Channel {
  id: number
  name: string
  type: 'third_party' | 'bank' | 'broker' | 'direct'
  is_default: boolean
  is_archived: boolean
  is_used: boolean
}
