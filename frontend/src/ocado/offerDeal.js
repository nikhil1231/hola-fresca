// Multibuy maths for the offer page: how many whole deals a selection makes, what
// is left over, and an estimate of the price and saving. Ocado prices the basket;
// this is only a guide while choosing.

const round = (amount) => Math.round(amount * 100) / 100

// "Any 4 for £8", "2 for £3.50", "3 for 99p" -> a fixed price per set.
// "3 for 2" -> pay for the dearest 2 of every 3. Anything else is unknown.
export function parseDeal(label) {
  const text = String(label || '').replace(/,/g, '')
  let match = text.match(/(\d+)\s*for\s*£\s*(\d+(?:\.\d{1,2})?)/i)
  if (match) return { kind: 'price', size: Number(match[1]), price: Number(match[2]) }
  match = text.match(/(\d+)\s*for\s*(\d+)\s*p\b/i)
  if (match) return { kind: 'price', size: Number(match[1]), price: Number(match[2]) / 100 }
  match = text.match(/(\d+)\s*for\s*(\d+)(?![\d.£p])/i)
  if (match && Number(match[2]) < Number(match[1])) return { kind: 'free', size: Number(match[1]), pay: Number(match[2]) }
  return null
}

// groups: [{ quantity, products: [{ sku, price }] }]; chosen: { sku: packs }.
export function dealSummary(groups, chosen, label) {
  const perGroup = groups.map((group) => {
    const units = []
    for (const product of group.products) {
      const packs = chosen[product.sku] || 0
      for (let i = 0; i < packs; i += 1) units.push(product.price == null || !Number.isFinite(Number(product.price)) ? null : Number(product.price))
    }
    return { quantity: group.quantity, units }
  })
  const count = perGroup.reduce((sum, group) => sum + group.units.length, 0)
  const setSize = perGroup.reduce((sum, group) => sum + group.quantity, 0)
  const sets = perGroup.length ? Math.min(...perGroup.map((group) => Math.floor(group.units.length / group.quantity))) : 0
  const extra = count - sets * setSize
  // Packs still needed to make one more whole deal, counted across every group.
  const toNext = perGroup.reduce((sum, group) => sum + Math.max(0, (sets + 1) * group.quantity - group.units.length), 0)
  const partial = perGroup.some((group) => group.units.includes(null))
  const subtotal = round(perGroup.reduce((sum, group) => sum + group.units.reduce((total, unit) => total + (unit ?? 0), 0), 0))

  let deal = parseDeal(label)
  if (deal && deal.size !== setSize) deal = null
  let saving = null
  if (deal && !partial) {
    if (deal.kind === 'price') {
      // The dearest packs make up the deals; whatever is left pays full price.
      const inDeals = perGroup.reduce((sum, group) => sum + [...group.units].sort((a, b) => b - a).slice(0, sets * group.quantity).reduce((total, unit) => total + unit, 0), 0)
      saving = round(Math.max(0, inDeals - sets * deal.price))
    } else {
      const units = perGroup.flatMap((group) => group.units).sort((a, b) => b - a).slice(0, sets * deal.size)
      saving = 0
      for (let start = 0; start < units.length; start += deal.size) {
        for (const unit of units.slice(start + deal.pay, start + deal.size)) saving += unit
      }
      saving = round(saving)
    }
  }
  return {
    count, setSize, sets, extra, toNext, partial, subtotal, saving,
    total: saving == null ? subtotal : round(subtotal - saving),
    whole: sets > 0 && extra === 0,
    known: Boolean(deal),
  }
}
