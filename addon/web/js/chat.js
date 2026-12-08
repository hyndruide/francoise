/**
 * Chat view: message rendering, code blocks, context gauge.
 */

import { renderMessageFilesHtml, renderMessageImagesHtml } from './attachments.js';
import { el, state } from './state.js';
import { copyToClipboard, escapeHtml, formatTime, formatTokens, scrollToBottom } from './utils.js';
import { renderVisuals } from './visuals.js';

// ==========================================================================
// Chat View & Messages Rendering
// ==========================================================================
export function updateChatView() {
  const conv = state.activeConversation;
  if (!conv) return;

  el.activeConvTitle.textContent = conv.title || 'Nouvelle conversation';

  const messages = conv.messages || [];
  if (messages.length === 0) {
    el.welcomeHero.style.display = 'flex';
    el.messagesList.innerHTML = '';
  } else {
    el.welcomeHero.style.display = 'none';
    el.messagesList.innerHTML = messages.map(renderMessageHtml).join('');
    setupCodeBlockActions(el.messagesList);
  }

  updateContextGauge(conv);
  scrollToBottom();
}

export function getToolFriendlyName(toolName, params) {
  const map = {
    ha_get_overview: "Inventaire des appareils & entités",
    ha_get_state: "Lecture d'état des capteurs",
    ha_call_service: "Action sur un appareil (service)",
    ha_search: "Recherche d'appareils ou entités",
    ha_config_set_dashboard: "Création / modification du tableau de bord",
    ha_config_get_dashboard: "Lecture du tableau de bord Lovelace",
    ha_config_set_automation: "Création d'une automatisation",
    ha_get_history: "Historique des états et mesures",
    ha_get_statistics: "Statistiques long terme (énergie, moyennes)",
    ha_notes_update: "Mise à jour des notes de la maison",
    ha_config_list_entries: "Liste des intégrations",
    ha_config_get_entry: "Configuration d'une intégration",
    ha_config_options_flow: "Assistant de configuration d'une intégration",
    ha_config_reload_entry: "Rechargement d'une intégration",
    ha_registry_list_entities: "Registre des entités",
    ha_registry_update_entity: "Modification d'une entité",
    ha_registry_list_devices: "Registre des appareils",
    ha_registry_update_device: "Modification d'un appareil",
    ha_registry_list_areas: "Liste des pièces",
    ha_registry_set_area: "Création / modification d'une pièce",
    ha_list_services: "Services disponibles",
    ha_get_error_log: "Journal d'erreurs Home Assistant",
    ha_z2m_get: "Lecture Zigbee2MQTT",
    ha_z2m_request: "Requête au bridge Zigbee2MQTT",
    ha_get_logs: "Consultation des journaux Home Assistant",
    ha_manage_app: "Gestion des modules et add-ons",
    ha_get_app: "Statut des modules et add-ons",
    read_file: "Lecture de fichier",
    view_file: "Consultation de fichier",
    write_to_file: "Écriture de fichier",
    run_command: "Commande système",
    ha_local_command: "Home Assistant (commande locale, sans IA)",
  };

  let label = map[toolName] || toolName;
  if (params && typeof params === 'object') {
    if (params.domain && params.service) {
      label += ` (${params.domain}.${params.service})`;
    } else if (params.entity_id) {
      label += ` (${params.entity_id})`;
    } else if (params.slug) {
      label += ` (${params.slug})`;
    } else if (params.Path || params.path) {
      const p = (params.Path || params.path || '').split(/[/\\\\]/).pop();
      if (p) label += ` (${p})`;
    }
  }
  return label;
}

// Dollars, as the providers bill: "0,0042 $", "0,12 $".
export function formatCost(usd) {
  if (!usd) return '0 $';
  const digits = usd < 0.01 ? { maximumSignificantDigits: 2 } : { maximumFractionDigits: 3 };
  return `${usd.toLocaleString('fr-FR', digits)} $`;
}

