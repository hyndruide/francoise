/**
 * Photos and files attached to the next message: picker, paste, drag & drop,
 * previews, in-browser resizing of photos, the full-size viewer for images in
 * the chat, and download links for files.
 */

import { INGRESS_PREFIX } from './api.js';
import { el, state } from './state.js';
import { escapeHtml } from './utils.js';

const MAX_IMAGES = 4;
const MAX_SIDE = 1600; // px: plenty for a model, keeps uploads small
const JPEG_QUALITY = 0.85;
// Same limits as the bridge (bridge/attachments.py).
const MAX_FILES = 4;
const MAX_FILE_BYTES = 15 * 1024 * 1024;
const MAX_FILES_TOTAL_BYTES = 25 * 1024 * 1024;
// Photos the browser can draw (and so resize); other images are sent as files.
const RESIZABLE = /^image\/(jpeg|png|webp|gif|bmp|avif)$/;

// Data URLs of the photos waiting to be sent with the next message.
let pending = [];
// Other files waiting to be sent: {name, size, data}.
let pendingFiles = [];
let loadingCount = 0;

export function hasPendingImages() {
  return pending.length > 0;
}

export function hasPendingFiles() {
  return pendingFiles.length > 0;
}

/** Return the pending files ({name, data} for the API, plus size) and clear the tray. */
export function takePendingFiles() {
  const files = pendingFiles;
  pendingFiles = [];
  renderPreviews();
  return files;
}

