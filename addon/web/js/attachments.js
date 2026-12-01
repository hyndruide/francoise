/**
 * Photos attached to the next message: picker, paste, drag & drop, previews,
 * in-browser resizing, and the full-size viewer for images in the chat.
 */

import { INGRESS_PREFIX } from './api.js';
import { el, state } from './state.js';
import { escapeHtml } from './utils.js';

const MAX_IMAGES = 4;
const MAX_SIDE = 1600; // px: plenty for a model, keeps uploads small
const JPEG_QUALITY = 0.85;

// Data URLs of the photos waiting to be sent with the next message.
let pending = [];
let loadingCount = 0;

export function hasPendingImages() {
  return pending.length > 0;
}

export function isProcessingImages() {
  return loadingCount > 0;
}

/** Return the pending photos and clear the tray. */
export function takePendingImages() {
  const images = pending;
  pending = [];
  renderPreviews();
  return images;
}

function loadImage(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      resolve(img);
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error('format illisible par le navigateur'));
    };
    img.src = url;
  });
}

/** Downscale to MAX_SIDE and re-encode as JPEG (also strips EXIF/GPS data). */
async function resizeToDataUrl(file) {
  const img = await loadImage(file);
  const scale = Math.min(1, MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight));
  const width = Math.max(1, Math.round(img.naturalWidth * scale));
  const height = Math.max(1, Math.round(img.naturalHeight * scale));
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#ffffff'; // transparent PNGs would turn black in JPEG
  ctx.fillRect(0, 0, width, height);
  ctx.drawImage(img, 0, 0, width, height);
  return canvas.toDataURL('image/jpeg', JPEG_QUALITY);
}

export async function addImageFiles(fileList) {
  const files = Array.from(fileList || []).filter((f) => f && f.type && f.type.startsWith('image/'));
  if (files.length === 0) return;
  const room = MAX_IMAGES - pending.length - loadingCount;
  if (room <= 0) {
    alert(`${MAX_IMAGES} photos maximum par message.`);
    return;
  }
  if (files.length > room) {
    alert(`${MAX_IMAGES} photos maximum par message : seules les ${room} premières sont ajoutées.`);
  }
  for (const file of files.slice(0, room)) {
    loadingCount += 1;
    renderPreviews();
    try {
      pending.push(await resizeToDataUrl(file));
    } catch (err) {
      alert(`Impossible de lire « ${file.name} » : ${err.message}.`);
    } finally {
      loadingCount -= 1;
      renderPreviews();
    }
  }
}

function renderPreviews() {
  const box = el.attachmentPreviews;
  if (!box) return;
  if (pending.length === 0 && loadingCount === 0) {
    box.style.display = 'none';
    box.innerHTML = '';
    return;
  }
  box.style.display = 'flex';
  const thumbs = pending.map((src, i) => `
    <div class="attachment-preview">
      <img src="${src}" alt="Photo jointe ${i + 1}">
      <button type="button" class="attachment-remove" data-index="${i}" title="Retirer la photo" aria-label="Retirer la photo">✕</button>
    </div>
  `);
  for (let i = 0; i < loadingCount; i++) {
    thumbs.push('<div class="attachment-preview loading">…</div>');
  }
  box.innerHTML = thumbs.join('');
}

/** <img> tags for a message: stored images (server) or local previews (just sent). */
export function renderMessageImagesHtml(msg) {
  let sources = [];
  if (Array.isArray(msg.localImages) && msg.localImages.length) {
    sources = msg.localImages;
  } else if (Array.isArray(msg.images) && msg.images.length && state.activeConvId) {
    sources = msg.images.map(
      (ref) => `${INGRESS_PREFIX}api/conversations/${encodeURIComponent(state.activeConvId)}/images/${encodeURIComponent(ref.id)}`
    );
  }
  if (sources.length === 0) return '';
  return `<div class="message-images">${sources
    .map((src) => `<img src="${escapeHtml(src)}" alt="Photo envoyée" loading="lazy">`)
    .join('')}</div>`;
}

function openLightbox(src) {
  const overlay = document.createElement('div');
  overlay.className = 'image-lightbox';
  overlay.innerHTML = `<img src="${escapeHtml(src)}" alt="Photo">`;
  const close = () => {
    overlay.remove();
    document.removeEventListener('keydown', onKey);
  };
  const onKey = (e) => {
    if (e.key === 'Escape') close();
  };
  overlay.addEventListener('click', close);
  document.addEventListener('keydown', onKey);
  document.body.appendChild(overlay);
}

export function initAttachments() {
  if (el.btnAttach && el.inputAttach) {
    el.btnAttach.addEventListener('click', () => el.inputAttach.click());
    el.inputAttach.addEventListener('change', async () => {
      await addImageFiles(el.inputAttach.files);
      el.inputAttach.value = '';
      el.promptInput.focus();
    });
  }

  if (el.attachmentPreviews) {
    el.attachmentPreviews.addEventListener('click', (e) => {
      const btn = e.target.closest('.attachment-remove');
      if (!btn) return;
      pending.splice(Number(btn.dataset.index), 1);
      renderPreviews();
    });
  }

  // Paste a screenshot straight into the message box.
  el.promptInput.addEventListener('paste', (e) => {
    const files = Array.from(e.clipboardData?.items || [])
      .filter((item) => item.kind === 'file' && item.type.startsWith('image/'))
      .map((item) => item.getAsFile())
      .filter(Boolean);
    if (files.length) {
      e.preventDefault();
      addImageFiles(files);
    }
  });

  // Drag & drop onto the input box.
  const dropZone = el.promptInput.closest('.chat-input-box');
  if (dropZone) {
    dropZone.addEventListener('dragover', (e) => {
      if (Array.from(e.dataTransfer?.types || []).includes('Files')) {
        e.preventDefault();
        dropZone.classList.add('drag-over');
      }
    });
    dropZone.addEventListener('dragleave', () => dropZone.classList.remove('drag-over'));
    dropZone.addEventListener('drop', (e) => {
      dropZone.classList.remove('drag-over');
      if (e.dataTransfer?.files?.length) {
        e.preventDefault();
        addImageFiles(e.dataTransfer.files);
      }
    });
  }

  // Full-size viewer for photos in the conversation.
  el.messagesList.addEventListener('click', (e) => {
    const img = e.target.closest('.message-images img');
    if (img) openLightbox(img.src);
  });
}
