export function shanghaiDate(): string {
  return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date())
}

/** ISO calendar dates are parsed at UTC midnight, independent of local daylight saving. */
export function inclusiveDays(from: string, to: string): number {
  return (Date.parse(to) - Date.parse(from)) / 86_400_000 + 1
}

export function dateSpan(from: string, to: string): string {
  return from === to ? from : `${from} 至 ${to}`
}
