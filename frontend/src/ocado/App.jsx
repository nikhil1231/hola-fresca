import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { IconAlertTriangle, IconArrowBackUp, IconArrowRight, IconBasket, IconCalendarWeek, IconCheck, IconClock, IconLeaf, IconLock, IconPlus, IconSearch, IconShoppingBag, IconTruckDelivery, IconUserCircle, IconX } from '@tabler/icons-react'
import { request } from './api.js'
import { ReservedRules } from './ReservedRules.jsx'
import ProductImage from './ProductImage.jsx'
import Quantity from './Quantity.jsx'
import { isReady, useSharedShop } from './useSharedShop.js'
import { canEditOrder, queuedEditingClosed } from './orderEditing.js'
import { basketCategories } from './basketCategories.js'
import { basketEditing } from './basketEditing.js'
import { ToastMessage } from './Toasts.jsx'
import { useToasts } from './toastContext.js'
import { ErrorBoundary } from './ErrorBoundary.jsx'

const money = (amount) => amount == null || amount === '' || !Number.isFinite(Number(amount)) ? 'Price unavailable' : new Intl.NumberFormat('en-GB', { style: 'currency', currency: 'GBP' }).format(Number(amount))
const formatDate = (value, options) => {
  if (!value || Number.isNaN(Date.parse(value))) return 'Not available'
  return new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/London', ...options }).format(new Date(value))
}
const day = (value) => formatDate(value, { weekday: 'long', day: 'numeric', month: 'long' })
const time = (value) => formatDate(value, { hour: '2-digit', minute: '2-digit' })
const slotTime = (start, end) => `${time(start)}${end ? ` – ${time(end)}` : ''}`
const tabs = [
  { id: 'basket', label: 'Basket', icon: IconBasket },
  { id: 'search', label: 'Search', icon: IconSearch },
  { id: 'reserved', label: 'Reserved', icon: IconShoppingBag },
  { id: 'slots', label: 'Delivery', icon: IconCalendarWeek },
  { id: 'account', label: 'Settings', icon: IconUserCircle },
]

// The confirmed total plus unsaved quantity changes, priced from the line or a search result.
function estimatedTotal(confirmed, lines) {
  if (confirmed == null || !Number.isFinite(Number(confirmed))) return { amount: null }
  let amount = Number(confirmed)
  let estimated = false
  let partial = false
  for (const line of lines) {
    if (line.pending_quantity == null) continue
    estimated = true
    const unit = line.quantity > 0 && line.cost != null ? line.cost / line.quantity : line.price
    if (unit == null || !Number.isFinite(unit)) partial = true
    else amount += (line.pending_quantity - line.quantity) * unit
  }
  return { amount: Math.max(0, amount), estimated, partial }
}

function Empty({ icon: Icon = IconShoppingBag, title, children }) {
  return <div className="empty-state"><span className="empty-icon"><Icon size={30} stroke={1.5} /></span><h3>{title}</h3><p>{children}</p></div>
}

// The booked delivery as a small date pill in the header. It opens the picker.
function DeliveryPill({ order, ready, loading, canEdit, earlier, picked, onPick }) {
  const shown = order || picked
  const date = shown ? formatDate(shown.delivery_start, { weekday: 'short', day: 'numeric', month: 'short' }) : null
  const label = shown ? `Delivery ${day(shown.delivery_start)}, ${slotTime(shown.delivery_start, shown.delivery_end)}${order && !canEdit ? ', editing closed' : ''}${earlier ? `. Another delivery arrives earlier, on ${day(earlier.delivery_start)}` : ''}. Choose delivery` : 'Choose delivery'
  return <button type="button" className={`delivery-pill ${order && !canEdit ? 'is-closed' : ''}`} aria-label={label} aria-haspopup="dialog" disabled={!ready} onClick={onPick}>
    <IconCalendarWeek size={18} stroke={1.8} aria-hidden="true" />
    {date ? <span className="delivery-pill-date">{date}</span> : loading || !ready ? <span className="delivery-pill-skeleton" aria-hidden="true" /> : <span className="delivery-pill-date">No slot</span>}
    {order && !canEdit && <IconLock size={13} aria-hidden="true" />}
    {earlier && <span className="delivery-pill-alert" title={`Another delivery arrives on ${day(earlier.delivery_start)}.`} aria-hidden="true" />}
  </button>
}

function DeliveryPicker({ selection, targetId, queue, busy, initial, onSelect, onClose }) {
  // The basket already carries the upcoming deliveries, so the list is there the
  // moment the picker opens. Only an older response without them is fetched.
  const [fetched, setFetched] = useState(null)
  const [error, setError] = useState(null)
  const items = initial ?? fetched
  useEffect(() => {
    if (initial) return undefined
    const controller = new AbortController()
    request('/deliveries', { signal: controller.signal }).then((data) => {
      if (data.account_id !== selection.account_id || data.account_version !== selection.account_version) throw new Error('The Ocado account changed. Reopen the delivery picker.')
      if (!controller.signal.aborted) setFetched(data.items)
    }).catch((failure) => { if (!controller.signal.aborted && failure.name !== 'AbortError') setError(failure.message) })
    return () => controller.abort()
  }, [initial, selection.account_id, selection.account_version])
  const pending = ['pending', 'running', 'failed'].includes(queue?.status)
  return <Confirm title="Choose delivery" closeLabel="Done" onClose={onClose}>
    {error && <ToastMessage message={error} type="error" />}
    <div className="delivery-options" aria-busy={!items && !error}>
      {!items && !error && [0, 1].map((index) => <div className="delivery-option delivery-option-skeleton" key={index} aria-hidden="true"><span><span className="skeleton-line short" /><span className="skeleton-line" /><span className="skeleton-line medium" /></span></div>)}
      {items?.map((order, index) => <button type="button" className={`delivery-option ${targetId === order.order_id ? 'selected' : ''}`} key={order.order_id} aria-pressed={targetId === order.order_id} disabled={busy || (pending && queue.target_id !== order.order_id)} onClick={() => {
        // Close at once; the basket shows its own loading state while it switches.
        onClose()
        if (targetId !== order.order_id) void onSelect(order)
      }}>
        <span><span className="delivery-option-label">{index === 0 ? 'Next delivery' : 'Later delivery'}</span><strong>{day(order.delivery_start)}</strong><span className="delivery-option-time">{slotTime(order.delivery_start, order.delivery_end)}</span><span className="edit-state">{canEditOrder(order) ? <IconCheck size={14} /> : <IconLock size={14} />}{canEditOrder(order) ? 'Editable' : 'Editing closed'}</span></span>
        <span className="delivery-option-end"><span>{money(order.total)}</span>{targetId === order.order_id ? <IconCheck size={22} aria-label="Selected" /> : <IconArrowRight size={20} aria-hidden="true" />}</span>
      </button>)}
    </div>
    {items?.length === 0 && <p>No upcoming deliveries.</p>}
    <p className="delivery-picker-note">Your choice is remembered for this browser session only.</p>
    {pending && <p className="delivery-picker-note">Save or cancel your changes before switching deliveries.</p>}
  </Confirm>
}