export function renderTokenBadge(usage, fallbackTokens) {
  if (usage && usage.source === 'local') {
    return `<span class="token-pill" title="Exécuté par Home Assistant lui-même, sans IA">🏠 Home Assistant • 0 token</span>`;
  }
  if (!usage && !fallbackTokens) return '';
  const total = usage && usage.total_tokens !== undefined ? usage.total_tokens : fallbackTokens;
  if (!total) return '';
  const totalFmt = formatTokens(total);
  const remPct = usage && usage.remaining_percent !== undefined ? usage.remaining_percent : null;
  const hasCost = usage && typeof usage.cost_usd === 'number';
  const costFmt = hasCost ? formatCost(usage.cost_usd) : '';
  let label = remPct !== null ? `⚡ ${totalFmt} • ${remPct}% libre` : `⚡ ${totalFmt} tokens`;
  if (hasCost) label += ` • ${costFmt}`;

  if (!usage) {
    return `<span class="token-pill">${escapeHtml(label)}</span>`;
  }

  const inFmt = formatTokens(usage.input_tokens);
  const outFmt = formatTokens(usage.output_tokens);
  const thinkRow = usage.thinking_tokens > 0 
    ? `<div>🧠 Réflexion : <strong>${formatTokens(usage.thinking_tokens)}</strong> tokens</div>` 
    : '';
  const remTokensFmt = formatTokens(usage.remaining_tokens);
  const limitFmt = formatTokens(usage.context_limit);
  const sourceLabel = usage.source === 'exact' ? '✅ Source : LLM (exact)' : '⚡ Source : Estimée';
  const cacheRead = usage.cache_read_input_tokens || 0;
  const cacheWrite = usage.cache_creation_input_tokens || 0;
  const cacheRow = (cacheRead || cacheWrite)
    ? `<div>♻️ dont cache : <strong>${formatTokens(cacheRead)}</strong> relus` +
      (cacheWrite ? `, <strong>${formatTokens(cacheWrite)}</strong> écrits` : '') + `</div>`
    : '';
  const requestsRow = usage.requests > 1
    ? `<div>🔁 Requêtes à l'IA : <strong>${usage.requests}</strong> (une par série d'appels d'outils)</div>`
    : '';
  const costRow = hasCost
    ? `<div style="margin-top: 4px; padding-top: 4px; border-top: 1px solid rgba(255,255,255,0.1);">` +
      `💲 Coût estimé : <strong>${costFmt}</strong> <span style="color: #9ca3af;">(tarif public, hors recherches web)</span></div>`
    : '';

  return `
    <span class="token-pill" tabindex="0" title="Consommation de tokens & Contexte restant">
      ${escapeHtml(label)}
      <div class="token-pill-popup">
        <div style="font-weight: 600; margin-bottom: 4px; border-bottom: 1px solid rgba(255,255,255,0.1); padding-bottom: 3px;">
          Consommation : ${Number(total).toLocaleString()} tokens
        </div>
        <div>📥 Entrée (Prompt & Contexte) : <strong>${inFmt}</strong> tokens</div>
        ${cacheRow}
        ${thinkRow}
        <div>📤 Sortie (Réponse) : <strong>${outFmt}</strong> tokens</div>
        ${requestsRow}
        ${costRow}
        <div style="margin-top: 4px; padding-top: 4px; border-top: 1px solid rgba(255,255,255,0.1);">
          📊 Fenêtre : <strong>${remPct}% libre</strong> (${remTokensFmt} restants sur ${limitFmt})
        </div>
        <div style="margin-top: 2px; color: #9ca3af; font-size: 10px;">${sourceLabel}</div>
      </div>
    </span>
  `;
}

