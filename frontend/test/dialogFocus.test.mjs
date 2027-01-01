import assert from 'node:assert/strict'
import test from 'node:test'

import {
  handleDialogKeydown,
  keepFocusInDialog,
  restoreFocusTarget,
} from '../src/dialogFocus.ts'

function makeFocusable(name, overrides = {}) {
  let focused = 0
  return {
    name,
    disabled: false,
    isConnected: true,
    hidden: false,
    offsetParent: {},
    get focusedCount() { return focused },
    focus() { focused += 1 },
    getAttribute: () => null,
    ...overrides,
  }
}

function makeDialog(items) {
  let dialogFocused = 0
  return {
    name: 'dialog',
    get focusedCount() { return dialogFocused },
    focus() { dialogFocused += 1 },
    contains: node => items.includes(node),
    querySelectorAll: () => items,
  }
}

function makeEvent(key, shiftKey = false) {
  let prevented = false
  let stopped = false
  return {
    key,
    shiftKey,
    get prevented() { return prevented },
    get stopped() { return stopped },
    preventDefault() { prevented = true },
    stopPropagation() { stopped = true },
  }
}

test('Shift+Tab 从首项循环至末项，Tab 从末项循环至首项，不逃出弹窗', () => {
  const closeBtn = makeFocusable('close')
  const textarea = makeFocusable('textarea')
  const submitBtn = makeFocusable('submit')
  const dialog = makeDialog([closeBtn, textarea, submitBtn])

  const e1 = makeEvent('Tab', true)
  assert.equal(handleDialogKeydown({
    event: e1, dialog, activeElement: closeBtn, submitting: false, onClose: () => {},
  }), true)
  assert.equal(e1.prevented, true)
  assert.equal(submitBtn.focusedCount, 1)

  const e2 = makeEvent('Tab', false)
  assert.equal(handleDialogKeydown({
    event: e2, dialog, activeElement: submitBtn, submitting: false, onClose: () => {},
  }), true)
  assert.equal(e2.prevented, true)
  assert.equal(closeBtn.focusedCount, 1)

  // 中间元素正常流转不拦截
  const e3 = makeEvent('Tab', false)
  assert.equal(handleDialogKeydown({
    event: e3, dialog, activeElement: textarea, submitting: false, onClose: () => {},
  }), false)
  assert.equal(e3.prevented, false)
})

test('焦点脱框到背景页面时，Tab 拉回弹窗且 Escape 仍可关闭弹窗', () => {
  const closeBtn = makeFocusable('close')
  const submitBtn = makeFocusable('submit')
  const backgroundBtn = makeFocusable('bg')
  const dialog = makeDialog([closeBtn, submitBtn])
  let closed = 0

  const eShift = makeEvent('Tab', true)
  assert.equal(handleDialogKeydown({
    event: eShift, dialog, activeElement: backgroundBtn, submitting: false, onClose: () => { closed += 1 },
  }), true)
  assert.equal(eShift.prevented, true)
  assert.equal(submitBtn.focusedCount, 1)

  const eEsc = makeEvent('Escape')
  assert.equal(handleDialogKeydown({
    event: eEsc, dialog, activeElement: backgroundBtn, submitting: false, onClose: () => { closed += 1 },
  }), true)
  assert.equal(eEsc.prevented, true)
  assert.equal(eEsc.stopped, true)
  assert.equal(closed, 1)
})

test('提交中全部控件禁用时 Tab 锁在 dialog 上且 Escape 不关闭', () => {
  const disabledBtn = makeFocusable('submit', { disabled: true })
  const dialog = makeDialog([disabledBtn])
  let closed = 0

  const eTab = makeEvent('Tab', true)
  assert.equal(handleDialogKeydown({
    event: eTab, dialog, activeElement: dialog, submitting: true, onClose: () => { closed += 1 },
  }), true)
  assert.equal(eTab.prevented, true)
  assert.equal(dialog.focusedCount, 1)

  const eEsc = makeEvent('Escape')
  assert.equal(handleDialogKeydown({
    event: eEsc, dialog, activeElement: dialog, submitting: true, onClose: () => { closed += 1 },
  }), true)
  assert.equal(eEsc.prevented, true)
  assert.equal(eEsc.stopped, true)
  assert.equal(closed, 0)
})

test('keepFocusInDialog 将落到弹窗外部的焦点拉回 fallback 或 dialog', () => {
  const textarea = makeFocusable('textarea')
  const submitBtn = makeFocusable('submit')
  const backgroundBtn = makeFocusable('bg')
  const dialog = makeDialog([textarea, submitBtn])

  assert.equal(keepFocusInDialog(dialog, textarea, textarea), false)
  assert.equal(keepFocusInDialog(dialog, backgroundBtn, textarea), true)
  assert.equal(textarea.focusedCount, 1)

  textarea.disabled = true
  assert.equal(keepFocusInDialog(dialog, backgroundBtn, textarea), true)
  assert.equal(submitBtn.focusedCount, 1)
})

test('restoreFocusTarget 仅在原元素仍连接且未禁用时恢复焦点', () => {
  const trigger = makeFocusable('trigger')
  assert.equal(restoreFocusTarget(trigger), true)
  assert.equal(trigger.focusedCount, 1)

  const detached = makeFocusable('detached', { isConnected: false })
  assert.equal(restoreFocusTarget(detached), false)
  assert.equal(detached.focusedCount, 0)

  const disabled = makeFocusable('disabled', { disabled: true })
  assert.equal(restoreFocusTarget(disabled), false)
  assert.equal(disabled.focusedCount, 0)

  assert.equal(restoreFocusTarget(null), false)
})
