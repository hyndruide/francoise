/**
 * Settings modal: providers, models, personality, auth status, MCP.
 */

import { apiCall } from './api.js';
import { loadInventory, renderInventoryTable, rescanInventory } from './inventory.js';
import { initNotes, loadNotes, saveNotesIfChanged } from './notes.js';
import { PERSONALITIES } from './personalities.js';
import { loadProviderQuotas, loadRtkStatus } from './quota.js';
import { el, state } from './state.js';
import { handleConnectMcp, loadMcpServers, refreshAuthStatus, updateModelBadges } from './status.js';
import { escapeHtml } from './utils.js';

// ==========================================================================
// Settings, Auth & MCP Modal
// ==========================================================================
export function updatePersonalityPreview(personalityId) {
  if (!el.personalityPreview) return;
  if (personalityId === 'none') {
    el.personalityPreview.style.display = 'none';
    return;
  }
  if (personalityId === 'custom') {
    el.personalityPreview.style.display = 'flex';
    if (el.personalityPreviewIcon) el.personalityPreviewIcon.textContent = '✍️';
    if (el.personalityPreviewTitle) el.personalityPreviewTitle.textContent = 'Personnalisé (Saisie libre)';
    if (el.personalityPreviewQuote) el.personalityPreviewQuote.textContent = 'Consignes sur-mesure rédigées manuellement.';
    return;
  }
  const profile = PERSONALITIES[personalityId];
  if (profile) {
    el.personalityPreview.style.display = 'flex';
    if (el.personalityPreviewIcon) el.personalityPreviewIcon.textContent = profile.icon;
    if (el.personalityPreviewTitle) el.personalityPreviewTitle.textContent = `${profile.name} — ${profile.archetype}`;
    if (el.personalityPreviewQuote) el.personalityPreviewQuote.textContent = profile.quote;
  } else {
    el.personalityPreview.style.display = 'none';
  }
}

export function detectPersonality(text) {
  if (!text || !text.trim()) return 'none';
  const trimmed = text.trim();
  for (const [id, p] of Object.entries(PERSONALITIES)) {
    if (id !== 'none' && p.prompt && p.prompt.trim() === trimmed) {
      return id;
    }
  }
  return 'custom';
}

