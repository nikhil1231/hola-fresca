import { IconStarFilled } from '@tabler/icons-react'

// Ocado's average customer rating, kept to a star and one decimal so it fits beside the pack size.
export default function Rating({ value, count }) {
  if (!(value > 0)) return null
  const shown = Number(value).toFixed(1)
  const label = `Rated ${shown} out of 5${count ? ` from ${count} review${count === 1 ? '' : 's'}` : ''}`
  // A real space, not a margin, so a rating that wraps starts flush with the line.
  return <>{' '}<span className="rating" role="img" aria-label={label} title={label}><IconStarFilled size={12} aria-hidden="true" />{shown}</span></>
}
