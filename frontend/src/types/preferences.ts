/** 随登录账号保存的外观和行情源开关。 */
export interface UserPreferences {
  theme: 'system' | 'light' | 'dark'
  green_up: boolean
  price_sync_enabled: boolean
  fx_sync_enabled: boolean
}