export function initSettingsModal() {
  el.btnOpenSettings.addEventListener('click', () => openSettings());
  el.btnOpenSettingsDrawer.addEventListener('click', () => openSettings());
  if (el.btnOpenAuth) {
    el.btnOpenAuth.addEventListener('click', () => openSettings('tab-auth'));
  }
  if (el.btnTopbarMcp) {
    el.btnTopbarMcp.addEventListener('click', () => openSettings('tab-mcp'));
  }
  if (el.btnDrawerMcp) {
    el.btnDrawerMcp.addEventListener('click', () => openSettings('tab-mcp'));
  }
  if (el.btnOpenInventoryDrawer) {
    el.btnOpenInventoryDrawer.addEventListener('click', () => openSettings('tab-inventory'));
  }
  if (el.btnRescanInventory) {
    el.btnRescanInventory.addEventListener('click', rescanInventory);
  }
  if (el.inventorySearch) {
    el.inventorySearch.addEventListener('input', () => {
      renderInventoryTable(el.inventorySearch.value.trim().toLowerCase());
    });
  }
  initNotes();
  el.btnCloseModal.addEventListener('click', closeSettings);
  el.settingsModal.addEventListener('click', (e) => {
    if (e.target === el.settingsModal) closeSettings();
  });

  // Tab buttons
  const tabs = el.settingsModal.querySelectorAll('.modal-tab');
  tabs.forEach((tab) => {
    tab.addEventListener('click', () => {
      tabs.forEach((t) => t.classList.remove('active'));
      el.settingsModal.querySelectorAll('.tab-pane').forEach((p) => p.classList.remove('active'));

      tab.classList.add('active');
      const targetId = tab.dataset.tab;
      const pane = document.getElementById(targetId);
      if (pane) pane.classList.add('active');
      if (targetId === 'tab-inventory') {
        loadInventory();
      }
      if (targetId === 'tab-notes') {
        loadNotes();
      }
    });
  });

  // Provider Selector change
  if (el.selectProvider) {
    el.selectProvider.addEventListener('change', () => {
      const chosen = el.selectProvider.value;
      updateProviderUiVisibility(chosen);
      renderProviderModels(chosen);
    });
  }

  // Personality Selector change
  if (el.selectPersonality) {
    el.selectPersonality.addEventListener('change', () => {
      const chosenId = el.selectPersonality.value;
      state.settings.personality = chosenId;
      if (chosenId === 'none') {
        if (el.inputPrePrompt) el.inputPrePrompt.value = '';
        state.settings.prePrompt = '';
      } else if (chosenId === 'custom') {
        if (el.inputPrePrompt) el.inputPrePrompt.focus();
      } else if (PERSONALITIES[chosenId]) {
        const prompt = PERSONALITIES[chosenId].prompt;
        if (el.inputPrePrompt) el.inputPrePrompt.value = prompt;
        state.settings.prePrompt = prompt;
      }
      updatePersonalityPreview(chosenId);
    });
  }

  // PrePrompt input changes -> detect personality dynamically
  if (el.inputPrePrompt) {
    el.inputPrePrompt.addEventListener('input', () => {
      const text = el.inputPrePrompt.value;
      const detected = detectPersonality(text);
      if (el.selectPersonality && el.selectPersonality.value !== detected) {
        el.selectPersonality.value = detected;
      }
      state.settings.personality = detected;
      state.settings.prePrompt = text.trim();
      updatePersonalityPreview(detected);
    });
  }

  // Save Settings
  el.btnSaveSettings.addEventListener('click', async () => {
    // Edited notes are saved too; on error the modal stays open with the message.
    if (!(await saveNotesIfChanged())) return;
    // Save active provider & specific configs
    if (el.selectProvider) {
      const chosenProvider = el.selectProvider.value;
      state.activeProviderId = chosenProvider;
      try {
        await apiCall('/api/providers/select', {
          method: 'POST',
          body: JSON.stringify({ provider: chosenProvider }),
        });

        const fields = providerFields()[chosenProvider] || {};
        const configPayload = {};
        const typed = (input) => (input && input.value ? input.value.trim() : '');
        if (typed(fields.key)) configPayload.api_key = typed(fields.key);
        if (typed(fields.url)) configPayload.url = typed(fields.url);
        if (typed(fields.model)) {
          configPayload.model = typed(fields.model); // free-text model (custom endpoint)
        } else if (el.selectModel && el.selectModel.value) {
          configPayload.model = el.selectModel.value;
        }

        if (Object.keys(configPayload).length > 0) {
          await apiCall('/api/providers/config', {
            method: 'POST',
            body: JSON.stringify({ provider: chosenProvider, config: configPayload }),
          });
          // Never keep a secret in the DOM once saved; reload to refresh live model lists.
          if (fields.key) fields.key.value = '';
          await loadProviders();
          if (configPayload.model && el.selectModel) {
            if (![...el.selectModel.options].some((o) => o.value === configPayload.model)) {
              el.selectModel.insertAdjacentHTML('beforeend', `<option value="${escapeHtml(configPayload.model)}">${escapeHtml(configPayload.model)}</option>`);
            }
            el.selectModel.value = configPayload.model;
          }
        }
      } catch (err) {
        console.debug('Failed to update provider:', err);
      }
    }

    state.settings.model = el.selectModel ? el.selectModel.value : 'default';
    state.settings.effort = el.selectEffort.value;
    state.settings.timeout = parseInt(el.inputTimeout.value || '300', 10);
    if (el.selectLocalFirst) {
      state.settings.localFirst = el.selectLocalFirst.value !== 'off';
    }
    if (el.selectMcpMode) {
      state.settings.mcpMode = el.selectMcpMode.value || 'eco';
      localStorage.setItem('chassitant_mcp_mode', state.settings.mcpMode);
    }
    if (el.inputPrePrompt) {
      state.settings.prePrompt = el.inputPrePrompt.value.trim();
      localStorage.setItem('chassitant_pre_prompt', state.settings.prePrompt);
    }
    if (el.selectPersonality) {
      state.settings.personality = el.selectPersonality.value;
      localStorage.setItem('chassitant_personality', state.settings.personality);
    }
    try {
      await apiCall('/api/settings', {
        method: 'POST',
        body: JSON.stringify({
          pre_prompt: state.settings.prePrompt,
          personality: state.settings.personality,
          model: state.settings.model,
          effort: state.settings.effort,
          mcp_mode: state.settings.mcpMode,
          local_first: state.settings.localFirst,
        }),
      });
    } catch (e) {
      console.debug('Failed to sync settings to server:', e);
    }

    localStorage.setItem('chassitant_model', state.settings.model);
    localStorage.setItem('chassitant_effort', state.settings.effort);
    localStorage.setItem('chassitant_timeout', state.settings.timeout.toString());

    updateModelBadges();
    refreshAuthStatus();
    loadMcpServers();

    // Automatically reload terminal with new active provider onboarding
    if (el.terminalFrame) {
      const baseSrc = el.terminalFrame.src ? el.terminalFrame.src.split('?')[0] : 'terminal/';
      el.terminalFrame.src = 'about:blank';
      setTimeout(() => {
        el.terminalFrame.src = baseSrc + '?t=' + Date.now();
      }, 150);
    }

    closeSettings();
  });

  // Check Auth button
  el.btnCheckAuth.addEventListener('click', async () => {
    el.btnCheckAuth.disabled = true;
    el.btnCheckAuth.innerHTML = '<span>⏳</span><span>Vérification...</span>';
    await refreshAuthStatus();
    el.btnCheckAuth.disabled = false;
    el.btnCheckAuth.innerHTML = '<span>✅</span><span>Vérifier le statut de connexion</span>';
  });

  // Reload Terminal button
  if (el.btnReloadTerminal && el.terminalFrame) {
    el.btnReloadTerminal.addEventListener('click', () => {
      el.terminalFrame.src = 'terminal/?t=' + Date.now();
    });
  }

  // Connect / Reconnect MCP button
  if (el.btnConnectMcp) {
    el.btnConnectMcp.addEventListener('click', handleConnectMcp);
  }
}

