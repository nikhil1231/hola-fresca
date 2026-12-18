import { useEffect, useRef, useState } from 'react'
import { IconArrowLeft, IconCircleCheck, IconSearch, IconX, IconZoomIn } from '@tabler/icons-react'
import { request } from './api.js'
import ProductImage from './ProductImage.jsx'
import Rating from './Rating.jsx'
import Quantity from './Quantity.jsx'
import { ToastMessage } from './Toasts.jsx'
import { dealSummary } from './offerDeal.js'

const money = (amount) => amount == null || amount === '' || !Number.isFinite(Number(amount)) ? 'Price unavailable' : new Intl.NumberFormat('en-GB', { style: 'currency', currency: 'GBP' }).format(Number(amount))
const MAX_PACKS = 50
const SORT_KEY = 'ocado-offer-sort'
const sorts = [
  { id: 'price-desc', label: 'Price: high to low' },
  { id: 'price-asc', label: 'Price: low to high' },
  { id: 'unit-asc', label: 'Unit price: low to high' },
  { id: 'name', label: 'Name: A to Z' },
  { id: 'ocado', label: 'Ocado’s order' },
]
const priced = (value) => value == null || !Number.isFinite(Number(value)) ? null : Number(value)
// Missing prices sort last whichever way round; out-of-stock packs always do.
const byNumber = (key, direction) => (a, b) => {
  const left = priced(a[key]); const right = priced(b[key])
  if (left == null || right == null) return (left == null) - (right == null)
  return (left - right) * direction
}
const comparators = {
  'price-desc': byNumber('price', -1),
  'price-asc': byNumber('price', 1),
  'unit-asc': byNumber('unit_price', 1),
  name: (a, b) => a.name.localeCompare(b.name),
  ocado: () => 0,
}
function sortProducts(products, sort) {
  const compare = comparators[sort] || comparators.ocado
  return products.map((product, index) => ({ product, index })).sort((a, b) =>
    (a.product.in_stock === false) - (b.product.in_stock === false) || compare(a.product, b.product) || a.index - b.index,
  ).map(({ product }) => product)
}
const largerImage = (src) => src?.replace(/\/\d+x\d+(\.\w+)$/, '/640x640$1')

function ImageZoom({ product, onClose }) {
  const ref = useRef(null)
  const [src, setSrc] = useState(largerImage(product.image_url))
  useEffect(() => { if (!ref.current.open) ref.current.showModal() }, [])
  return <dialog ref={ref} className="image-zoom" aria-label={product.name}
    onCancel={(event) => { event.preventDefault(); onClose() }}
    onClick={(event) => { if (event.target === ref.current || event.target.classList.contains('image-zoom-frame')) onClose() }}>
    <div className="image-zoom-frame">
      <button type="button" className="image-zoom-close" aria-label="Close image" onClick={onClose}><IconX size={22} /></button>
      <img src={src} alt={product.name} referrerPolicy="no-referrer" onError={() => { if (src !== product.image_url) setSrc(product.image_url) }} />
      <p>{product.name}{product.pack && <span> · {product.pack}</span>}</p>
    </div>
  </dialog>
}

