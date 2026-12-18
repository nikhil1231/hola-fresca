import assert from 'node:assert/strict'
import test from 'node:test'
import { dealSummary, parseDeal } from './offerDeal.js'

const group = (quantity, prices) => ({ quantity, products: prices.map((price, index) => ({ sku: `p${index}`, price })) })

test('reads common multibuy labels', () => {
  assert.deepEqual(parseDeal('Buy any 4 for £8'), { kind: 'price', size: 4, price: 8 })
  assert.deepEqual(parseDeal('Any 2 for £3.50'), { kind: 'price', size: 2, price: 3.5 })
  assert.deepEqual(parseDeal('3 for 99p'), { kind: 'price', size: 3, price: 0.99 })
  assert.deepEqual(parseDeal('3 for 2'), { kind: 'free', size: 3, pay: 2 })
  assert.equal(parseDeal('Save 1/3'), null)
})

test('several whole deals with a running saving', () => {
  const groups = [group(4, [3, 2.5])]
  const result = dealSummary(groups, { p0: 6, p1: 2 }, 'Any 4 for £8')
  assert.equal(result.sets, 2)
  assert.equal(result.whole, true)
  assert.equal(result.subtotal, 23)
  assert.equal(result.total, 16)
  assert.equal(result.saving, 7)
})

test('extras pay full price and say how many more make a deal', () => {
  const result = dealSummary([group(4, [3, 2])], { p0: 4, p1: 2 }, 'Any 4 for £8')
  assert.equal(result.sets, 1)
  assert.equal(result.extra, 2)
  assert.equal(result.toNext, 2)
  assert.equal(result.whole, false)
  // The four £3 packs make the deal (£8); the two £2 packs are extra.
  assert.equal(result.total, 12)
  assert.equal(result.saving, 4)
})

test('3 for 2 makes the cheapest of each set free', () => {
  const result = dealSummary([group(3, [5, 4, 1])], { p0: 1, p1: 1, p2: 1 }, '3 for 2')
  assert.equal(result.saving, 1)
  assert.equal(result.total, 9)
})

test('unknown deal shows the full-price total only', () => {
  const result = dealSummary([group(2, [1.5])], { p0: 2 }, 'Half price')
  assert.equal(result.saving, null)
  assert.equal(result.total, 3)
  assert.equal(result.whole, true)
})

test('several groups need a set from each', () => {
  const groups = [group(1, [4]), { quantity: 1, products: [{ sku: 'side', price: 2 }] }]
  const result = dealSummary(groups, { p0: 2, side: 1 }, 'Meal deal £5')
  assert.equal(result.sets, 1)
  assert.equal(result.extra, 1)
  assert.equal(result.toNext, 1)
})
