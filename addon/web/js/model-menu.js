/**
 * Quick model menu in the chat input: switch the active provider's model in two clicks.
 * The choice is saved like the one made in Settings → Fournisseur IA & Modèle.
 */

import { apiCall } from './api.js';
import { escapeHtml } from './utils.js';
import { openSettings } from './settings.js';
import { el, state } from './state.js';
import { updateModelBadges } from './status.js';

function activeProvider() {
  return (state.providersList || []).find((p) => p.id === state.activeProviderId) || null;
}

// Models of the active provider fetched by the menu itself (GET /api/models), used
// while the full provider list (slow: it queries every provider) is not loaded yet.
let fetchedModels = null;
let fetchedProvider = null;
let fetching = null;

function availableModels(prov) {
  if (prov?.models?.length) return prov.models;
  if (fetchedProvider === state.activeProviderId && fetchedModels?.length) return fetchedModels;
  return null;
}

function fetchActiveModels() {
  if (!fetching) {
    fetching = apiCall('/api/models')
      .then((res) => {
        if (res && Array.isArray(res.models)) {
          fetchedModels = res.models;
          fetchedProvider = res.provider || state.activeProviderId;
          // Full provider list not loaded yet: the server says which one is active.
          if (res.provider && !activeProvider()) state.activeProviderId = res.provider;
        }
      })
      .catch((err) => console.debug('Failed loading models:', err))
      .finally(() => {
        fetching = null;
        if (!el.modelMenuPopup.hidden) renderMenu();
        updateModelMenuButton();
      });
  }
  return fetching;
}

function currentModelId(prov) {
  const chosen = state.settings.model || 'default';
  if (chosen !== 'default') return chosen;
  return prov?.config?.default_model || 'default';
}

function modelName(prov, id) {
  const m = (availableModels(prov) || []).find((x) => x.id === id);
  if (m) return m.name;
  return id === 'default' ? 'Par défaut' : String(id).split('/').pop();
}

/** Short label of the button: the model's name, shortened. */
export function updateModelMenuButton() {
  if (!el.modelMenuLabel) return;
  const prov = activeProvider();
  const name = modelName(prov, currentModelId(prov));
  el.modelMenuLabel.textContent = name.length > 22 ? `${name.slice(0, 21)}…` : name;
  el.btnModelMenu.title = `Modèle : ${name}${prov ? ` (${prov.name})` : ''} — cliquer pour changer`;
}

function renderMenu() {
  const prov = activeProvider();
  const current = currentModelId(prov);
  const loaded = availableModels(prov);
  const models = loaded || [{ id: 'default', name: 'Par défaut' }];
  let items = models.map((m) => {
    const selected = m.id === current;
    return `<button type="button" class="model-menu-item${selected ? ' selected' : ''}" role="menuitemradio"
      aria-checked="${selected}" data-model="${escapeHtml(m.id)}">
      <span class="model-menu-check">${selected ? '✓' : ''}</span>
      <span class="model-menu-name">${escapeHtml(m.name || m.id)}</span>
    </button>`;
  }).join('');
  if (!loaded) {
    items += fetching
      ? '<div class="model-menu-note">Chargement des modèles…</div>'
      : '<div class="model-menu-note">Liste des modèles indisponible pour le moment.</div>';
  }
  el.modelMenuPopup.innerHTML = `
    <div class="model-menu-header">${escapeHtml(prov ? prov.name : 'Fournisseur IA')}</div>
    <div class="model-menu-list">${items}</div>
    <button type="button" class="model-menu-item model-menu-settings" data-action="settings">⚙️ Autres fournisseurs et réglages…</button>`;
}

function openMenu() {
  if (!availableModels(activeProvider())) fetchActiveModels();
  renderMenu();
  el.modelMenuPopup.hidden = false;
  el.btnModelMenu.setAttribute('aria-expanded', 'true');
  const selected = el.modelMenuPopup.querySelector('.model-menu-item.selected') || el.modelMenuPopup.querySelector('.model-menu-item');
  if (selected) {
    selected.scrollIntoView({ block: 'nearest' });
    selected.focus();
  }
}

function closeMenu() {
  if (el.modelMenuPopup.hidden) return;
  el.modelMenuPopup.hidden = true;
  el.btnModelMenu.setAttribute('aria-expanded', 'false');
}

async function chooseModel(modelId) {
  closeMenu();
  if (!modelId || modelId === state.settings.model) return;
  state.settings.model = modelId;
  localStorage.setItem('chassitant_model', modelId);
  if (el.selectModel) {
    if (![...el.selectModel.options].some((o) => o.value === modelId)) {
      el.selectModel.insertAdjacentHTML('beforeend', `<option value="${escapeHtml(modelId)}">${escapeHtml(modelId)}</option>`);
    }
    el.selectModel.value = modelId;
  }
  updateModelBadges();
  updateModelMenuButton();
  try {
    // Same two saves as the Settings modal: the provider's model, and the app settings.
    await apiCall('/api/providers/config', {
      method: 'POST',
      body: JSON.stringify({ provider: state.activeProviderId, config: { model: modelId } }),
    });
    const prov = activeProvider();
    if (prov?.config) prov.config.default_model = modelId;
    await apiCall('/api/settings', {
      method: 'POST',
      body: JSON.stringify({
        pre_prompt: state.settings.prePrompt,
        personality: state.settings.personality,
        model: modelId,
        effort: state.settings.effort,
        mcp_mode: state.settings.mcpMode,
      }),
    });
  } catch (err) {
    console.debug('Failed to save the model:', err);
  }
}

export function initModelMenu() {
  if (!el.btnModelMenu || !el.modelMenuPopup) return;
  el.btnModelMenu.addEventListener('click', (e) => {
    e.stopPropagation();
    if (el.modelMenuPopup.hidden) openMenu();
    else closeMenu();
  });
  el.modelMenuPopup.addEventListener('click', (e) => {
    e.stopPropagation();
    const item = e.target.closest('.model-menu-item');
    if (!item) return;
    if (item.dataset.action === 'settings') {
      closeMenu();
      openSettings('tab-model');
      return;
    }
    chooseModel(item.dataset.model);
  });
  el.modelMenuPopup.addEventListener('keydown', (e) => {
    const items = [...el.modelMenuPopup.querySelectorAll('.model-menu-item')];
    const i = items.indexOf(document.activeElement);
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const next = items[(i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length];
      if (next) next.focus();
    } else if (e.key === 'Escape') {
      closeMenu();
      el.btnModelMenu.focus();
    }
  });
  document.addEventListener('click', closeMenu);
  // Providers loaded or settings saved elsewhere: refresh the button's label.
  document.addEventListener('chassitant:model-changed', updateModelMenuButton);
  updateModelMenuButton();
}
