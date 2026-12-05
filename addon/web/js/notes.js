/**
 * Settings tab "Mémoire": the house notes (HA_NOTES.md) the assistant keeps
 * across conversations, and the document library (manuals, datasheets).
 */

import { apiCall } from './api.js';
import { escapeHtml } from './utils.js';

let maxChars = 6000;
let savedText = '';

const $ = (id) => document.getElementById(id);

function updateCounter() {
  const input = $('input-notes');
  const counter = $('notes-counter');
  if (!input || !counter) return;
  const n = input.value.trim().length;
  counter.textContent = `${n} / ${maxChars} caractères`;
  counter.classList.toggle('notes-over', n > maxChars);
  const button = $('btn-save-notes');
  if (button) button.disabled = n > maxChars || input.value.trim() === savedText;
}

function setFeedback(text, kind = '') {
  const feedback = $('notes-feedback');
  if (!feedback) return;
  feedback.textContent = text;
  feedback.className = `form-help${kind ? ` notes-${kind}` : ''}`;
}

export async function loadNotes() {
  loadDocs();
  const input = $('input-notes');
  if (!input) return;
  // Keep unsaved edits when the tab is reopened.
  if (input.value.trim() !== savedText) return;
  const before = input.value;
  try {
    const data = await apiCall('/api/notes');
    maxChars = data.max_chars || maxChars;
    // Typed while loading: keep the typing, it will be saved over the file.
    if (input.value !== before) return;
    savedText = (data.notes || '').trim();
    input.value = savedText;
    setFeedback('');
  } catch (err) {
    setFeedback(`Lecture impossible : ${err.message}`, 'error');
  }
  updateCounter();
}

/** Save the notes if they were edited; returns false on error. */
export async function saveNotesIfChanged() {
  const input = $('input-notes');
  if (!input || input.value.trim() === savedText) return true;
  try {
    const data = await apiCall('/api/notes', {
      method: 'POST',
      body: JSON.stringify({ notes: input.value }),
    });
    savedText = (data.notes || '').trim();
    input.value = savedText;
    setFeedback('Notes enregistrées.', 'ok');
    updateCounter();
    return true;
  } catch (err) {
    setFeedback(`Non enregistré : ${err.message}`, 'error');
    return false;
  }
}

function setDocsFeedback(text, kind = '') {
  const feedback = $('docs-feedback');
  if (!feedback) return;
  feedback.textContent = text;
  feedback.className = `form-help${kind ? ` notes-${kind}` : ''}`;
}

function renderDocs(documents) {
  const list = $('docs-list');
  if (!list) return;
  if (!documents.length) {
    list.innerHTML = '<div class="form-help docs-empty">Aucun document pour l\'instant.</div>';
    return;
  }
  list.innerHTML = documents.map((d) => {
    const source = /^https?:\/\//.test(d.source || '')
      ? `<a href="${escapeHtml(d.source)}" target="_blank" rel="noopener">source</a>`
      : escapeHtml(d.source || '');
    return `<div class="docs-item" data-id="${escapeHtml(d.id)}">
      <div class="docs-item-main">
        <strong>${escapeHtml(d.title || '')}</strong>
        <span class="form-help">${d.device ? `${escapeHtml(d.device)} · ` : ''}${d.pages} p. · ${escapeHtml(d.added || '')} · ${source}</span>
      </div>
      <button class="btn-secondary docs-delete" type="button" title="Supprimer ce document">Supprimer</button>
    </div>`;
  }).join('');
}

export async function loadDocs() {
  try {
    const data = await apiCall('/api/docs');
    renderDocs(data.documents || []);
  } catch (err) {
    setDocsFeedback(`Lecture impossible : ${err.message}`, 'error');
  }
}

function readAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error('lecture du fichier impossible'));
    reader.readAsDataURL(file);
  });
}

async function addDoc() {
  const fileInput = $('input-doc-file');
  const urlInput = $('input-doc-url');
  const file = fileInput?.files?.[0];
  const url = urlInput?.value.trim();
  if (!file && !url) {
    setDocsFeedback('Choisissez un fichier ou collez un lien.', 'error');
    return;
  }
  const body = { title: $('input-doc-title')?.value.trim() || '', device: $('input-doc-device')?.value.trim() || '' };
  const button = $('btn-add-doc');
  if (button) button.disabled = true;
  setDocsFeedback(url && !file ? 'Téléchargement et lecture du document…' : 'Lecture du document…');
  try {
    if (file) body.file = { name: file.name, data: await readAsDataUrl(file) };
    else body.url = url;
    const doc = await apiCall('/api/docs', { method: 'POST', body: JSON.stringify(body) });
    setDocsFeedback(`« ${doc.title} » ajouté (${doc.pages} p.).`, 'ok');
    ['input-doc-file', 'input-doc-url', 'input-doc-title', 'input-doc-device'].forEach((id) => {
      if ($(id)) $(id).value = '';
    });
    await loadDocs();
  } catch (err) {
    setDocsFeedback(`Non ajouté : ${err.message}`, 'error');
  } finally {
    if (button) button.disabled = false;
  }
}

async function deleteDoc(id, title) {
  if (!window.confirm(`Supprimer « ${title} » de la bibliothèque ?`)) return;
  try {
    await apiCall(`/api/docs/${encodeURIComponent(id)}`, { method: 'DELETE' });
    setDocsFeedback('Document supprimé.', 'ok');
    await loadDocs();
  } catch (err) {
    setDocsFeedback(`Suppression impossible : ${err.message}`, 'error');
  }
}

export function initNotes() {
  $('btn-add-doc')?.addEventListener('click', addDoc);
  $('docs-list')?.addEventListener('click', (e) => {
    const button = e.target.closest('.docs-delete');
    if (!button) return;
    const item = button.closest('.docs-item');
    deleteDoc(item.dataset.id, item.querySelector('strong')?.textContent || '');
  });
  const input = $('input-notes');
  if (!input) return;
  input.addEventListener('input', () => {
    setFeedback('');
    updateCounter();
  });
  $('btn-save-notes')?.addEventListener('click', saveNotesIfChanged);
  updateCounter();
}