function EditingStatus({ queue, busy, cancel, undo, retry, check, products, now, editingClosed }) {
  const held = queue?.status === 'pending' && !queue?.due_at && Boolean(queue?.error)
  // The server keeps only the changes that didn't land when Ocado saved the rest.
  const partlySaved = held && queue.error.startsWith('Ocado saved some')
  const [open, setOpen] = useState(false)
  const { notify, dismiss } = useToasts()
  const previous = useRef(null)
  const active = ['pending', 'running', 'failed'].includes(queue?.status) && queue?.actions?.length > 0
  useEffect(() => { if (!active) setOpen(false) }, [active])
  useEffect(() => {
    const before = previous.current
    previous.current = queue?.status
    let message = null
    if (queue?.status === 'pending' && queue.actions?.length) message = partlySaved ? 'Some changes didn’t save. Please review them.' : held ? 'Ocado didn’t take your changes. You can try again.' : editingClosed ? 'Editing has closed. Please review your unsaved changes.' : 'Changes noted. You can keep shopping.'
    if (queue?.status === 'succeeded' && before && before !== 'succeeded') message = 'Your changes have been saved.'
    if (queue?.status === 'failed' && before !== 'failed') message = 'Please review your changes.'
    if (message) notify(message, { key: 'editing', type: queue.status === 'failed' || (queue.status === 'pending' && editingClosed) ? 'error' : 'success' })
    else dismiss('editing')
  }, [queue?.status, queue?.updated_at, queue?.actions?.length, editingClosed, held, notify, dismiss])
  const countingDown = queue?.status === 'pending' && !editingClosed && !held
  const remaining = countingDown && queue?.due_at ? Math.max(0, Math.min(1, (Date.parse(queue.due_at) - now) / 180000)) : 0
  const title = queue?.status === 'running' ? 'Saving your changes' : queue?.status === 'failed' ? 'Review your changes' : held ? 'Changes not sent yet' : editingClosed ? 'Review unsaved changes' : 'Editing your shop'
  const progress = <span className="save-progress" role={countingDown ? 'progressbar' : undefined} aria-label="Time remaining before automatic saving" aria-valuemin={countingDown ? 0 : undefined} aria-valuemax={countingDown ? 100 : undefined} aria-valuenow={countingDown ? Math.round(remaining * 100) : undefined}>
    <svg viewBox="0 0 28 28" aria-hidden="true"><circle className="progress-track" cx="14" cy="14" r="11" /><circle className="progress-value" cx="14" cy="14" r="11" pathLength="100" strokeDasharray={`${remaining * 100} 100`} /></svg>
    {queue?.status === 'failed' ? <span aria-hidden="true">!</span> : editingClosed && queue?.status === 'pending' ? <IconLock size={12} aria-hidden="true" /> : <IconClock size={14} aria-hidden="true" />}
  </span>
  return <>
    {active && <div className="editing-bar"><button type="button" className={`editing-pill editing-${queue.status}`} onClick={() => setOpen(true)} aria-haspopup="dialog">{progress}<span>{title}</span><span className="pill-details">View changes<IconArrowRight size={14} /></span></button></div>}

    {open && active && <Confirm title="Your changes" closeLabel="Keep shopping" onClose={() => setOpen(false)}>
      <div className={`save-summary editing-${queue.status}`}>{progress}<strong>{title}</strong></div>
      <p className="muted">{partlySaved ? 'Ocado saved your other changes but not these, often because an item isn’t available for this delivery. You can send them again or cancel them.' : held ? 'Ocado did not accept these changes. We checked that the order was unchanged. You can send them again.' : queue.status === 'pending' ? editingClosed ? 'Editing has closed for this delivery. These changes haven’t been saved. You can cancel them below.' : 'Take your time. We’ll save these automatically when you’ve finished making changes. The little circle shows the time left.' : queue.status === 'running' ? 'We’re saving these with Ocado. Please wait a moment.' : 'We couldn’t confirm that everything saved. Check your order on Ocado before trying again.'}</p>
      <ul className="change-list">{queue.actions.map((action) => <li key={action.id}>
        <span className="change-symbol" aria-hidden="true">{action.kind === 'quantity' ? <ProductImage src={products?.[action.sku]?.image_url} /> : action.kind === 'slot' ? <IconTruckDelivery size={22} /> : <IconCheck size={22} />}</span>
        <div><strong>{action.kind === 'quantity' ? action.name || action.sku : action.kind === 'slot' ? 'Delivery time' : 'Place your order'}</strong><p>{action.kind === 'quantity' ? action.quantity === 0 ? 'Remove from basket' : `${action.quantity} ${action.quantity === 1 ? 'pack' : 'packs'}${action.original_quantity != null ? ` · previously ${action.original_quantity}` : ''}` : action.kind === 'slot' ? `${day(action.start)}, ${slotTime(action.start, action.end)}` : 'Using your saved payment method'}</p></div>
        {queue.status === 'pending' && <button type="button" className="change-undo" disabled={busy} aria-label={`Undo ${action.kind === 'quantity' ? action.name || action.sku : action.kind === 'slot' ? 'delivery time change' : 'place order'}`} onClick={() => undo(action.id)}><IconArrowBackUp size={18} aria-hidden="true" /><span>Undo</span></button>}
      </li>)}</ul>
      {held && <button type="button" className="button button-primary" disabled={busy} onClick={retry}>{busy ? 'Please wait…' : 'Send changes now'}</button>}
      {queue.status === 'failed' && <button type="button" className="button button-primary" disabled={busy} onClick={check}>{busy ? 'Please wait…' : 'Check with Ocado'}</button>}
      {queue.error && <details className="save-error"><summary>More information</summary><p>{queue.error}</p></details>}
      {queue.status !== 'running' && <><p className="cancel-explanation">{queue.status === 'failed' ? 'Clearing this list won’t undo any changes Ocado has already saved.' : 'Cancel changes removes everyone’s unsaved edits. Your booked delivery stays in place.'}</p><button type="button" className="button button-outline cancel-changes" disabled={busy} onClick={async () => { if (await cancel()) setOpen(false) }}>{busy ? 'Please wait…' : queue.status === 'failed' ? 'Clear reviewed changes' : 'Cancel changes'}</button></>}
    </Confirm>}
  </>
}

