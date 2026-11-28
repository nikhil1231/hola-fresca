import { useState } from 'react'
import { IconShoppingBag } from '@tabler/icons-react'

export default function ProductImage({ src }) {
  const [failed, setFailed] = useState(null)
  if (!src || failed === src) return <span className="product-placeholder"><IconShoppingBag size={26} stroke={1.3} /></span>
  return <img className="product-image" src={src} alt="" loading="lazy" referrerPolicy="no-referrer" onError={() => setFailed(src)} />
}