/** Provider-specific settings: config box and inputs (key / url / free-text model). */
export function providerFields() {
  return {
    codex: { box: el.providerConfigCodex, key: el.inputCodexKey },
    anthropic: { box: el.providerConfigAnthropic, key: el.inputAnthropicKey },
    gemini: { box: el.providerConfigGemini, key: el.inputGeminiKey },
    groq: { box: el.providerConfigGroq, key: el.inputGroqKey },
    openrouter: { box: el.providerConfigOpenRouter, key: el.inputOpenRouterKey },
    ollama: { box: el.providerConfigOllama, url: el.inputOllamaUrl },
    custom: { box: el.providerConfigCustom, key: el.inputCustomKey, url: el.inputCustomUrl, model: el.inputCustomModel },
  };
}

export function updateProviderUiVisibility(providerId) {
  for (const [id, fields] of Object.entries(providerFields())) {
    if (fields.box) fields.box.style.display = id === providerId ? 'block' : 'none';
  }
}

export function renderProviderModels(providerId, selectedModel = null) {
  if (!el.selectModel) return;
  const prov = (state.providersList || []).find((p) => p.id === providerId);
  const models = prov?.models || [];
  if (models.length > 0) {
    el.selectModel.innerHTML = models.map((m) => `<option value="${escapeHtml(m.id)}">${escapeHtml(m.name)}</option>`).join('');
  } else {
    el.selectModel.innerHTML = '<option value="default">Par défaut (Recommandé)</option>';
  }
  if (selectedModel) {
    el.selectModel.value = selectedModel;
  }
}

export async function loadProviders() {
  try {
    const res = await apiCall('/api/providers');
    if (res && res.success && res.providers) {
      state.providersList = res.providers;
      state.activeProviderId = res.active_provider || 'agy';

      if (el.selectProvider) {
        el.selectProvider.value = state.activeProviderId;
        updateProviderUiVisibility(state.activeProviderId);
        renderProviderModels(state.activeProviderId, state.settings.model);
      }

      // The server never returns keys, only whether one is saved.
      const fieldsById = providerFields();
      for (const prov of res.providers) {
        const fields = fieldsById[prov.id];
        if (!fields) continue;
        if (fields.key && prov.config?.api_key_set && !fields.key.value) {
          fields.key.placeholder = '•••••••••••••••••••• (Clé enregistrée)';
        }
        if (fields.url && prov.config?.base_url) {
          fields.url.value = prov.config.base_url;
        }
        if (fields.model && prov.config?.default_model && prov.config.default_model !== 'default' && !fields.model.value) {
          fields.model.value = prov.config.default_model;
        }
      }

      updateModelBadges();
    }
  } catch (e) {
    console.debug('Failed loading providers:', e);
  }
}

export function openSettings(activeTabId = null) {
  if (el.selectProvider) el.selectProvider.value = state.activeProviderId || 'agy';
  updateProviderUiVisibility(state.activeProviderId || 'agy');
  renderProviderModels(state.activeProviderId || 'agy', state.settings.model);

  if (el.selectMcpMode) el.selectMcpMode.value = state.settings.mcpMode || 'eco';
  if (el.selectLocalFirst) el.selectLocalFirst.value = state.settings.localFirst === false ? 'off' : 'on';
  el.selectEffort.value = state.settings.effort;
  el.inputTimeout.value = state.settings.timeout;
  if (el.inputPrePrompt) {
    el.inputPrePrompt.value = state.settings.prePrompt || '';
  }
  const currentPersonality = detectPersonality(state.settings.prePrompt || '');
  if (el.selectPersonality) {
    el.selectPersonality.value = currentPersonality;
  }
  updatePersonalityPreview(currentPersonality);

  // An unknown tab id would deactivate every pane and show an empty modal.
  if (activeTabId && !document.getElementById(activeTabId)) {
    console.warn('openSettings: unknown tab', activeTabId);
    activeTabId = null;
  }
  if (activeTabId) {
    const tabs = el.settingsModal.querySelectorAll('.modal-tab');
    tabs.forEach((t) => t.classList.remove('active'));
    el.settingsModal.querySelectorAll('.tab-pane').forEach((p) => p.classList.remove('active'));

    const targetTab = el.settingsModal.querySelector(`.modal-tab[data-tab="${activeTabId}"]`);
    const targetPane = document.getElementById(activeTabId);
    if (targetTab) targetTab.classList.add('active');
    if (targetPane) targetPane.classList.add('active');

    if (activeTabId === 'tab-inventory') {
      loadInventory();
    }
    if (activeTabId === 'tab-notes') {
      loadNotes();
    }
  }

  refreshAuthStatus();
  loadMcpServers();
  loadProviderQuotas();
  loadRtkStatus();

  el.settingsModal.classList.add('active');
}

export function closeSettings() {
  el.settingsModal.classList.remove('active');
}