function Basket({ lines, basket, order, queue, locked, quantityLocked, changeQuantity, onSearch, onCheckout, onProduct, onOffer, offerCounts: counts, canEdit, reserved, reservedLocked, onReservedRule }) {
  const pending = queue?.status === 'pending' || queue?.status === 'running' || queue?.status === 'failed'
  const quantity = lines.reduce((sum, line) => sum + line.quantity, 0)
  return <>
    <div className="section-heading"><h2>Your basket <span className="count">{quantity}</span></h2>{canEdit && <div className="basket-tools"><button type="button" className="button button-outline button-small" onClick={onSearch}>Add items<IconPlus size={18} /></button></div>}</div>
    {!lines.length ? <Empty title="Room for something delicious">Search for your favourites and add them to your basket.</Empty> : <div className="basket-categories">{basketCategories(lines).map(({ label, items }) => <section className="basket-category" key={label} aria-label={label}><h3 className="basket-category-heading">{label}</h3><div className="product-list">{items.map((line) => <article className={`basket-line ${line.pending_kind ? `basket-editing basket-editing-${line.pending_kind}` : ''}`} key={line.sku}>
      <button type="button" className="product-image-button" aria-label={`View ${line.name || line.sku}`} onClick={() => onProduct(line)}><ProductImage src={line.image_url} /></button>
      <div className="product-information"><h3><button type="button" className="product-title-button" onClick={() => onProduct(line)}>{line.name || line.sku}{line.pack && <> <span className="basket-pack">{line.pack.replace(/(\d+)\s+per\s+pack\b/gi, '$1 pack')}</span></>}</button></h3>
        <Offers offers={line.offers} onOffer={onOffer} counts={counts} />
        {line.pending_kind && <p className="pending-item-label">{line.pending_kind === 'remove' ? 'Removing' : line.pending_kind === 'add' ? 'Adding' : `Quantity ${line.quantity} → ${line.pending_quantity}`}<span>Not saved yet</span></p>}
        <div className="line-bottom"><div className="basket-price"><p className={`line-price ${line.cost == null && line.price == null ? 'price-pending' : line.original_cost > line.cost ? 'discounted-price' : ''}`}>{line.cost != null && line.original_cost > line.cost && <del className="original-price" aria-label={`Original price ${money(line.original_cost)}`}>{money(line.original_cost)}</del>}<strong>{line.cost != null ? money(line.cost) : line.price != null ? `Est. ${money(line.price * (line.pending_quantity ?? line.quantity))}` : 'Price unavailable'}</strong></p></div>
          <Quantity name={line.name || line.sku} quantity={line.pending_quantity ?? line.quantity} readOnly={!canEdit} disabled={quantityLocked} onChange={(next) => changeQuantity({ kind: 'quantity', sku: line.sku, name: line.name || line.sku, quantity: next }, line)} />
        </div>
        <details className="basket-reserved"><summary>{reserved?.rules?.some((rule) => rule.sku === line.sku && rule.quantity === 0) ? 'Excluded from Reserved' : 'Reserved options'}</summary><p>Removes it from upcoming Reserved deliveries, including ones already adjusted. Add it back to a delivery here to keep it in that one.</p><button type="button" className="text-button" disabled={reservedLocked} onClick={() => onReservedRule(line, reserved?.rules?.some((rule) => rule.sku === line.sku && rule.quantity === 0) ? null : 0)}>{reserved?.rules?.some((rule) => rule.sku === line.sku && rule.quantity === 0) ? 'Let Ocado choose again' : 'Don’t add in Reserved deliveries'}</button>{!reserved?.enabled && <p>Automatic rules are off. Enable them in Reserved to apply exclusions.</p>}</details>
      </div>
    </article>)}</div></section>)}</div>}

    <section className="basket-summary">
      <div><span>{pending ? 'Last confirmed total' : order ? 'Booked total' : 'Basket total'}</span><strong>{money(basket?.total)}</strong></div>
      {basket?.minimum != null && <p>Minimum order {money(basket.minimum)}. Delivery and final prices are confirmed by Ocado.</p>}
      {canEdit && basket?.restrictions?.length > 0 && <ToastMessage message={basket.restrictions.join('. ')} toastKey="checkout-restrictions" type="error" />}
      {!order && basket?.can_checkout === false && <ToastMessage message="Add your items and choose a delivery time before placing your order." toastKey="checkout-ready" />}
      {!order && <button type="button" className="button button-primary" disabled={locked || !lines.length || queue?.actions?.some((item) => item.kind === 'checkout')} onClick={onCheckout}>{queue?.actions?.some((item) => item.kind === 'checkout') ? 'Order ready to place' : 'Review your order'}<IconArrowRight size={18} /></button>}
      <p className="checkout-note">{order ? canEdit ? 'Your delivery is booked. Changes save automatically.' : 'Your delivery is booked.' : 'Checkout uses your saved payment method. Review before confirming.'}</p>
    </section>
  </>
}

// Ocado states a guaranteed minimum life as e.g. "2 WEEK" or "1.5 MONTH".
const shelfLife = (raw) => {
  const [quantity, unit = ''] = String(raw).split(' ')
  return `${quantity} ${unit.toLowerCase()}${Number(quantity) === 1 ? '' : 's'}`
}

