/**
 * Settings tab "Notes": view and edit the house notes (HA_NOTES.md) the
 * assistant keeps across conversations.
 */

import { apiCall } from './api.js';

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
  const input = $('input-notes');
  if (!input) return;
  // Keep unsaved edits when the tab is reopened.
  if (input.value.trim() !== savedText) return;
  try {
    const data = await apiCall('/api/notes');
    maxChars = data.max_chars || maxChars;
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

export function initNotes() {
  const input = $('input-notes');
  if (!input) return;
  input.addEventListener('input', () => {
    setFeedback('');
    updateCounter();
  });
  $('btn-save-notes')?.addEventListener('click', saveNotesIfChanged);
  updateCounter();
}
