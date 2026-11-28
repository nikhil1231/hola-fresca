import { IconMinus, IconPlus, IconTrash } from '@tabler/icons-react'

export default function Quantity({ name, quantity, disabled, onChange, unavailable = false, readOnly = false, mode = 'basket' }) {
  if (readOnly) return quantity > 0 ? <span className="readonly-quantity" aria-label={`${name}: ${quantity} in basket`}><span className="quantity-prefix" aria-hidden="true">×</span><strong>{quantity}</strong></span> : null
  return <div className="quantity" aria-label={mode === 'rule' ? `Target packs for ${name}` : `Quantity for ${name}`}>
    <button type="button" aria-label={mode === 'rule' ? `Reduce target packs for ${name}` : quantity === 1 ? `Remove ${name} from basket` : `Remove one ${name}`} disabled={disabled || quantity === 0} onClick={() => onChange(quantity - 1)}>{quantity === 1 && mode === 'basket' ? <IconTrash size={19} /> : <IconMinus size={19} />}</button>
    <output aria-label={`${name} quantity`}>{quantity}</output>
    <button type="button" aria-label={mode === 'rule' ? `Increase target packs for ${name}` : `Add one ${name}`} disabled={disabled || quantity >= 50 || unavailable} onClick={() => onChange(quantity + 1)}><IconPlus size={17} /></button>
  </div>
}
