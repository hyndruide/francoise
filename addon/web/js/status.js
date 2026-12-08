/**
 * Status indicators: provider auth, MCP servers, effort and model badges.
 */

import { apiCall } from './api.js';
import { el, state } from './state.js';
import { escapeHtml } from './utils.js';

export async function handleConnectMcp() {
  if (!el.btnConnectMcp) return;
  try {
    el.btnConnectMcp.disabled = true;
    if (el.btnConnectMcpText) el.btnConnectMcpText.textContent = 'Connexion en cours...';
    if (el.mcpFeedbackBanner) el.mcpFeedbackBanner.style.display = 'none';

    const customToken = el.inputMcpToken ? el.inputMcpToken.value.trim() : '';
    const customUrl = el.inputMcpUrl ? el.inputMcpUrl.value.trim() : '';

    const payload = {};
    if (customToken) payload.token = customToken;
    if (customUrl) payload.url = customUrl;

    const res = await apiCall('/api/mcp/setup', {
      method: 'POST',
      body: JSON.stringify(payload),
    });

    if (el.mcpFeedbackBanner) {
      el.mcpFeedbackBanner.style.display = 'block';
      if (res.success) {
        el.mcpFeedbackBanner.style.background = 'rgba(16, 185, 129, 0.15)';
        el.mcpFeedbackBanner.style.border = '1px solid rgba(16, 185, 129, 0.4)';
        el.mcpFeedbackBanner.style.color = '#34d399';
        el.mcpFeedbackBanner.textContent = '✅ ' + (res.message || 'Serveur MCP Home Assistant connecté avec succès.');
      } else {
        el.mcpFeedbackBanner.style.background = 'rgba(239, 68, 68, 0.15)';
        el.mcpFeedbackBanner.style.border = '1px solid rgba(239, 68, 68, 0.4)';
        el.mcpFeedbackBanner.style.color = '#f87171';
        el.mcpFeedbackBanner.textContent = '❌ ' + (res.message || 'Échec de configuration du serveur MCP.');
      }
    }

    await loadMcpServers();
  } catch (err) {
    if (el.mcpFeedbackBanner) {
      el.mcpFeedbackBanner.style.display = 'block';
      el.mcpFeedbackBanner.style.background = 'rgba(239, 68, 68, 0.15)';
      el.mcpFeedbackBanner.style.border = '1px solid rgba(239, 68, 68, 0.4)';
      el.mcpFeedbackBanner.style.color = '#f87171';
      el.mcpFeedbackBanner.textContent = '❌ Erreur MCP : ' + err.message;
    }
  } finally {
    el.btnConnectMcp.disabled = false;
    if (el.btnConnectMcpText) el.btnConnectMcpText.textContent = 'Connecter / Reconnecter MCP';
  }
}

