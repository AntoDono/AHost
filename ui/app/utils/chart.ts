const LONGEST_GAP_S = 75

export function bucketMeans(at: number[], values: (number | null)[], step: number): Map<number, number> {
  const sums = new Map<number, [number, number]>()
  const add = (bucket: number, value: number) => {
    const s = sums.get(bucket) ?? [0, 0]
    sums.set(bucket, [s[0] + value, s[1] + 1])
  }
  let before: [number, number] | null = null
  at.forEach((t, i) => {
    const v = values[i] ?? null
    if (v === null) {
      before = null
      return
    }
    const bucket = Math.floor(t / step)
    if (before && t - before[0] <= LONGEST_GAP_S) {
      const [t0, v0] = before
      for (let b = Math.floor(t0 / step) + 1; b < bucket; b++) add(b, v0 + (v - v0) * ((b + 0.5) * step - t0) / (t - t0))
    }
    add(bucket, v)
    before = [t, v]
  })
  return new Map([...sums].map(([b, [sum, n]]) => [b, sum / n]))
}
