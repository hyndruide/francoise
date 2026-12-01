/**
 * Small formatting and DOM helpers.
 */

import { el } from './state.js';

export function formatTokens(n) {
  if (n === undefined || n === null) return '0';
  const num = Number(n);
  if (isNaN(num)) return '0';
  if (num >= 1000000) return (num / 1000000).toFixed(2).replace(/\.00$/, '') + 'M';
  if (num >= 1000) return (num / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
  return num.toLocaleString();
}

export async function copyToClipboard(text) {
  if (!text) return false;

  // 1. Synchronous execCommand copy while transient user activation is fresh.
  // Critical inside Home Assistant Ingress iframes where navigator.clipboard
  // is blocked by iframe Permissions Policy without 'allow="clipboard-write"'.
  try {
    const textArea = document.createElement('textarea');
    textArea.value = text;
    // Do NOT set readonly or disabled, otherwise iOS Safari refuses to select()!
    // Keep textarea in viewport at top-left with minimal size & opacity so layout engine allows focus & selection.
    textArea.setAttribute('tabindex', '-1');
    textArea.setAttribute('aria-hidden', 'true');
    textArea.style.position = 'fixed';
    textArea.style.top = '0';
    textArea.style.left = '0';
    textArea.style.width = '2em';
    textArea.style.height = '2em';
    textArea.style.padding = '0';
    textArea.style.border = 'none';
    textArea.style.outline = 'none';
    textArea.style.boxShadow = 'none';
    textArea.style.background = 'transparent';
    textArea.style.color = 'transparent';
    textArea.style.opacity = '0.01';
    textArea.style.pointerEvents = 'none';
    textArea.style.zIndex = '-9999';

    document.body.appendChild(textArea);

    // Focus and select range for iOS WebKit & desktop browsers
    textArea.focus({ preventScroll: true });
    textArea.select();
    textArea.setSelectionRange(0, text.length);

    const successful = document.execCommand('copy');
    document.body.removeChild(textArea);

    if (successful) {
      return true;
    }
  } catch (e) {
    console.debug('Synchronous execCommand copy failed, trying fallbacks:', e);
  }

  // 2. Modern Clipboard API fallback (works on top-level pages or iframes with clipboard-write permission)
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (err) {
      console.warn('navigator.clipboard fallback failed:', err);
    }
  }

  // 3. Selection API fallback for iOS Safari edge-cases
  try {
    const span = document.createElement('span');
    span.textContent = text;
    span.style.whiteSpace = 'pre';
    span.style.position = 'fixed';
    span.style.top = '0';
    span.style.left = '0';
    span.style.opacity = '0.01';
    span.style.pointerEvents = 'none';
    document.body.appendChild(span);

    const range = document.createRange();
    range.selectNodeContents(span);
    const sel = window.getSelection();
    if (sel) {
      sel.removeAllRanges();
      sel.addRange(range);
      const successful = document.execCommand('copy');
      sel.removeAllRanges();
      document.body.removeChild(span);
      if (successful) return true;
    } else {
      document.body.removeChild(span);
    }
  } catch (e) {
    console.debug('Selection API fallback failed:', e);
  }

  return false;
}

export function scrollToBottom() {
  setTimeout(() => {
    el.chatScroll.scrollTop = el.chatScroll.scrollHeight;
  }, 50);
}

// ==========================================================================
// Helpers
// ==========================================================================
export function escapeHtml(str) {
  if (!str) return '';
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#039;');
}

export function formatTime(timestamp) {
  try {
    const date = new Date(timestamp * 1000);
    return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  } catch (e) {
    return '';
  }
}
