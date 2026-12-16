import { useEffect, useState } from 'react'
import { IconShoppingBag, IconTrash } from '@tabler/icons-react'
import { request } from './api.js'
import ProductImage from './ProductImage.jsx'
import Quantity from './Quantity.jsx'
import { useToasts } from './toastContext.js'

const deliveryDate = (value) => value ? new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/London', weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }).format(new Date(value)) : 'Date unavailable'
const statuses = {
  no_rules: 'No adjustments yet', disabled: 'Adjustments off', waiting: 'Ready for automatic check',
  queued: 'Waiting for unsaved changes',
  closed: 'Editing closed', completed: 'Adjusted', running: 'Applying adjustments', warning: 'Needs attention',
}

export function ReservedRules({ selection, reportError, lines, order, locked, revision, onSaved, onViewDelivery, renderSearch }) {
  const { notify } = useToasts()
  const [settings, setSettings] = useState(null)
  const [deliveries, setDeliveries] = useState(null)
  const [loadError, setLoadError] = useState('')
  const [products, setProducts] = useState({})
  const [busy, setBusy] = useState(false)
  const [dirty, setDirty] = useState(false)
  const [view, setView] = useState('rules')
  const [reload, setReload] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setLoadError('')
    request('/reserved', { signal: controller.signal }).then((data) => {
      if (controller.signal.aborted) return
      if (data.account_id !== selection.account_id || data.account_version !== selection.account_version) throw new Error('The Ocado account changed. Refresh the shop.')
      setDeliveries(data.deliveries)
      // Keep draft rules while refreshing delivery status.
      if (!dirty) setSettings(data)
    }).catch((error) => {
      if (!controller.signal.aborted) { setLoadError(error.message); reportError(error) }
    })
    return () => controller.abort()
  }, [selection.account_id, selection.account_version, reload, revision, reportError, dirty])

  if (!settings) return <><p role="status">{loadError || 'Loading Reserved deliveries…'}</p>{loadError && <button type="button" className="text-button" onClick={() => setReload((old) => old + 1)}>Try again</button>}</>
  const disabled = busy || locked
  const edit = (change) => {
    setDirty(true)
    setSettings((old) => ({ ...old, ...change, ...(change.rules?.length === 0 ? { enabled: false } : {}) }))
  }
  const update = (product, quantity) => {
    setProducts((old) => ({ ...old, [product.sku]: { ...old[product.sku], ...product } }))
    const existing = settings.rules.some((rule) => rule.sku === product.sku)
    edit({ rules: existing ? settings.rules.map((rule) => rule.sku === product.sku ? { ...rule, quantity } : rule) : [...settings.rules, { sku: product.sku, name: product.name || product.sku, quantity }] })
  }
  const controls = (product) => {
    const rule = settings.rules.find((item) => item.sku === product.sku)
    return <div className="reserved-product-controls"><Quantity name={product.name || product.sku} mode="rule" quantity={rule?.quantity || 0} disabled={disabled || (!rule && settings.rules.length >= 200)} onChange={(quantity) => update(product, quantity)} />{rule ? <span>{rule.quantity === 0 ? 'Excluded' : 'per delivery'}</span> : <button type="button" className="text-button" disabled={disabled || settings.rules.length >= 200} onClick={() => update(product, 0)}>Exclude</button>}</div>
  }
  const save = async () => {
    setBusy(true)
    try {
      const data = await request('/reserved', { body: { ...selection, enabled: settings.enabled, rules: settings.rules } })
      if (data.account_id !== selection.account_id || data.account_version !== selection.account_version) throw new Error('The Ocado account changed. Refresh the shop.')
      setSettings(data); setDirty(false); setReload((old) => old + 1)
      notify(data.enabled ? 'Reserved adjustments saved.' : 'Rules saved. Automatic adjustments are off.', { type: 'success' })
      void onSaved()
    } catch (error) { reportError(error) } finally { setBusy(false) }
  }
  const sources = [
    { id: 'rules', label: 'Your rules', count: settings.rules.length },
    { id: 'basket', label: 'From basket', count: lines.length },
    { id: 'search', label: 'Search' },
  ]
  return <section className="reserved-panel">
    <div className="section-heading"><h2>Reserved</h2><button type="button" className="text-button" disabled={disabled} onClick={() => setReload((old) => old + 1)}>Refresh</button></div>
    <p className="section-copy">Choose what goes into your automatic shop.</p>
    <div className="reserved-automation"><div><strong>Automatic adjustments</strong><p>{settings.enabled ? 'On · Applied to each Reserved delivery' : settings.rules.length ? 'Off · Your rules are saved for later' : 'Add a rule to get started'}</p></div><input type="checkbox" role="switch" aria-label="Apply my rules automatically" checked={settings.enabled} disabled={disabled || !settings.rules.length} onChange={(event) => edit({ enabled: event.target.checked })} /></div>
    <details className="reserved-deliveries">
      <summary>{deliveries?.length ? `${deliveries.length} Reserved ${deliveries.length === 1 ? 'delivery' : 'deliveries'} found` : 'No upcoming Reserved deliveries'}</summary>
      {loadError && <p role="alert">Couldn’t refresh deliveries: {loadError}</p>}
      <ul className="reserved-history">{deliveries?.map((delivery) => <li key={delivery.order_id}><div><strong>{deliveryDate(delivery.delivery_start)}</strong><p>{statuses[delivery.rule_status]}</p>{delivery.warning && <p role="alert">{delivery.warning}</p>}</div><button type="button" className="text-button" disabled={disabled} onClick={() => onViewDelivery(delivery.order_id)}>View basket</button></li>)}</ul>
    </details>
    <div className="reserved-sources" role="group" aria-label="Choose products for Reserved">{sources.map(({ id, label, count }) => <button type="button" key={id} aria-pressed={view === id} onClick={() => setView(id)}><span>{label}</span>{count > 0 && <small>{count}</small>}</button>)}</div>
    {view === 'rules' && <>
      {settings.rules.length ? <><p className="reserved-view-copy">Packs per delivery. Zero keeps an item out.</p><div className="product-list reserved-rules">{settings.rules.map((rule) => <article className="basket-line" key={rule.sku}><ProductImage src={products[rule.sku]?.image_url || lines.find((line) => line.sku === rule.sku)?.image_url} /><div className="product-information"><div className="reserved-rule-heading"><h3>{rule.name}</h3><button type="button" className="icon-button" aria-label={`Delete rule for ${rule.name}`} disabled={disabled} onClick={() => edit({ rules: settings.rules.filter((item) => item.sku !== rule.sku) })}><IconTrash size={18} /></button></div>{controls(rule)}</div></article>)}</div></> : <div className="reserved-empty"><span className="empty-icon"><IconShoppingBag size={28} stroke={1.4} /></span><h3>Your shop, with a few adjustments</h3><p>Keep your favourites. Leave out what you don’t need.</p><button type="button" className="button button-primary" onClick={() => setView('basket')}>Choose from your basket</button><button type="button" className="text-button" onClick={() => setView('search')}>Find a product</button></div>}
    </>}
    {view === 'basket' && <><p className="reserved-view-copy">{order ? deliveryDate(order.delivery_start) : 'Your current basket'} · Set packs per delivery, or exclude an item.</p><div className="product-list">{lines.map((line) => <article className="basket-line" key={line.sku}><ProductImage src={line.image_url} /><div className="product-information"><h3>{line.name || line.sku}</h3><p className="pack">{line.pack}</p>{controls(line)}</div></article>)}</div>{!lines.length && <p className="section-copy">Your basket is empty. Use Search to find a product.</p>}</>}
    <div hidden={view !== 'search'} className="reserved-search-view"><p className="reserved-view-copy">Set packs per delivery. Zero excludes an item.</p>{renderSearch(controls)}</div>
    {dirty && <div className="reserved-save-bar"><button type="button" className="text-button" disabled={disabled} onClick={() => { setDirty(false); setReload((old) => old + 1) }}>Discard</button><button type="button" className="button button-primary" disabled={disabled || (settings.enabled && !settings.rules.length)} onClick={save}>{busy ? 'Saving…' : 'Save changes'}</button></div>}
    <details className="reserved-help"><summary>How adjustments work</summary><p>Pack counts apply once to each upcoming Reserved delivery, and your later edits are left alone. Exclusions keep holding: if Ocado puts an excluded item back, it is taken out again, unless you added it back to that delivery here. Delete a rule to let Ocado choose again.</p><p>Adjustments wait for unsaved changes. A separate Ocado basket is left as it is. If they take the order below £40, the delivery is flagged for review.</p></details>
    {settings.runs.length > 0 && <details className="reserved-help"><summary>Adjustment history</summary><ul className="reserved-history">{settings.runs.map((run) => <li key={run.order_id}><div><strong>Order {run.order_id} · {statuses[run.status]}</strong>{run.warning && <p role="alert">{run.warning}</p>}</div></li>)}</ul></details>}
  </section>
}