export function updateContextGauge(conv) {
  if (!el.topbarContextBadge || !el.topbarContextText) return;
  if (!conv) {
    el.topbarContextBadge.style.display = 'none';
    return;
  }

  const messages = conv.messages || [];
  let latestUsage = null;
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i].role === 'assistant' && messages[i].usage?.source !== 'local' && (messages[i].usage || messages[i].tokens)) {
      latestUsage = messages[i].usage || { total_tokens: messages[i].tokens };
      break;
    }
  }

  if (!latestUsage || latestUsage.remaining_percent === undefined) {
    el.topbarContextBadge.style.display = 'none';
    if (el.btnCompactConv) el.btnCompactConv.classList.remove('alert-compact');
    return;
  }

  const remPct = latestUsage.remaining_percent;
  const remTokens = formatTokens(latestUsage.remaining_tokens);
  const limitTokens = formatTokens(latestUsage.context_limit);

  el.topbarContextBadge.style.display = 'inline-flex';
  el.topbarContextText.textContent = `Mémoire : ${remPct}% libre`;
  el.topbarContextBadge.title = `Mémoire vive (Contexte discussion) : ${remPct}% libre (${remTokens} tokens restants sur ${limitTokens} max)\nModèle : ${latestUsage.model || 'Actif'} (cliquez pour détails)`;

  if (el.mobileContextText) {
    el.mobileContextText.textContent = `Mémoire: ${remPct}%`;
  }
  if (el.mobileContextPill) {
    el.mobileContextPill.title = `Mémoire : ${remPct}% libre (${remTokens} / ${limitTokens} tokens)`;
  }

  el.topbarContextBadge.classList.remove('good', 'warning', 'danger');
  if (remPct > 50) {
    el.topbarContextBadge.classList.add('good');
  } else if (remPct >= 20) {
    el.topbarContextBadge.classList.add('warning');
  } else {
    el.topbarContextBadge.classList.add('danger');
  }

  if (el.btnCompactConv) {
    if (remPct < 20) {
      el.btnCompactConv.classList.add('alert-compact');
      el.btnCompactConv.title = `⚠️ Contexte presque saturé (${remPct}% libre) ! Cliquez pour compacter.`;
    } else {
      el.btnCompactConv.classList.remove('alert-compact');
      el.btnCompactConv.title = 'Compacter le contexte de cette conversation pour accélérer les réponses';
    }
  }
}

export function renderMessageHtml(msg) {
  const isUser = msg.role === 'user';
  const avatar = isUser ? '👤' : '🤖';
  const rowClass = isUser ? 'message-row user' : 'message-row assistant';

  let contentHtml = '';
  if (isUser) {
    contentHtml = renderMessageImagesHtml(msg) + renderMessageFilesHtml(msg) + escapeHtml(msg.text || '').replace(/\n/g, '<br>');
  } else {
    if (window.marked) {
      contentHtml = window.marked.parse(msg.text || '');
    } else {
      contentHtml = escapeHtml(msg.text || '').replace(/\n/g, '<br>');
    }
  }

  let stepsHtml = '';
  if (!isUser && msg.steps && msg.steps.length > 0) {
    const toolSteps = msg.steps.filter((s) => s.type === 'tool');
    const countLabel = toolSteps.length > 0 ? `${toolSteps.length} outil(s) exécuté(s)` : `${msg.steps.length} étape(s)`;
    const durationLabel = msg.duration ? ` • ${msg.duration.toFixed(1)}s` : '';
    stepsHtml = `
      <details class="reasoning-details">
        <summary>
          <span>🧠</span>
          <strong>Raisonnement & Outils (${countLabel}${durationLabel})</strong>
        </summary>
        <div class="reasoning-body">
          ${msg.steps.map((st) => {
            if (st.type === 'tool') {
              const name = getToolFriendlyName(st.tool, st.parameters);
              const dur = st.duration ? `<span class="reasoning-step-badge">${st.duration.toFixed(2)}s</span>` : '';
              return `
                <div class="reasoning-step-item done">
                  <span class="reasoning-step-icon">⚡</span>
                  <span class="reasoning-step-text"><strong>${escapeHtml(st.tool)}</strong> : ${escapeHtml(name)} ${dur}</span>
                </div>
              `;
            } else {
              return `
                <div class="reasoning-step-item done">
                  <span class="reasoning-step-icon">💡</span>
                  <span class="reasoning-step-text">${escapeHtml(st.message || st.text || '')}</span>
                </div>
              `;
            }
          }).join('')}
        </div>
      </details>
    `;
  }

  const timeStr = msg.created_at || msg.timestamp ? formatTime(msg.created_at || msg.timestamp) : '';
  const metaParts = [];
  if (timeStr) metaParts.push(timeStr);
  if (!isUser && msg.duration) metaParts.push(`${msg.duration.toFixed(1)}s`);
  if (!isUser && (msg.usage || msg.tokens)) {
    metaParts.push(renderTokenBadge(msg.usage, msg.tokens));
  }

  let footerHtml = '';
  if (!isUser) {
    footerHtml = `
      <div class="message-footer">
        <div class="message-meta">${metaParts.join(' • ')}</div>
        <div class="message-actions">
          <button class="btn-copy-msg" title="Copier la réponse" aria-label="Copier la réponse">
            <svg class="copy-icon" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect>
              <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path>
            </svg>
            <span class="copy-text">Copier</span>
          </button>
        </div>
      </div>
    `;
  } else if (metaParts.length > 0) {
    footerHtml = `<div class="message-meta">${metaParts.join(' • ')}</div>`;
  }

  return `
    <div class="${rowClass}">
      <div class="message-avatar">${avatar}</div>
      <div class="message-bubble">
        ${stepsHtml}
        ${contentHtml}
        ${!isUser ? `<textarea class="raw-text-source" style="display:none;" aria-hidden="true">${escapeHtml(msg.text || '')}</textarea>` : ''}
        ${footerHtml}
      </div>
    </div>
  `;
}

