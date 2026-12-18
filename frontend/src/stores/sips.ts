const channelKey = (owner: number) => `sip-last-channel:${owner}`

export function lastChannel(owner: number): number | null {
  try { return Number(localStorage.getItem(channelKey(owner))) || null } catch { return null }
}

export function rememberChannel(owner: number, channel: number) {
  try { localStorage.setItem(channelKey(owner), String(channel)) } catch { /* Storage is optional. */ }
}

export function clearLastChannel(owner: number) {
  try { localStorage.removeItem(channelKey(owner)) } catch { /* Storage is optional. */ }
}
