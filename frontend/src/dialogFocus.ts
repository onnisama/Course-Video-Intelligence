export const FOCUSABLE_SELECTOR = [
  'button:not(:disabled)',
  'textarea:not(:disabled)',
  'input:not(:disabled)',
  'select:not(:disabled)',
  'a[href]',
  '[tabindex]:not([tabindex="-1"])',
].join(', ')

export interface FocusableLike {
  focus: () => void
  disabled?: boolean
  isConnected?: boolean
  hidden?: boolean
  offsetParent?: unknown
  getAttribute?: (name: string) => string | null
}

export interface DialogLike<TNode = Node | null> extends FocusableLike {
  contains: (node: TNode) => boolean
  querySelectorAll: (selector: string) => ArrayLike<FocusableLike>
}

export interface KeydownLike {
  key: string
  shiftKey?: boolean
  preventDefault: () => void
  stopPropagation: () => void
}

function isFocusable(el: FocusableLike | null | undefined): el is FocusableLike {
  if (!el || typeof el.focus !== 'function') return false
  if (el.disabled) return false
  if (el.hidden) return false
  if (el.getAttribute?.('aria-hidden') === 'true') return false
  if (el.offsetParent === null) return false
  return true
}

export function getFocusableElements<TNode>(container: Pick<DialogLike<TNode>, 'querySelectorAll'>): FocusableLike[] {
  const nodes = container.querySelectorAll(FOCUSABLE_SELECTOR)
  const result: FocusableLike[] = []
  for (let i = 0; i < nodes.length; i += 1) {
    const node = nodes[i]
    if (isFocusable(node)) result.push(node)
  }
  return result
}

export function handleDialogKeydown<TNode = Node | null>(options: {
  event: KeydownLike
  dialog: DialogLike<TNode> | null
  activeElement: TNode
  submitting: boolean
  onClose: () => void
}): boolean {
  const { event, dialog, activeElement, submitting, onClose } = options
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    if (!submitting) {
      onClose()
    }
    return true
  }

  if (event.key !== 'Tab' || !dialog) return false

  const items = getFocusableElements(dialog)
  if (!items.length) {
    event.preventDefault()
    dialog.focus()
    return true
  }

  const first = items[0]
  const last = items[items.length - 1]
  const inside = (activeElement as unknown) === dialog || dialog.contains(activeElement)

  if (!inside) {
    event.preventDefault()
    ;(event.shiftKey ? last : first).focus()
    return true
  }

  if (event.shiftKey && ((activeElement as unknown) === first || (activeElement as unknown) === dialog)) {
    event.preventDefault()
    last.focus()
    return true
  }

  if (!event.shiftKey && (activeElement as unknown) === last) {
    event.preventDefault()
    first.focus()
    return true
  }

  return false
}

export function keepFocusInDialog<TNode = Node | null>(
  dialog: DialogLike<TNode> | null,
  target: TNode,
  fallback: (FocusableLike & TNode) | null,
): boolean {
  if (!dialog) return false
  if ((target as unknown) === dialog || dialog.contains(target)) return false
  if (isFocusable(fallback) && dialog.contains(fallback)) {
    fallback.focus()
    return true
  }
  const items = getFocusableElements(dialog)
  if (items.length) {
    items[0].focus()
  } else {
    dialog.focus()
  }
  return true
}

export function restoreFocusTarget(target: FocusableLike | null | undefined): boolean {
  if (!target || typeof target.focus !== 'function') return false
  if (target.isConnected === false) return false
  if (target.disabled) return false
  target.focus()
  return true
}