/**
 * Wrap code blocks with a copy button and syntax highlighting, then draw the
 * ```mermaid / ```chart blocks. ``streaming``: the message is still being
 * written, so those blocks may be incomplete and are left as code for now.
 */
export function setupCodeBlockActions(container, { streaming = false } = {}) {
  const preBlocks = container.querySelectorAll('pre');
  preBlocks.forEach((pre) => {
    if (pre.parentElement.classList.contains('code-block-container')) return;

    const code = pre.querySelector('code');
    const lang = code?.className.replace('language-', '') || 'code';

    const wrapper = document.createElement('div');
    wrapper.className = 'code-block-container';

    const header = document.createElement('div');
    header.className = 'code-block-header';
    const visualLang = lang === 'mermaid' || lang === 'chart';
    header.innerHTML = `
      <span>${lang}</span>
      <button class="btn-copy-code" title="Copier le code">📋 Copier</button>
    `;
    if (visualLang && streaming) {
      // Still being written: a compact placeholder instead of the raw source.
      wrapper.classList.add('visual-pending');
      header.innerHTML = `<span>${lang === 'chart' ? '📊 Graphique' : '🧩 Schéma'} en préparation… dessiné à la fin de la réponse</span>`;
    }

    pre.parentNode.insertBefore(wrapper, pre);
    wrapper.appendChild(header);
    wrapper.appendChild(pre);

    if (code && window.hljs) {
      try {
        window.hljs.highlightElement(code);
      } catch (e) {}
    }

    const copyBtn = header.querySelector('.btn-copy-code');
    copyBtn?.addEventListener('click', async () => {
      const textToCopy = (code ? (code.innerText || code.textContent || '') : (pre.innerText || pre.textContent || '')).trim();
      const ok = await copyToClipboard(textToCopy);
      if (ok) {
        copyBtn.textContent = '✓ Copié !';
        setTimeout(() => {
          copyBtn.textContent = '📋 Copier';
        }, 2000);
      } else {
        copyBtn.textContent = 'Erreur';
        setTimeout(() => {
          copyBtn.textContent = '📋 Copier';
        }, 2000);
      }
    });
  });
  if (!streaming) renderVisuals(container);
}