export async function refreshAuthStatus() {
  try {
    const data = await apiCall('/api/auth/status');
    state.authStatus = data;

    const isOk = !!data.authenticated;
    const activePid = data.active_provider || state.activeProviderId || 'agy';
    const provName = data.provider_name || activePid;
    const msg = data.message || (isOk ? 'Connecté' : 'Non connecté');

    // Update Topbar
    if (el.topbarAuthDot) {
      el.topbarAuthDot.className = `status-indicator ${isOk ? 'online' : 'offline'}`;
    }
    if (el.topbarAuthLabel) {
      if (activePid === 'codex') {
        el.topbarAuthLabel.textContent = isOk ? 'ChatGPT Actif' : 'ChatGPT Auth';
      } else if (activePid === 'agy') {
        el.topbarAuthLabel.textContent = isOk ? 'Google Actif' : 'Google Auth';
      } else {
        el.topbarAuthLabel.textContent = isOk ? `${activePid.toUpperCase()} OK` : `${activePid.toUpperCase()} Config`;
      }
    }

    // Update Drawer Pill
    if (el.drawerAuthDot) {
      el.drawerAuthDot.className = `status-indicator ${isOk ? 'online' : 'offline'}`;
    }
    if (el.drawerAuthText) {
      if (activePid === 'codex') {
        el.drawerAuthText.textContent = isOk ? 'ChatGPT Actif' : 'ChatGPT Auth';
      } else if (activePid === 'agy') {
        el.drawerAuthText.textContent = isOk ? 'Google Actif' : 'Google Auth';
      } else {
        el.drawerAuthText.textContent = isOk ? `${activePid.toUpperCase()} Prêt` : 'Non configuré';
      }
    }

    // Update Modal
    if (el.authModalBadge) {
      el.authModalBadge.className = `auth-status-tag ${isOk ? 'ok' : 'ko'}`;
      el.authModalBadge.textContent = isOk ? 'Authentifié' : 'Connexion requise';
    }

    if (el.tabButtonAuth) {
      if (activePid === 'codex') {
        el.tabButtonAuth.textContent = 'Connexion & Terminal (ChatGPT)';
      } else if (activePid === 'agy') {
        el.tabButtonAuth.textContent = 'Connexion & Terminal (Google)';
      } else {
        el.tabButtonAuth.textContent = 'Connexion & Terminal';
      }
    }

    if (el.authModalTitle) {
      if (activePid === 'codex') {
        el.authModalTitle.textContent = 'Session OpenAI Codex CLI (ChatGPT)';
      } else if (activePid === 'agy') {
        el.authModalTitle.textContent = 'Session Google Antigravity (agy)';
      } else {
        el.authModalTitle.textContent = `Session ${provName}`;
      }
    }

    if (el.authModalDesc) {
      if (activePid === 'codex') {
        el.authModalDesc.textContent = isOk
          ? 'Votre session ChatGPT est active et enregistrée de façon permanente dans /data/.codex.'
          : 'Session ChatGPT inactive. Suivez les instructions dans le terminal Ingress ci-dessous pour associer votre compte via codex login --device-auth.';
      } else if (activePid === 'agy') {
        el.authModalDesc.textContent = isOk
          ? 'Votre session Google Antigravity est active et enregistrée de façon permanente.'
          : 'Session Google inactive. Suivez les instructions dans le terminal Ingress ci-dessous pour vous connecter.';
      } else {
        el.authModalDesc.textContent = msg;
      }
    }

    if (el.authTerminalLabel) {
      if (activePid === 'codex') {
        el.authTerminalLabel.textContent = "🖥️ Terminal d'Authentification OpenAI Codex (Ingress)";
      } else if (activePid === 'agy') {
        el.authTerminalLabel.textContent = "🖥️ Terminal de Connexion Google (Ingress)";
      } else {
        el.authTerminalLabel.textContent = "🖥️ Terminal Interactif Ingress";
      }
    }

    if (el.authTerminalHelp) {
      if (activePid === 'codex') {
        el.authTerminalHelp.innerHTML = '👉 <strong>Comment faire :</strong> Dans le terminal ci-dessus, le système lance automatiquement <code>codex login --device-auth</code>. Ouvrez le lien d\'autorisation OpenAI affiché sur votre smartphone ou PC et entrez le code pour associer votre compte ChatGPT.';
      } else if (activePid === 'agy') {
        el.authTerminalHelp.innerHTML = '👉 <strong>Comment faire :</strong> Dans le terminal ci-dessus, ouvrez le lien Google affiché, autorisez votre compte Google, puis collez le code d\'autorisation directement dans le terminal et appuyez sur Entrée.';
      } else {
        el.authTerminalHelp.innerHTML = '👉 Utilisez ce terminal interactif pour exécuter des commandes système ou gérer vos environnements.';
      }
    }
  } catch (err) {
    console.error('Failed to check auth:', err);
  }
}

