/** 系统目录中的平台，添加状态只针对当前登录用户。 */
export interface Channel {
  id: number
  name: string
  type: 'third_party' | 'bank' | 'broker' | 'direct'
  user_channel_id: number | null
  is_archived: boolean
}

/** 交易、定投和所有账本筛选使用此处的 id，name 和 type 为实际展示值。 */
export interface UserChannel {
  id: number
  name: string
  type: Channel['type'] | ''
  preset_id: number | null
  preset_name: string | null
  alias: string
  is_default: boolean
  is_archived: boolean
  is_used: boolean
}

export type NewUserChannel =
  | { preset_id: number; alias?: string }
  | { name: string; type: Channel['type'] }

export type UserChannelUpdate =
  | { alias: string }
  | { name: string; type?: Channel['type'] }
  | { is_default: true }
  | { is_archived: boolean }

export const channelTypes: Record<Channel['type'], string> = {
  third_party: '第三方平台', bank: '银行', broker: '券商', direct: '直销',
}