function DealBar({ summary, totalRequired, groupCount, disabled, sent, onAdd, onClear }) {
  const { count, sets, extra, toNext, whole, subtotal, total, saving, partial, known } = summary
  const status = !count ? `Choose ${totalRequired} for the deal${groupCount > 1 ? ', one set from each group' : ''}. Keep adding for more deals.`
    : whole ? `${sets} complete ${sets === 1 ? 'deal' : 'deals'}`
      : sets ? `${sets} ${sets === 1 ? 'deal' : 'deals'} + ${extra} extra · add ${toNext} more for another`
        : `Add ${toNext} more to complete the deal`
  return <div className={`deal-bar ${whole ? 'is-whole' : ''}`} aria-live="polite">
    <div className="deal-bar-status">
      {whole && <IconCircleCheck size={20} aria-hidden="true" />}
      <div>
        <strong>{status}</strong>
        {count > 0 && <p>{count} {count === 1 ? 'pack' : 'packs'} · {known && saving != null ? <>est. <strong>{money(total)}</strong>{saving > 0 && <> · <span className="deal-saving">save {money(saving)}</span></>}{saving > 0 && <s>{money(subtotal)}</s>}</> : <>{money(subtotal)} before savings</>}{partial ? ' · some prices missing' : ''}</p>}
      </div>
    </div>
    {count > 0 && <div className="deal-bar-actions">
      <button type="button" className="button button-outline" disabled={sent} onClick={onClear}>Clear</button>
      <button type="button" className="button button-primary" disabled={disabled} onClick={onAdd}>{sent ? 'Adding…' : `Add ${count} to basket`}</button>
    </div>}
    {count > 0 && !whole && groupCount === 1 && sets > 0 && <p className="deal-bar-note">The {extra} extra {extra === 1 ? 'pack pays' : 'packs pay'} full price unless you add {toNext} more.</p>}
  </div>
}