export function formatSize(bytes) {
  if (!Number.isFinite(bytes)) return '';
  if (bytes < 1024) return `${bytes} o`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} Ko`;
  return `${(bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} Mo`;
}

function fileIcon(name) {
  const ext = String(name || '').split('.').pop().toLowerCase();
  if (ext === 'pdf') return '📕';
  if (['xls', 'xlsx', 'ods', 'csv', 'tsv'].includes(ext)) return '📊';
  if (['doc', 'docx', 'odt', 'txt', 'md', 'rtf'].includes(ext)) return '📝';
  if (['ppt', 'pptx', 'odp'].includes(ext)) return '📽️';
  if (['zip', '7z', 'rar', 'gz', 'tar'].includes(ext)) return '🗜️';
  if (['json', 'yaml', 'yml', 'xml', 'py', 'js', 'sh', 'log', 'ini', 'conf'].includes(ext)) return '🧾';
  return '📄';
}

function readAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error('lecture impossible'));
    reader.readAsDataURL(file);
  });
}

async function addOtherFiles(files) {
  const room = MAX_FILES - pendingFiles.length;
  if (room <= 0) {
    alert(`${MAX_FILES} fichiers maximum par message.`);
    return;
  }
  if (files.length > room) {
    alert(`${MAX_FILES} fichiers maximum par message : seuls les ${room} premiers sont ajoutés.`);
  }
  for (const file of files.slice(0, room)) {
    if (file.size > MAX_FILE_BYTES) {
      alert(`« ${file.name} » est trop lourd (maximum ${MAX_FILE_BYTES / (1024 * 1024)} Mo par fichier).`);
      continue;
    }
    const total = pendingFiles.reduce((sum, f) => sum + f.size, 0) + file.size;
    if (total > MAX_FILES_TOTAL_BYTES) {
      alert(`« ${file.name} » dépasse la limite de ${MAX_FILES_TOTAL_BYTES / (1024 * 1024)} Mo de fichiers par message.`);
      continue;
    }
    loadingCount += 1;
    renderPreviews();
    try {
      let data = await readAsDataUrl(file);
      if (data === 'data:') data = 'data:application/octet-stream;base64,'; // empty file
      pendingFiles.push({ name: file.name || 'fichier', size: file.size, data });
    } catch (err) {
      alert(`Impossible de lire « ${file.name} » : ${err.message}.`);
    } finally {
      loadingCount -= 1;
      renderPreviews();
    }
  }
}

/** Add dropped, pasted or picked files: photos are resized, everything else is sent as is. */
export async function addFiles(fileList) {
  const all = Array.from(fileList || []).filter(Boolean);
  const photos = all.filter((f) => RESIZABLE.test(f.type || ''));
  const others = all.filter((f) => !RESIZABLE.test(f.type || ''));
  const unreadable = await addImageFiles(photos);
  await addOtherFiles(others.concat(unreadable));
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

/** Resize and queue photos; return those the browser could not decode (sent as files instead). */
export async function addImageFiles(fileList) {
  const files = Array.from(fileList || []).filter((f) => f && f.type && f.type.startsWith('image/'));
  const unreadable = [];
  if (files.length === 0) return unreadable;
  const room = MAX_IMAGES - pending.length - loadingCount;
  if (room <= 0) {
    alert(`${MAX_IMAGES} photos maximum par message.`);
    return unreadable;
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
      unreadable.push(file); // e.g. a format this browser cannot draw: send the file itself
    } finally {
      loadingCount -= 1;
      renderPreviews();
    }
  }
  return unreadable;
}

function renderPreviews() {
  const box = el.attachmentPreviews;
  if (!box) return;
  if (pending.length === 0 && pendingFiles.length === 0 && loadingCount === 0) {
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
  pendingFiles.forEach((f, i) => {
    thumbs.push(`
    <div class="attachment-file" title="${escapeHtml(f.name)}">
      <span class="attachment-file-icon">${fileIcon(f.name)}</span>
      <span class="attachment-file-name">${escapeHtml(f.name)}</span>
      <span class="attachment-file-size">${formatSize(f.size)}</span>
      <button type="button" class="attachment-remove" data-file-index="${i}" title="Retirer le fichier" aria-label="Retirer le fichier">✕</button>
    </div>`);
  });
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

/** File chips for a message: stored files (download links) or local ones (just sent). */
export function renderMessageFilesHtml(msg) {
  const stored = Array.isArray(msg.files) && msg.files.length && state.activeConvId;
  const files = Array.isArray(msg.localFiles) && msg.localFiles.length ? msg.localFiles : stored ? msg.files : [];
  if (!files.length) return '';
  return `<div class="message-files">${files
    .map((f) => {
      const label = `<span class="attachment-file-icon">${fileIcon(f.name)}</span>
        <span class="attachment-file-name">${escapeHtml(f.name)}</span>
        <span class="attachment-file-size">${formatSize(f.size)}</span>`;
      if (!f.id) return `<span class="message-file">${label}</span>`;
      const href = `${INGRESS_PREFIX}api/conversations/${encodeURIComponent(state.activeConvId)}/files/${encodeURIComponent(f.id)}`;
      return `<a class="message-file" href="${escapeHtml(href)}" download="${escapeHtml(f.name)}" title="Télécharger ${escapeHtml(f.name)}">${label}</a>`;
    })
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
      await addFiles(el.inputAttach.files);
      el.inputAttach.value = '';
      el.promptInput.focus();
    });
  }

  if (el.attachmentPreviews) {
    el.attachmentPreviews.addEventListener('click', (e) => {
      const btn = e.target.closest('.attachment-remove');
      if (!btn) return;
      if (btn.dataset.fileIndex !== undefined) {
        pendingFiles.splice(Number(btn.dataset.fileIndex), 1);
      } else {
        pending.splice(Number(btn.dataset.index), 1);
      }
      renderPreviews();
    });
  }

  // Paste a screenshot or a copied file straight into the message box.
  el.promptInput.addEventListener('paste', (e) => {
    const files = Array.from(e.clipboardData?.items || [])
      .filter((item) => item.kind === 'file')
      .map((item) => item.getAsFile())
      .filter(Boolean);
    if (files.length) {
      e.preventDefault();
      addFiles(files);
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
        addFiles(e.dataTransfer.files);
      }
    });
  }

  // Full-size viewer for photos in the conversation.
  el.messagesList.addEventListener('click', (e) => {
    const img = e.target.closest('.message-images img');
    if (img) openLightbox(img.src);
  });
}
