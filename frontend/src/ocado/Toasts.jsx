import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { IconCheck, IconInfoCircle, IconX } from '@tabler/icons-react'

import { ToastContext, useToasts } from './toastContext.js'

const TOAST_EXIT_MS = 160
// A loading message for something that finishes quickly only flickers, so
// progress toasts wait this long before they appear.
const LOADING_DELAY_MS = 450

function Toast({ item, dismiss }) {
  useEffect(() => {
    if (item.duration === 0 || item.leaving) return
    const timer = window.setTimeout(() => dismiss(item.key), item.duration ?? (item.type === 'error' ? 9000 : 4500))
    return () => window.clearTimeout(timer)
  }, [item, dismiss])
  const Icon = item.type === 'success' ? IconCheck : IconInfoCircle
  return <div className={`shop-toast toast-${item.type || 'info'} ${item.leaving ? 'is-leaving' : ''}`} role={item.type === 'error' ? 'alert' : 'status'}>
    <Icon size={20} aria-hidden="true" /><span>{item.message}</span>
    {item.action && <button type="button" className="toast-action" onClick={() => { item.action.onClick(); dismiss(item.key) }}>{item.action.label}</button>}
    <button type="button" className="icon-button" aria-label="Dismiss notification" onClick={() => dismiss(item.key)}><IconX size={18} /></button>
  </div>
}

export function ToastProvider({ children }) {
  const [items, setItems] = useState([])
  const [portalHost] = useState(() => document.createElement('div'))
  const popover = useRef(null)
  const visible = useRef(false)
  const nextId = useRef(0)
  // A dismissed toast fades out before it leaves, so the stack never jumps.
  const dismiss = useCallback((key) => {
    setItems((current) => current.some((item) => item.key === key && !item.leaving)
      ? current.map((item) => item.key === key ? { ...item, leaving: true } : item)
      : current)
    // A toast re-sent under the same key meanwhile is new, not leaving, and stays.
    window.setTimeout(() => setItems((current) => current.filter((item) => !(item.key === key && item.leaving))), TOAST_EXIT_MS)
  }, [])
  const notify = useCallback((message, options = {}) => {
    const item = { ...options, message, id: ++nextId.current, key: options.key || `toast-${nextId.current}` }
    setItems((current) => {
      const previous = current.find((old) => old.key === item.key && !old.leaving)
      // Same message again: keep the toast in place instead of re-animating it.
      if (previous && previous.message === item.message && previous.type === item.type) return current
      return [...current.filter((old) => old.key !== item.key), item].slice(-3)
    })
  }, [])
  useEffect(() => {
    const position = () => {
      // A modal makes elements outside it inert. Keep the toast inside the
      // active dialog so its dismissal and recovery buttons remain usable.
      const target = [...document.querySelectorAll('dialog[open]')].at(-1) || document.body
      if (portalHost.parentNode === target) return
      if (popover.current?.matches(':popover-open')) popover.current.hidePopover()
      target.append(portalHost)
      if (visible.current) popover.current?.showPopover?.()
    }
    const observer = new MutationObserver(position)
    observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['open'] })
    position()
    return () => { observer.disconnect(); portalHost.remove() }
  }, [portalHost])
  useEffect(() => {
    // Native popovers keep feedback visible above an open details dialog too.
    visible.current = items.length > 0
    if (!popover.current?.isConnected) return
    const open = popover.current.matches?.(':popover-open')
    if (items.length && !open) popover.current.showPopover?.()
    if (!items.length && open) popover.current.hidePopover?.()
  }, [items])
  return <ToastContext.Provider value={{ notify, dismiss }}>{children}{createPortal(
    <div ref={popover} className="toast-region" popover="manual" aria-label="Notifications">{items.map((item) => <Toast key={item.id} item={item} dismiss={dismiss} />)}</div>, portalHost,
  )}</ToastContext.Provider>
}

// Feedback has no footprint in the page layout and is announced once.
// Progress messages (info with no timeout) wait a moment before showing, so a
// quick load never flashes a toast on and straight off again.
export function ToastMessage({ message, toastKey, type = 'info', duration, delay, action }) {
  const { notify, dismiss } = useToasts()
  const wait = delay ?? (type === 'info' && duration === 0 ? LOADING_DELAY_MS : 0)
  const actionRef = useRef(action)
  actionRef.current = action
  const actionLabel = action?.label
  useEffect(() => {
    const key = toastKey || message
    const show = () => notify(message, { key, type, duration, action: actionLabel ? { label: actionLabel, onClick: () => actionRef.current?.onClick() } : undefined })
    const timer = wait ? window.setTimeout(show, wait) : null
    if (!wait) show()
    return () => { if (timer) window.clearTimeout(timer); dismiss(key) }
  }, [message, toastKey, type, duration, wait, actionLabel, notify, dismiss])
  return null
}
