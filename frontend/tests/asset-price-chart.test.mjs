import assert from 'node:assert/strict'
import test from 'node:test'
import { chartGeometry, formatAxisPrice, priceDateRange } from '../src/components/asset-detail/priceChart.ts'

const now = new Date('2026-12-14T04:00:00.000Z')

test('图表范围按上海当天计算，并传递完整历史的起点', () => {
  assert.deepEqual(priceDateRange('1m', now), { from: '2026-11-15', to: '2026-12-14' })
  assert.deepEqual(priceDateRange('3m', now), { from: '2026-09-16', to: '2026-12-14' })
  assert.deepEqual(priceDateRange('1y', now), { from: '2025-12-15', to: '2026-12-14' })
  assert.deepEqual(priceDateRange('all', now), { from: '0001-01-01', to: '2026-12-14' })
})

test('价格图按升序映射并自适应坐标，恒定价格也可绘制', () => {
  const chart = chartGeometry([
    { date: '2026-12-12', price: '2.0000', source: 'auto' },
    { date: '2026-12-13', price: '3.0000', source: 'manual' },
    { date: '2026-12-14', price: '4.0000', source: 'auto' },
  ])
  assert.ok(chart)
  assert.match(chart.path, /^M56\.00,\d+\.\d{2} L380\.00,\d+\.\d{2} L704\.00,\d+\.\d{2}$/)
  assert.deepEqual(chart.dates, ['2026-12-12', '2026-12-13', '2026-12-14'])
  assert.ok(chart.max > 4 && chart.min < 2)

  const constant = chartGeometry([{ date: '2026-12-14', price: '0.0000', source: 'auto' }])
  assert.ok(constant)
  assert.match(constant.path, /^M56\.00,\d+\.\d{2}$/)
  assert.equal(formatAxisPrice(1.23456), '1.2346')
  assert.equal(chartGeometry([]), null)
})
