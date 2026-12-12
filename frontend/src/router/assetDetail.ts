// Only unreserved URL characters can travel unchanged through a browser and HTTP routing.
// A dot segment is resolved even when its dots were originally percent-encoded.
export function requiresCodeQuery(code: string): boolean {
  return code === '.' || code === '..' || /[^A-Za-z0-9._~-]/.test(code)
}

export function assetDetailLocation(code: string) {
  return requiresCodeQuery(code)
    ? { name: 'asset-detail', params: { code: '' }, query: { code } }
    : { name: 'asset-detail', params: { code } }
}