export async function loadMcpServers() {
  try {
    const data = await apiCall('/api/mcp/list');
    state.mcpServers = data.servers || [];

    const count = state.mcpServers.length;
    const isConnected = count > 0;

    // Topbar button & badge
    if (el.btnTopbarMcp) {
      if (isConnected) {
        el.btnTopbarMcp.classList.add('highlight');
      } else {
        el.btnTopbarMcp.classList.remove('highlight');
      }
    }
    if (el.topbarMcpDot) {
      el.topbarMcpDot.className = `status-indicator ${isConnected ? 'online' : 'offline'}`;
    }
    if (el.topbarMcpText) {
      el.topbarMcpText.textContent = isConnected ? '82 Outils MCP' : 'Connecter MCP';
    }

    // Drawer badge
    if (el.drawerMcpDot) {
      el.drawerMcpDot.className = `status-indicator ${isConnected ? 'online' : 'offline'}`;
    }
    if (el.drawerMcpText) {
      el.drawerMcpText.textContent = isConnected ? 'MCP Actif' : 'MCP Inactif';
    }

    // Modal Status
    if (el.mcpStatusBadge) {
      el.mcpStatusBadge.className = `auth-status-tag ${isConnected ? 'ok' : 'ko'}`;
      el.mcpStatusBadge.textContent = isConnected ? 'Connecté & Opérationnel' : 'Non connecté';
    }
    if (el.mcpToolsCountBadge) {
      el.mcpToolsCountBadge.textContent = isConnected ? `${count} serveur(s) • ~82 outils` : '0 outil actif';
    }
    if (el.mcpStatusDesc) {
      el.mcpStatusDesc.textContent = isConnected
        ? 'Le serveur ha-mcp est opérationnel. Françoise a un accès complet aux outils de contrôle, lecture des états et configuration de Home Assistant.'
        : 'Le serveur MCP n\'est pas encore connecté. Cliquez sur le bouton "Connecter / Reconnecter MCP" pour activer le contrôle de votre domotique.';
    }

    if (!isConnected) {
      if (el.mcpServersList) {
        el.mcpServersList.innerHTML = `
          <div style="color: var(--text-muted); font-size: 12px; padding: 10px 0; text-align: center;">
            ⚠️ Aucun serveur MCP actif. Cliquez sur <strong>Connecter MCP</strong> ci-dessus pour initialiser la liaison.
          </div>
        `;
      }
      return;
    }

    if (el.mcpServersList) {
      el.mcpServersList.innerHTML = state.mcpServers.map((srv) => `
        <div class="mcp-item" style="display:flex; justify-content:space-between; align-items:center; padding:10px 12px; background:var(--bg-secondary); border-radius:var(--radius-sm); border:1px solid var(--border-color);">
          <div class="mcp-item-info">
            <span class="mcp-name" style="font-weight:600; font-size:13px; color:var(--text-primary); display:block;">⚡ ${escapeHtml(srv.name || 'homeassistant')}</span>
            <span class="mcp-desc" style="font-size:11.5px; color:var(--text-muted);">
              ${escapeHtml(srv.command || 'ha-mcp stdio')} • ${escapeHtml(srv.url || 'http://supervisor/core')}
            </span>
          </div>
          <span class="auth-status-tag ok" style="font-size:11px;">~82 Outils Actifs</span>
        </div>
      `).join('');
    }
  } catch (err) {
    console.error('Failed to load MCP servers:', err);
  }
}

export function updateEffortBadge() {
  const effortLabels = {
    'low': '⚡ Rapide',
    'medium': '⚖️ Équilibré',
    'high': '🧠 Approfondi',
    'max': '💥 Max',
  };
  const eff = state.settings.effort || 'low';
  const effStr = effortLabels[eff] || '⚡ Rapide';
  if (el.effortToggleText) el.effortToggleText.textContent = effStr;
  if (el.mobileEffortText) el.mobileEffortText.textContent = effStr;
  if (el.selectEffort) el.selectEffort.value = eff;
}

export function updateModelBadges() {
  const defaultByProvider = {
    agy: 'Gemini 3.8 Flash',
    codex: 'GPT-4o',
    groq: 'Llama 3.3 70B',
    openrouter: 'DeepSeek R1',
    ollama: 'Llama 3.2',
  };

  let provPrefix = '';
  if (state.activeProviderId === 'codex') provPrefix = '🟢 Codex: ';
  else if (state.activeProviderId === 'groq') provPrefix = '⚡ Groq: ';
  else if (state.activeProviderId === 'openrouter') provPrefix = '🌐 OpenRouter: ';
  else if (state.activeProviderId === 'ollama') provPrefix = '🦙 Ollama: ';
  else provPrefix = '🟣 Antigravity: ';

  const modelLabels = {
    'default': defaultByProvider[state.activeProviderId] || 'Par défaut',
    'gemini-2.5-flash': 'Gemini 2.5 Flash',
    'gemini-2.5-pro': 'Gemini 2.5 Pro',
    'gemini-2.5-flash-lite': 'Gemini Flash-Lite',
    'claude-3-5-sonnet': 'Claude 3.5 Sonnet',
    'claude-3-7-sonnet': 'Claude 3.7 Sonnet',
    'gpt-4o': 'GPT-4o',
    'o3-mini': 'o3-mini',
    'o1': 'o1',
    'llama-3.3-70b-versatile': 'Llama 3.3 70B',
    'llama-3.1-8b-instant': 'Llama 3.1 8B',
    'deepseek/deepseek-r1:free': 'DeepSeek R1',
    'meta-llama/llama-3.3-70b-instruct:free': 'Llama 3.3 70B',
    'llama3.2': 'Llama 3.2',
    'qwen2.5': 'Qwen 2.5',
  };
  const chosen = state.settings.model || 'default';
  const label = modelLabels[chosen] || chosen.split('/').pop();
  el.topbarModelText.textContent = `${provPrefix}${label}`;
  el.activeModelHint.textContent = `Moteur : ${provPrefix}${label}`;
  updateEffortBadge();
  document.dispatchEvent(new CustomEvent('chassitant:model-changed'));
}