export function OfferPage({ offer, lines, locked, canEdit, selection, targetId, addOffer, addSingle, reportError, onBack }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [chosen, setChosen] = useState({})
  const [filter, setFilter] = useState('')
  const [sort, setSort] = useState(() => { try { return localStorage.getItem(SORT_KEY) || 'price-desc' } catch { return 'price-desc' } })
  const [zoom, setZoom] = useState(null)
  const [originalTarget] = useState(targetId)
  const [sent, setSent] = useState(false)
  const heading = useRef(null)
  useEffect(() => { heading.current?.focus({ preventScroll: true }) }, [])
  useEffect(() => {
    const controller = new AbortController()
    request(`/offers/${encodeURIComponent(offer.id)}`, { signal: controller.signal }).then((next) => {
      if (controller.signal.aborted) return
      if (next.account_id !== selection.account_id || next.account_version !== selection.account_version) throw new Error('The shared account changed. Reopen this offer.')
      setData(next)
    }).catch((failure) => {
      if (!controller.signal.aborted) { setError(failure.message); if ([401, 403].includes(failure.status)) reportError(failure) }
    })
    return () => controller.abort()
  }, [offer.id, selection.account_id, selection.account_version, reportError])
  const chooseSort = (next) => { setSort(next); try { localStorage.setItem(SORT_KEY, next) } catch { /* private mode */ } }
  const groups = data?.groups || []
  const skus = groups.flatMap((group) => group.products.map((product) => product.sku))
  const canChooseSet = canEdit && groups.length > 0 && groups.every((group) => Number.isInteger(group.quantity) && group.quantity > 0 && group.quantity <= MAX_PACKS) && new Set(skus).size === skus.length
  const quantities = new Map(lines.map((line) => [String(line.sku), line.quantity]))
  const totalRequired = groups.reduce((sum, group) => sum + (group.quantity || 0), 0)
  const summary = dealSummary(groups, chosen, data?.label || offer.label)
  // Several groups (main + side) must be added as matching sets; one group takes any number.
  const addable = summary.count > 0 && (groups.length === 1 || summary.whole)
  const targetChanged = originalTarget !== targetId
  const add = async () => {
    setSent(true)
    const items = Object.entries(chosen).filter(([, quantity]) => quantity > 0).map(([sku, quantity]) => ({ sku, quantity, existing_quantity: quantities.get(sku) || 0 }))
    const accepted = await addOffer({ ...selection, target_id: originalTarget, offer_id: offer.id, items })
    setSent(false)
    if (accepted) setChosen({})
  }
  const showSorts = sorts.filter(({ id }) => id !== 'unit-asc' || groups.some((group) => group.products.some((product) => priced(product.unit_price) != null)))
  return <div className="offer-page">
    <div className="offer-page-heading">
      <button type="button" className="icon-button" aria-label="Back" onClick={onBack}><IconArrowLeft size={22} /></button>
      <div><p className="offer-page-kicker">Offer</p><h2 ref={heading} tabIndex={-1}>{data?.label || offer.label}</h2></div>
    </div>
    {error && <ToastMessage message={error} type="error" />}
    {!data && !error && <ToastMessage message="Loading the products in this offer…" toastKey="offer-loading" duration={0} />}
    {data && <>
      {data.description && <details className="offer-terms"><summary>Offer details</summary><p>{data.description}</p></details>}
      {canChooseSet && <DealBar summary={summary} totalRequired={totalRequired} groupCount={groups.length} sent={sent} disabled={locked || !addable || targetChanged || sent} onAdd={add} onClear={() => setChosen({})} />}
      {targetChanged && <ToastMessage message="Your delivery changed. Reopen this offer before adding items." type="error" />}
      <div className="offer-tools">
        <label className="search-field"><IconSearch size={20} /><input type="search" aria-label="Find within this offer" placeholder="Find within this offer…" value={filter} onChange={(event) => setFilter(event.target.value)} /></label>
        <label className="offer-sort"><span>Sort</span><select value={sort} onChange={(event) => chooseSort(event.target.value)}>{showSorts.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}</select></label>
      </div>
      {groups.map((group, index) => {
        const selected = group.products.reduce((sum, product) => sum + (chosen[product.sku] || 0), 0)
        const visible = sortProducts(group.products.filter((product) => product.name.toLowerCase().includes(filter.toLowerCase())), sort)
        return <section className="offer-group" key={index}>
          {groups.length > 1 && <h3>Group {index + 1}: choose {group.quantity} per deal <span className="muted">· {selected} chosen</span></h3>}
          {!visible.length && <p>No matching products{groups.length > 1 ? ' in this group' : ''}.</p>}
          <div className="offer-products">{visible.map((product) => {
            const inBasket = quantities.get(product.sku) || 0
            const picked = chosen[product.sku] || 0
            return <article className={`basket-line ${picked ? 'is-chosen' : ''}`} key={product.sku}>
              <button type="button" className="offer-image-button" aria-label={`Enlarge photo of ${product.name}`} disabled={!product.image_url} onClick={() => setZoom(product)}><ProductImage src={product.image_url} />{product.image_url && <span className="offer-image-zoom" aria-hidden="true"><IconZoomIn size={14} /></span>}</button>
              <div className="product-information">
                <h3>{product.name}{product.pack && <> <span className="basket-pack">{product.pack}</span></>}<Rating value={product.rating} count={product.ratings_count} /></h3>
                {product.in_stock === false && <p className="offer-stock">Out of stock</p>}
                <div className="line-bottom">
                  <p className="line-price"><strong>{money(product.price)}</strong>{priced(product.unit_price) != null && <small>{money(product.unit_price)}{product.unit_basis ? ` / ${product.unit_basis}` : ''}</small>}{inBasket > 0 && <small>{inBasket} in basket</small>}</p>
                  <Quantity name={product.name} readOnly={!canEdit} quantity={canChooseSet ? picked : inBasket} disabled={locked || sent || targetChanged} unavailable={product.in_stock === false || (canChooseSet && picked + inBasket >= MAX_PACKS)} onChange={(quantity) => canChooseSet ? setChosen((previous) => ({ ...previous, [product.sku]: quantity })) : addSingle({ kind: 'quantity', sku: product.sku, name: product.name, quantity }, product)} />
                </div>
              </div>
            </article>
          })}</div>
        </section>
      })}
      <p className="muted">{canChooseSet ? 'Chosen packs are added on top of what’s already in the basket. ' : ''}Totals are estimates. Ocado confirms availability, offer eligibility and the final price when your changes are sent.</p>
    </>}
    {zoom && <ImageZoom key={zoom.sku} product={zoom} onClose={() => setZoom(null)} />}
  </div>
}