function ProductDetails({ initial, selection, onOffer, onClose }) {
  const [product, setProduct] = useState(initial)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  useEffect(() => {
    const controller = new AbortController()
    request(`/products/${encodeURIComponent(initial.sku)}`, { signal: controller.signal }).then((data) => {
      if (controller.signal.aborted) return
      if (data.account_id !== selection.account_id || data.account_version !== selection.account_version) return
      setProduct(data.product)
    }).catch((failure) => { if (failure.name !== 'AbortError') setError(failure.message) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [initial.sku, selection.account_id, selection.account_version])
  return <Confirm title={product.name || initial.sku} closeLabel="Keep shopping" onClose={onClose}>
    <div className="product-details" aria-busy={loading}>
      <ProductImage src={product.image_url} />
      <p className="product-details-pack">{product.pack}</p>
      {product.shelf_life && <p className="product-shelf-life"><IconClock size={17} aria-hidden="true" />Lasts at least {shelfLife(product.shelf_life)}</p>}
      {product.price != null && <p className={`line-price ${product.base_price > product.price ? 'discounted-price' : ''}`}>{product.base_price > product.price && <del className="original-price">{money(product.base_price)}</del>}<strong>{money(product.price)}</strong></p>}
      <Offers offers={product.offers} onOffer={onOffer} />
      {product.description && <div className="product-description"><h3>About this product</h3><p>{product.description}</p></div>}
      {!loading && !product.description && !error && <p className="muted">{product.description_unavailable ? 'The description is unavailable right now.' : 'Ocado hasn’t provided a description for this product.'}</p>}
    </div>
    {loading && <ToastMessage message="Loading product details…" toastKey="product-details-loading" duration={0} />}
    {error && <ToastMessage message={error} toastKey="product-details-error" type="error" />}
  </Confirm>
}

// Packs in the basket (including unsaved changes) that count towards each offer.
const offerCounts = (lines) => {
  const counts = new Map()
  for (const line of lines) for (const offer of line.offers || []) counts.set(offer.id, (counts.get(offer.id) || 0) + line.quantity)
  return counts
}

function offerProgress(offer, count) {
  const required = offer.required_quantity
  if (!required || !count) return null
  const missing = (required - (count % required)) % required
  return missing ? { text: `${count} in basket · add ${missing} more`, done: false } : { text: `${count} in basket · offer complete`, done: true }
}

function Offers({ offers, onOffer, counts }) {
  if (!offers?.length) return null
  return <div className="offers">{offers.map((offer) => {
    const progress = offerProgress(offer, counts?.get(offer.id))
    return <button type="button" className={`offer-link ${progress?.done ? 'offer-complete' : ''}`} key={offer.id} onClick={() => onOffer(offer)}><span>{offer.label}{progress && <small className="offer-progress">{progress.text}</small>}</span><IconArrowRight size={15} /></button>
  })}</div>
}

function OfferPicker({ offer, lines, locked, canEdit, selection, targetId, addOffer, addSingle, reportError, onClose }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [chosen, setChosen] = useState({})
  const [filter, setFilter] = useState('')
  const [originalTarget] = useState(targetId)
  const [sent, setSent] = useState(false)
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
  const groups = data?.groups || []
  const skus = groups.flatMap((group) => group.products.map((product) => product.sku))
  const canChooseSet = canEdit && groups.length > 0 && groups.every((group) => Number.isInteger(group.quantity) && group.quantity > 0 && group.quantity <= 50) && new Set(skus).size === skus.length
  const count = Object.values(chosen).reduce((sum, quantity) => sum + quantity, 0)
  const complete = canChooseSet && groups.every((group) => group.products.reduce((sum, product) => sum + (chosen[product.sku] || 0), 0) === group.quantity)
  const quantities = new Map(lines.map((line) => [String(line.sku), line.quantity]))
  const totalRequired = groups.reduce((sum, group) => sum + (group.quantity || 0), 0)
  return <Confirm title={data?.label || offer.label} onClose={onClose}>
    {error && <ToastMessage message={error} type="error" />}
    {!data && !error && <ToastMessage message="Loading the products in this offer…" toastKey="offer-loading" duration={0} />}
    {data && <>
      {data.description && <details className="offer-terms"><summary>Offer details</summary><p>{data.description}</p></details>}
      {canChooseSet && <div className="offer-selection"><p aria-live="polite"><strong>{count} of {totalRequired} chosen</strong> · These are extra packs to add.</p><button type="button" className="button button-primary" disabled={locked || !complete || originalTarget !== targetId || sent} onClick={async () => {
        setSent(true)
        const items = Object.entries(chosen).filter(([, quantity]) => quantity > 0).map(([sku, quantity]) => ({ sku, quantity, existing_quantity: quantities.get(sku) || 0 }))
        const accepted = await addOffer({ ...selection, target_id: originalTarget, offer_id: offer.id, items })
        if (accepted) onClose()
      }}>Add {totalRequired} {totalRequired === 1 ? 'item' : 'items'} to basket</button></div>}
      {originalTarget !== targetId && <ToastMessage message="Your delivery changed. Reopen this offer before adding items." type="error" />}
      <label className="search-field"><IconSearch size={20} /><input type="search" aria-label="Find within this offer" placeholder="Find within this offer…" value={filter} onChange={(event) => setFilter(event.target.value)} /></label>
      {groups.map((group, index) => {
        const selected = group.products.reduce((sum, product) => sum + (chosen[product.sku] || 0), 0)
        const visible = group.products.filter((product) => product.name.toLowerCase().includes(filter.toLowerCase()))
        return <section className="offer-group" key={index}>
          {canChooseSet && <h3>Choose {group.quantity}{groups.length > 1 ? ` from group ${index + 1}` : ''} <span className="muted">· {selected} chosen</span></h3>}
          {!visible.length && <p>No matching products in this group.</p>}
          <div className="offer-products">{visible.map((product) => <article className="basket-line" key={product.sku}><ProductImage src={product.image_url} /><div className="product-information"><h3>{product.name}{product.pack && <> <span className="basket-pack">{product.pack}</span></>}</h3>{product.in_stock === false && <p className="offer-stock">Out of stock</p>}<div className="line-bottom"><p className="line-price"><strong>{money(product.price)}</strong>{quantities.get(product.sku) > 0 && <small>{quantities.get(product.sku)} in basket</small>}</p><Quantity name={product.name} readOnly={!canEdit} quantity={canChooseSet ? chosen[product.sku] || 0 : quantities.get(product.sku) || 0} disabled={locked || sent || originalTarget !== targetId} unavailable={product.in_stock === false || (canChooseSet && selected >= group.quantity)} onChange={(quantity) => canChooseSet ? setChosen((previous) => ({ ...previous, [product.sku]: quantity })) : addSingle({ kind: 'quantity', sku: product.sku, name: product.name, quantity }, product)} /></div></div></article>)}</div>
        </section>
      })}
      <p className="muted">Prices are before multibuy savings. Ocado confirms availability, offer eligibility and the final price when your changes are sent.</p>
    </>}
  </Confirm>
}

const SEARCH_DEBOUNCE_MS = 700
const SEARCH_MIN_LENGTH = 2

// Phones: the keyboard covers most of the results. Dismiss it when the person
// presses Search or starts scrolling through what came back.
const dismissKeyboard = (input) => { if (input && document.activeElement === input) input.blur() }

function Search({ lines, locked, changeQuantity, reportError, onOffer, onProduct, offerCounts: counts, canEdit, title = 'Search groceries', renderControl, autoFocus = false }) {
  const [query, setQuery] = useState('')
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [submitted, setSubmitted] = useState(0)
  const input = useRef(null)
  const handled = useRef(0)
  const shown = useRef(null)
  useLayoutEffect(() => { if (autoFocus) input.current?.focus({ preventScroll: true }) }, [autoFocus])
  useEffect(() => {
    const controller = new AbortController()
    const value = query.trim()
    setError(null)
    // Each search is a live call to Ocado, whose bot check starts refusing every
    // call after a burst of them. So wait for typing to pause and for two letters.
    // The previous results stay on screen (dimmed) until the new ones arrive.
    if (value.length < SEARCH_MIN_LENGTH) { shown.current = null; setResult(null); setLoading(false); return () => controller.abort() }
    const now = submitted !== handled.current
    handled.current = submitted
    if (now && shown.current === value) { setLoading(false); return () => controller.abort() }
    setLoading(true)
    const timer = window.setTimeout(async () => {
      try {
        const next = await request(`/search?q=${encodeURIComponent(value)}`, { signal: controller.signal })
        if (!controller.signal.aborted) { shown.current = next.query; setResult(next) }
      } catch (failure) {
        if (!controller.signal.aborted && failure.name !== 'AbortError') {
          setError(failure.message)
          if (failure.status === 401 || failure.status === 403) reportError(failure)
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }, now ? 0 : SEARCH_DEBOUNCE_MS)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [query, submitted, reportError])
  const quantities = new Map(lines.map((line) => [String(line.sku), line.quantity]))
  const short = query.trim().length < SEARCH_MIN_LENGTH
  return <div className="search-view">
    {title && <div className="section-heading"><h2>{title}</h2></div>}
    {!canEdit && <p className="results-label"><IconLock size={14} /> Editing is closed for this delivery, so items can't be added.</p>}
    <form className="search-bar" role="search" onSubmit={(event) => { event.preventDefault(); dismissKeyboard(input.current); setSubmitted((value) => value + 1) }}>
      <label className="search-field"><IconSearch size={22} aria-hidden="true" /><input ref={input} type="search" enterKeyHint="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search for milk, bread, fish…" aria-label="Search Ocado products" autoComplete="off" autoCorrect="off" spellCheck={false} />{query && <button type="button" aria-label="Clear search" onClick={() => { setQuery(''); input.current?.focus() }}><IconX size={18} /></button>}</label>
      <span className={`search-progress ${loading ? 'is-active' : ''}`} aria-hidden="true" />
    </form>
    {loading && <span className="visually-hidden" role="status">Searching…</span>}
    {error && <ToastMessage message={error} type="error" />}
    <div className={`search-results ${loading && result ? 'is-refreshing' : ''}`} onTouchMove={() => dismissKeyboard(input.current)}>
      {short && <Empty icon={IconSearch} title="What’s on your list?">Find your favourite groceries.</Empty>}
      {!short && !result && loading && <div className="search-grid" aria-hidden="true">{[0, 1, 2, 3].map((index) => <div className="search-product search-skeleton" key={index}><span className="skeleton-block" /><span className="skeleton-line" /><span className="skeleton-line short" /></div>)}</div>}
      {!short && result && !result.products?.length && !loading && <Empty icon={IconSearch} title="Nothing on this shelf">Try another name or a simpler search.</Empty>}
      {!short && result?.products?.length > 0 && <><p className="results-label" aria-live="polite">{result.products.length} results for “{result.query}”</p><div className="search-grid">{result.products.map((product) => <article className="search-product" key={product.sku}><div className="product-topline"><button type="button" className="product-image-button" aria-label={`View ${product.name || product.sku}`} onClick={() => onProduct(product)}><ProductImage src={product.image_url} /></button>{product.in_stock === false && <span className="stock-badge">Out of stock</span>}</div><h3><button type="button" className="product-title-button" onClick={() => onProduct(product)}>{product.name || product.sku}</button></h3><p className="pack">{product.pack}</p><Offers offers={product.offers} onOffer={onOffer} counts={counts} /><div className="product-bottom"><div><strong>{money(product.price)}</strong>{product.base_price != null && <span className="was-price">was {money(product.base_price)}</span>}{product.unit_price != null && <small>{money(product.unit_price)}{product.unit_basis ? ` / ${product.unit_basis}` : ''}</small>}</div>{renderControl ? renderControl(product) : <Quantity name={product.name || product.sku} readOnly={!canEdit} quantity={quantities.get(String(product.sku)) || 0} disabled={locked} unavailable={product.in_stock === false} onChange={(quantity) => changeQuantity({ kind: 'quantity', sku: product.sku, name: product.name, quantity }, product)} />}</div></article>)}</div></>}
    </div>
  </div>
}

function Slots({ queue, targetId, locked, action, reportError }) {
  const [items, setItems] = useState(null)
  const [error, setError] = useState(null)
  const [selected, setSelected] = useState(null)
  const [reload, setReload] = useState(0)
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    setSelected(null)
    request(`/slots?target_id=${encodeURIComponent(targetId)}`, { signal: controller.signal }).then((next) => {
      if (!controller.signal.aborted) setItems(next.items || [])
    }).catch((failure) => {
      if (!controller.signal.aborted) {
        setError(failure.message)
        if (failure.status === 401 || failure.status === 403) reportError(failure)
      }
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [targetId, reload, reportError])
  const [openDay, setOpenDay] = useState(null)
  const [openPeriod, setOpenPeriod] = useState(null)
  const groups = new Map()
  for (const slot of items || []) {
    const key = slot.day || (slot.start ? formatDate(slot.start, { year: 'numeric', month: '2-digit', day: '2-digit' }) : 'Date unavailable')
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key).push(slot)
  }
  const queued = queue?.target_id && queue.target_id === targetId ? queue.actions?.findLast((item) => item.kind === 'slot') : null
  return <>
    <div className="section-heading"><h2>Delivery times</h2><button type="button" className="text-button" disabled={loading} onClick={() => setReload((value) => value + 1)}>Refresh</button></div>
    <p className="section-copy">Choose a day, then a time that suits you. We’ll save your choice automatically after you confirm.</p>
    {loading && <ToastMessage message="Finding delivery times…" toastKey="slots-loading" duration={0} />}
    {error && <ToastMessage message={error} type="error" />}
    {!loading && !error && !items?.length && <Empty icon={IconCalendarWeek} title="No delivery slots available">Try refreshing later. Your current booking has not changed.</Empty>}
    {!loading && !error && [...groups].map(([date, slots]) => {
      const available = slots.filter((slot) => slot.available)
      const periods = ['Morning', 'Afternoon', 'Evening', 'Other times'].map((label) => ({ label, slots: slots.filter((slot) => {
        const hour = slot.start ? Number(formatDate(slot.start, { hour: '2-digit', hourCycle: 'h23' })) : NaN
        return label === (Number.isNaN(hour) ? 'Other times' : hour < 12 ? 'Morning' : hour < 17 ? 'Afternoon' : 'Evening')
      }) })).filter((period) => period.slots.length)
      const label = slots[0].day ? day(`${slots[0].day}T12:00:00`) : day(slots[0].start)
      const prices = available.map((slot) => slot.price).filter((price) => price != null)
      return <section className="slot-day" key={date}>
        <button type="button" className="day-toggle" aria-expanded={openDay === date} aria-controls={`day-${date.replaceAll(/[^a-zA-Z0-9]/g, '')}`} onClick={() => { setOpenDay(openDay === date ? null : date); setOpenPeriod(null); setSelected(null) }}><span><strong>{label}</strong><small>{available.length ? `${available.length} times${prices.length ? ` · from ${money(Math.min(...prices))}` : ''}` : 'No available times'}</small></span><span aria-hidden="true">{openDay === date ? '−' : '+'}</span></button>
        <div id={`day-${date.replaceAll(/[^a-zA-Z0-9]/g, '')}`} hidden={openDay !== date}>{periods.map((period) => <section className="slot-period" key={period.label}>
          <button type="button" className="period-toggle" aria-expanded={openPeriod === period.label} onClick={() => { setOpenPeriod(openPeriod === period.label ? null : period.label); setSelected(null) }}><span>{period.label}<small>{period.label === 'Morning' ? 'Before 12 noon' : period.label === 'Afternoon' ? '12 noon – 5pm' : period.label === 'Evening' ? 'From 5pm' : ''}</small></span><span aria-hidden="true">{openPeriod === period.label ? '−' : '+'}</span></button>
          <div className="slot-grid" hidden={openPeriod !== period.label}>{period.slots.map((slot) => <button type="button" className={`slot-option ${selected?.slot_id === slot.slot_id ? 'selected' : ''}`} key={slot.slot_id} aria-pressed={selected?.slot_id === slot.slot_id} disabled={!slot.available || locked} onClick={() => setSelected({ ...slot, target_id: targetId })}><strong>{slotTime(slot.start, slot.end)}</strong><span>{slot.available ? money(slot.price) : 'Unavailable'}</span>{slot.eco && <small className="eco"><IconLeaf size={14} />Greener slot</small>}{queued?.slot_id === slot.slot_id && <small>Your new choice</small>}</button>)}</div>
        </section>)}</div>
      </section>
    })}
    {selected && <section className="slot-confirm"><div><span className="eyebrow">Your selection</span><h3>{day(selected.start)}</h3><p>{slotTime(selected.start, selected.end)} · {money(selected.price)}</p></div><button type="button" className="button button-primary" disabled={locked || loading || Boolean(error) || selected.target_id !== targetId} onClick={async () => { const accepted = await action({ kind: 'slot', target_id: selected.target_id, slot_id: selected.slot_id, start: selected.start, end: selected.end }); if (accepted) setSelected(null) }}>Choose this time<IconArrowRight size={18} /></button></section>}
  </>
}

function Account({ auth, busy, authenticate, accessExpired, selectAccount, queueBlocked }) {
  const [email, setEmail] = useState(auth?.email || '')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [confirmLogout, setConfirmLogout] = useState(false)
  const [accountId, setAccountId] = useState(auth?.account_id ?? '')
  useEffect(() => { setAccountId(auth?.account_id ?? ''); setConfirmLogout(false) }, [auth?.account_id, auth?.account_version])
  useEffect(() => { setEmail(auth?.email || ''); setPassword(''); setCode('') }, [auth?.email, auth?.account_id])
  const otp = auth?.status === 'awaiting_otp' || auth?.status === 'otp_required'
  return <>
    <div className="section-heading"><div><span className="eyebrow">One account, together</span><h2>Shared account</h2></div></div>
    {auth?.accounts?.length > 0 && <form className="account-form account-choice" onSubmit={async (event) => { event.preventDefault(); await selectAccount(accountId) }}>
      <label>Ocado account for everyone<select value={accountId} onChange={(event) => setAccountId(event.target.value)} disabled={busy || accessExpired || queueBlocked}>
        {!auth.account_id && <option value="">Choose an account</option>}
        {auth.accounts.map((account) => <option key={account.id} value={account.id}>{account.label}{account.email ? ` · ${account.email}` : ''}</option>)}
      </select></label>
      <p>Everyone uses this selection for the basket, delivery and shared changes.</p>
      {queueBlocked && <ToastMessage message="Save or cancel the changes before switching accounts." />}
      <button type="submit" className="button button-primary" disabled={busy || accessExpired || queueBlocked || !accountId || Number(accountId) === auth.account_id}>{busy ? 'Changing account…' : 'Use this account for everyone'}</button>
    </form>}
    <div className="account-status"><span className={`status-dot ${isReady(auth) ? 'connected' : ''}`} /><div><strong>{isReady(auth) ? 'Ocado is connected' : otp ? 'One-time code needed' : 'Connect to Ocado'}</strong><p>{auth?.email || 'The household’s shared Ocado account'}</p></div><span className="status-pill">{auth?.status?.replaceAll('_', ' ') || 'Checking'}</span></div>
    <p className="section-copy">Everyone authorised for this app uses the same Ocado login, delivery, saved payment method and changes. Signing out disconnects it for everyone.</p>

    {!isReady(auth) && !otp && <form className="account-form" onSubmit={async (event) => { event.preventDefault(); const secret = password; setPassword(''); await authenticate('/login', { email: email.trim(), password: secret }) }}><label>Email address<input type="email" autoComplete="username" required value={email} onChange={(event) => setEmail(event.target.value)} disabled={busy || accessExpired} /></label><label>Password<input type="password" autoComplete="current-password" required value={password} onChange={(event) => setPassword(event.target.value)} disabled={busy || accessExpired} /></label><button className="button button-primary" type="submit" disabled={busy || accessExpired}>{busy ? 'Connecting…' : 'Connect shared account'}<IconArrowRight size={18} /></button></form>}
    {otp && <form className="account-form" onSubmit={async (event) => { event.preventDefault(); const accepted = await authenticate('/otp', { code: code.trim() }); if (accepted) setCode('') }}><p>Enter the one-time code sent by Ocado to finish connecting the shared account.</p><label>One-time code<input type="text" inputMode="numeric" autoComplete="one-time-code" required value={code} onChange={(event) => setCode(event.target.value)} disabled={busy || accessExpired} /></label><button type="submit" className="button button-primary" disabled={busy || accessExpired}>{busy ? 'Verifying…' : 'Verify code'}</button></form>}
    <div className="account-actions"><button type="button" className="button button-outline" disabled={busy || accessExpired} onClick={() => authenticate('/session/refresh')}>{busy ? 'Please wait…' : 'Refresh Ocado session'}</button>{auth?.status && auth.status !== 'logged_out' && <button type="button" className="text-button danger-text" disabled={busy || accessExpired} onClick={() => setConfirmLogout(true)}>Disconnect shared account</button>}</div>
    {confirmLogout && <Confirm title="Disconnect for everyone?" onClose={() => setConfirmLogout(false)}><p>This logs the shared Ocado account out for every authorised user. It does not cancel a booked delivery.</p><button type="button" className="button button-danger" disabled={busy} onClick={async () => { const accepted = await authenticate('/logout'); if (accepted) setConfirmLogout(false) }}>Disconnect shared account</button></Confirm>}
  </>
}

const DIALOG_EXIT_MS = 170

function Confirm({ title, children, onClose, closeLabel = 'Go back' }) {
  const ref = useRef(null)
  const titleId = useId()
  const [closing, setClosing] = useState(false)
  const timer = useRef(null)
  useEffect(() => {
    const dialog = ref.current
    if (!dialog.open) dialog.showModal()
    return () => window.clearTimeout(timer.current)
  }, [])
  // Play the closing animation, then let the parent unmount the dialog.
  const close = useCallback(() => {
    if (timer.current) return
    setClosing(true)
    timer.current = window.setTimeout(onClose, window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : DIALOG_EXIT_MS)
  }, [onClose])
  return <dialog ref={ref} className={`confirm-dialog ${closing ? 'is-closing' : ''}`} aria-labelledby={titleId}
    onCancel={(event) => { event.preventDefault(); close() }}
    onClick={(event) => {
      // A click on the dimmed backdrop lands on the dialog itself, outside its box.
      if (event.target !== ref.current) return
      const box = ref.current.getBoundingClientRect()
      if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) close()
    }}>
    <div className="dialog-heading"><h2 id={titleId}>{title}</h2><button type="button" className="icon-button" aria-label="Close" onClick={close}><IconX size={22} /></button></div>
    {children}
    <button type="button" className="button button-outline" onClick={close}>{closeLabel}</button>
  </dialog>
}

function ShopError({ error, accessExpired, clearError, refresh }) {
  const { notify, dismiss } = useToasts()
  useEffect(() => {
    notify(accessExpired ? 'Sign in again to continue.' : error, {
      key: 'shop-error', type: 'error',
      action: { label: accessExpired ? 'Sign in' : 'Refresh', onClick: () => {
        if (accessExpired) window.location.reload()
        else { clearError(); void refresh() }
      } },
    })
    return () => dismiss('shop-error')
  }, [error, accessExpired, clearError, refresh, notify, dismiss])
  return null
}

export default function App() {
  const shop = useSharedShop()
  const { notify } = useToasts()
  const [tab, setTab] = useState('basket')
  const [now, setNow] = useState(Date.now())
  const [checkout, setCheckout] = useState(false)
  const [deliveryPicker, setDeliveryPicker] = useState(false)
  const [offer, setOffer] = useState(null)
  const [product, setProduct] = useState(null)
  const [online, setOnline] = useState(navigator.onLine)
  // The delivery chosen in the picker, shown in the header while its basket loads.
  const [picked, setPicked] = useState(null)
  const [focusSearch, setFocusSearch] = useState(false)
  const keyboardProxy = useRef(null)
  useEffect(() => { setCheckout(false); setOffer(null); setProduct(null); setDeliveryPicker(false); setPicked(null) }, [shop.auth?.account_id, shop.auth?.account_version])
  // Re-rendering the whole shop every second made scrolling and typing stutter.
  // Only the save countdown needs a per-second clock; edit cut-offs are minutes apart.
  const counting = shop.queue?.status === 'pending' && Boolean(shop.queue?.due_at)
  useEffect(() => {
    setNow(Date.now())
    const timer = window.setInterval(() => setNow(Date.now()), counting ? 1000 : 20000)
    return () => window.clearInterval(timer)
  }, [counting])
  useEffect(() => {
    const update = () => setOnline(navigator.onLine)
    window.addEventListener('online', update)
    window.addEventListener('offline', update)
    return () => { window.removeEventListener('online', update); window.removeEventListener('offline', update) }
  }, [])
  // While a phone keyboard is up, the bottom navigation, total and toasts float
  // over the few results still visible. Tuck them away until typing stops.
  useEffect(() => {
    if (!window.matchMedia('(pointer: coarse)').matches) return undefined
    const typing = (element) => element?.matches?.('input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]), textarea, select') && !element.classList.contains('keyboard-proxy')
    const update = () => document.documentElement.classList.toggle('keyboard-open', typing(document.activeElement))
    const later = () => window.setTimeout(update, 0)
    document.addEventListener('focusin', update)
    document.addEventListener('focusout', later)
    return () => { document.removeEventListener('focusin', update); document.removeEventListener('focusout', later); document.documentElement.classList.remove('keyboard-open') }
  }, [])
  useEffect(() => { if (picked && shop.state?.target_id === picked.order_id) setPicked(null) }, [picked, shop.state?.target_id])
  const ready = isReady(shop.auth)
  const canManageSettings = shop.auth?.can_manage_settings === true
  const order = shop.state?.order
  const canEdit = Boolean(shop.state) && canEditOrder(order, now)
  const currentTab = (tab === 'account' && !canManageSettings) || (tab === 'slots' && !canEdit) ? 'basket' : tab
  useEffect(() => { if (!canEdit) setCheckout(false) }, [canEdit])
  useEffect(() => { setCheckout(false); setOffer(null); setProduct(null) }, [shop.targetId])
  const locked = shop.locked || !online || !canEdit
  const quantityLocked = shop.quantityLocked || !online || !canEdit
  const changeQuantity = (body, product) => shop.setQuantity(body, product)
  const lines = basketEditing(shop.state, shop.queue, shop.targetId, shop.optimistic, shop.products)
  const effectiveLines = lines.map((line) => ({ ...line, quantity: line.pending_quantity ?? line.quantity })).filter((line) => line.quantity > 0)
  const basket = shop.state?.basket
  const counts = offerCounts(effectiveLines)
  const totalItems = lines.reduce((sum, line) => sum + line.quantity, 0)
  const total = estimatedTotal(basket?.total, lines)
  const navigate = (next) => {
    if (next !== tab) window.scrollTo({ top: 0 })
    setFocusSearch(false)
    setTab(next)
    document.getElementById('shop-content')?.focus({ preventScroll: true })
  }
  const openSearch = () => {
    // iOS only raises the keyboard for a focus made during the tap itself, and the
    // search field doesn't exist yet. Focus a stand-in now; the field takes over.
    keyboardProxy.current?.focus({ preventScroll: true })
    window.scrollTo({ top: 0 })
    setTab('search')
    setFocusSearch(true)
    // If the field can't appear (the basket is still loading), drop the keyboard.
    window.setTimeout(() => { if (document.activeElement === keyboardProxy.current) keyboardProxy.current.blur() }, 800)
  }
  const chooseDelivery = (next) => {
    setPicked(next)
    return shop.selectDelivery(next.order_id).then((accepted) => { if (!accepted) setPicked(null); return accepted })
  }
  const reservedLocked = shop.busy || shop.syncing || shop.stale || shop.accessExpired || !online
  const saveExclusion = async (line, quantity) => {
    const accepted = await shop.setReservedRule({ sku: line.sku, name: line.name || line.sku, quantity })
    if (accepted) notify(quantity === null ? 'Ocado will choose this item in future Reserved deliveries.' : shop.state?.reserved?.enabled ? 'Excluded. It will be taken out of upcoming Reserved deliveries within a minute or two.' : 'Exclusion saved. Enable automatic rules in Reserved to apply it.', { type: 'success' })
  }
  const basketProps = { reserved: shop.state?.reserved, reservedLocked, onReservedRule: saveExclusion, lines, basket, order, queue: shop.queue, locked, quantityLocked, changeQuantity, canEdit, onOffer: setOffer, offerCounts: counts, onProduct: setProduct, onSearch: () => navigate('search'), onCheckout: () => setCheckout({ ...shop.selection, target_id: shop.targetId }) }
  return <div className="ocado-app">
    <a className="skip-link" href="#shop-content">Skip to shop</a>
    <header className="app-header"><div className="header-inner">
      <a className="brand" href="#" onClick={(event) => { event.preventDefault(); navigate('basket') }} aria-label="Shared shop basket"><span className="brand-mark"><IconLeaf size={22} stroke={1.6} /></span><span>ocado<span className="brand-subtitle">the shared shop</span></span></a>
      {currentTab !== 'search' ? <button type="button" className="header-search" onClick={openSearch} disabled={!ready}><IconSearch size={18} aria-hidden="true" /><span>Search groceries</span></button> : <span className="header-spacer" />}
      <DeliveryPill order={order} picked={picked} ready={ready} loading={shop.loading || (shop.syncing && !shop.state)} canEdit={canEdit} earlier={shop.state?.earlier_delivery} onPick={() => setDeliveryPicker(true)} />
    </div></header>
    <input ref={keyboardProxy} className="keyboard-proxy" type="text" tabIndex={-1} aria-hidden="true" />
    <div className="app-layout"><EditingStatus key={`${shop.auth?.account_id}:${shop.auth?.account_version}`} queue={shop.queue} products={shop.state?.change_products} undo={shop.undo} retry={() => shop.retry()} check={() => shop.check()} now={now} editingClosed={queuedEditingClosed(shop.queue, shop.targetId, order, now)} busy={shop.busy || !online || shop.accessExpired} cancel={() => shop.cancel({ ...shop.selection, target_id: shop.queue.target_id })} />
    <div className="workspace">
      {!online && <ToastMessage message="You’re offline. Reconnect before making changes." toastKey="offline" type="error" />}
      {shop.error && <ShopError {...shop} />}
      {shop.auth?.reserved_warnings?.map((run) => <div className="reserved-warning" role="alert" key={run.order_id}><IconAlertTriangle size={20} aria-hidden="true" /><div><strong>Reserved delivery needs attention</strong><p>{run.warning}</p><button type="button" className="text-button" onClick={() => navigate('reserved')}>Review Reserved rules</button></div></div>)}
      {shop.otherDeliveryPending && <ToastMessage message="Changes for another delivery are waiting to save." toastKey="other-delivery" />}
      <main id="shop-content" className="content-panel" tabIndex={-1} aria-busy={shop.loading || shop.syncing}><ErrorBoundary resetKey={currentTab}><div className="tab-view" key={currentTab}>
        {shop.loading && !shop.auth ? <ToastMessage message="Opening your shop…" toastKey="shop-loading" duration={0} /> : <>
          {ready && shop.stale && !shop.error && <ToastMessage message="Your basket is out of date. Updating it…" toastKey="basket-stale" duration={0} action={{ label: 'Refresh', onClick: shop.refresh }} />}

          {(canManageSettings && (!ready || currentTab === 'account')) ? <Account key={`${shop.auth?.account_id}:${shop.auth?.account_version}`} selectAccount={shop.selectAccount} queueBlocked={['pending', 'running', 'failed'].includes(shop.queue?.status)} auth={shop.auth} busy={shop.busy} authenticate={shop.authenticate} accessExpired={shop.accessExpired} /> : !ready ? <ToastMessage message="Please ask Nikhil to reconnect Ocado. Your booked delivery is still with Ocado." toastKey="shop-disconnected" type="error" /> : !shop.state ? <ToastMessage message={shop.syncing ? 'Loading your basket…' : 'Refresh the shop to try again.'} toastKey="basket-loading" type={shop.syncing ? 'info' : 'error'} duration={shop.syncing ? 0 : 9000} /> : <>
            {currentTab === 'reserved' && <ReservedRules key={`${shop.auth?.account_id}:${shop.auth?.account_version}`} selection={shop.selection} reportError={shop.reportError} lines={effectiveLines} order={order} locked={reservedLocked} revision={shop.auth?.reserved_revision} onSaved={shop.refresh} onViewDelivery={async (id) => { if (await shop.selectDelivery(id)) navigate('basket') }} renderSearch={(renderControl) => <Search lines={[]} canEdit title="Find products" reportError={shop.reportError} onProduct={(next) => setProduct({ ...next, rulesOnly: true })} onOffer={(next) => setOffer({ ...next, rulesOnly: true })} renderControl={renderControl} />} />}
            {currentTab === 'basket' && <Basket {...basketProps} />}
            {currentTab === 'search' && <Search key={`${shop.auth?.account_id}:${shop.auth?.account_version}`} autoFocus={focusSearch} title={null} lines={effectiveLines} locked={quantityLocked} canEdit={canEdit} changeQuantity={changeQuantity} reportError={shop.reportError} onProduct={setProduct} onOffer={setOffer} offerCounts={counts} />}
            {currentTab === 'slots' && <Slots key={`${shop.auth?.account_id}:${shop.auth?.account_version}`} queue={shop.queue} targetId={shop.targetId} locked={locked} action={shop.action} reportError={shop.reportError} />}
          </>}
        </>}
      </div></ErrorBoundary></main><p className="app-footnote">Prices and offers are confirmed by Ocado. Times shown for the UK.</p>
    </div></div>
    <nav className="bottom-nav" aria-label="Shared shop navigation">{tabs.filter(({ id }) => (id !== 'account' || canManageSettings) && (id !== 'slots' || canEdit)).map(({ id, label, icon: Icon }) => <button type="button" key={id} className={currentTab === id ? 'active' : ''} aria-current={currentTab === id ? 'page' : undefined} onClick={() => navigate(id)}><span className="nav-icon"><Icon size={23} stroke={currentTab === id ? 2 : 1.6} />{id === 'basket' && totalItems > 0 && <span className="nav-badge">{totalItems > 99 ? '99+' : totalItems}</span>}</span><span>{label}</span></button>)}</nav>
    {currentTab !== 'reserved' && ready && shop.state && total.amount != null && <button type="button" className="total-pill" aria-label={`${total.estimated ? 'Estimated basket total' : 'Basket total'} ${money(total.amount)}. View basket`} onClick={() => navigate('basket')}><IconBasket size={18} aria-hidden="true" /><span>{total.estimated ? 'Est.' : 'Total'}</span><strong>{money(total.amount)}{total.partial ? '+' : ''}</strong></button>}
    {deliveryPicker && <DeliveryPicker key={`${shop.auth?.account_id}:${shop.auth?.account_version}`} selection={shop.selection} targetId={picked?.order_id ?? shop.targetId} queue={shop.queue} busy={shop.busy} initial={shop.state?.deliveries} onSelect={chooseDelivery} onClose={() => setDeliveryPicker(false)} />}
    {product && <ProductDetails key={`${shop.auth?.account_id}:${shop.auth?.account_version}:${product.sku}`} initial={product} selection={shop.selection} onClose={() => setProduct(null)} onOffer={(next) => { setProduct(null); setOffer({ ...next, rulesOnly: product.rulesOnly }) }} />}
    {offer && <OfferPicker key={`${shop.auth?.account_id}:${shop.auth?.account_version}:${offer.id}`} offer={offer} lines={effectiveLines} locked={locked || offer.rulesOnly} canEdit={canEdit && !offer.rulesOnly} selection={shop.selection} targetId={shop.targetId} addOffer={shop.addOffer} addSingle={changeQuantity} reportError={shop.reportError} onClose={() => setOffer(null)} />}
    {checkout && <Confirm title="Place your order?" onClose={() => setCheckout(false)}>
      {checkout.target_id !== shop.targetId && <ToastMessage message="Your delivery has changed. Go back and review your basket before confirming." type="error" />}
      <p>You are confirming checkout of the <strong>{order ? 'booked delivery' : 'active shared basket'}</strong> with {totalItems} items, using the shared account’s saved payment method.</p>
      <div className="confirmation-total"><span>Last known total</span><strong>{money(basket?.total)}</strong></div>
      <p>Your changes may affect the final total. We’ll place your order when you’ve finished editing. You can cancel your changes before saving starts.</p>
      <p className="muted">If Ocado needs you to verify payment, we’ll let you know. We won’t try a payment again automatically.</p>
      <button type="button" className="button button-primary" disabled={locked || checkout.target_id !== shop.targetId || !totalItems || shop.queue?.actions?.some((item) => item.kind === 'checkout')} onClick={async () => { const accepted = await shop.action({ ...checkout, kind: 'checkout', confirm: true }); if (accepted) setCheckout(false) }}>{shop.busy ? 'Please wait…' : 'Confirm order'}</button>
    </Confirm>}
  </div>
}
