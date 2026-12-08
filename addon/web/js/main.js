/**
 * Entry point: configures Markdown rendering and boots the app.
 */

import { apiCall } from './api.js';
import { initAttachments } from './attachments.js';
import { loadConversations } from './conversations.js';
import { initDrawer } from './drawer.js';
import { initEventListeners } from './events.js';
import { initModelMenu } from './model-menu.js';
import { loadProviderQuotas, loadRtkStatus } from './quota.js';
import { initSettingsModal, loadProviders } from './settings.js';
import { state } from './state.js';
import { loadMcpServers, refreshAuthStatus, updateModelBadges } from './status.js';

// Configure marked if available
if (window.marked) {
  window.marked.setOptions({
    breaks: true,
    gfm: true,
  });
}

// ==========================================================================
// Initialization
// ==========================================================================
async function init() {
  initDrawer();
  initSettingsModal();
  initEventListeners();
  initAttachments();
  initModelMenu();
  updateModelBadges();
  loadProviders();
  loadProviderQuotas();
  loadRtkStatus();

  try {
    const serverSettings = await apiCall('/api/settings');
    if (serverSettings) {
      if (serverSettings.pre_prompt !== undefined && !localStorage.getItem('chassitant_pre_prompt')) {
        state.settings.prePrompt = serverSettings.pre_prompt;
      }
      if (serverSettings.personality && !localStorage.getItem('chassitant_personality')) {
        state.settings.personality = serverSettings.personality;
      }
      if (typeof serverSettings.local_first === 'boolean') {
        state.settings.localFirst = serverSettings.local_first;
      }
      if (serverSettings.mcp_mode && !localStorage.getItem('chassitant_mcp_mode')) {
        state.settings.mcpMode = serverSettings.mcp_mode;
      }
    }
  } catch (e) {
    // Optional settings fetch
  }

  await loadConversations();
  refreshAuthStatus();
  loadMcpServers();
}

// Start app when DOM is ready
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
