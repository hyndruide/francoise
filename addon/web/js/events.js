/**
 * Global event listeners (input, shortcuts, chips, topbar).
 */

import { apiCall } from './api.js';
import { createNewConversation, promptRenameConversation, renderDrawerConversations } from './conversations.js';
import { closeDrawer } from './drawer.js';
import { openSettings } from './settings.js';
import { el, state } from './state.js';
import { updateEffortBadge } from './status.js';
import { cancelCurrentTurn, sendMessage } from './stream.js';
import { copyToClipboard, scrollToBottom } from './utils.js';

// ==========================================================================
// Event Listeners & Suggestions
// ==========================================================================
export function initEventListeners() {
  // New Chat buttons
  el.btnNewChat.addEventListener('click', () => createNewConversation('Nouvelle conversation', true));

  // Active title click to rename
  el.activeConvTitle.addEventListener('click', () => {
    if (state.activeConvId && state.activeConversation) {
      promptRenameConversation(state.activeConvId, state.activeConversation.title);
    }
  });

  // Search input
  el.searchInput.addEventListener('input', () => {
    renderDrawerConversations();
  });

  // Topbar Context Gauge click for detailed overview
  if (el.topbarContextBadge) {
    el.topbarContextBadge.addEventListener('click', () => {
      const conv = state.activeConversation;
      const messages = (conv && conv.messages) || [];
      let latest = null;
      for (let i = messages.length - 1; i >= 0; i--) {
        if (messages[i].role === 'assistant' && messages[i].usage?.source !== 'local' && (messages[i].usage || messages[i].tokens)) {
          latest = messages[i].usage || { total_tokens: messages[i].tokens };
          break;
        }
      }
      if (latest) {
        const totalStr = latest.total_tokens ? Number(latest.total_tokens).toLocaleString() : 'N/A';
        const inStr = latest.input_tokens ? Number(latest.input_tokens).toLocaleString() : 'N/A';
        const outStr = latest.output_tokens ? Number(latest.output_tokens).toLocaleString() : 'N/A';
        const thinkStr = latest.thinking_tokens ? `\n• 🧠 Réflexion : ${Number(latest.thinking_tokens).toLocaleString()} tokens` : '';
        const remStr = latest.remaining_tokens ? Number(latest.remaining_tokens).toLocaleString() : 'N/A';
        const limitStr = latest.context_limit ? Number(latest.context_limit).toLocaleString() : 'N/A';
        const remPct = latest.remaining_percent !== undefined ? `${latest.remaining_percent}%` : 'N/A';
        const srcStr = latest.source === 'exact' ? 'Exacte (fournie par le LLM)' : 'Estimée';

        alert(
          `🧠 Mémoire Vive de la Discussion (Contexte LLM) :\n\n` +
          `• Modèle : ${latest.model || state.settings.model || 'Actif'}\n` +
          `• 📥 Entrée (Prompt & Historique) : ${inStr} tokens\n` +
          `• 📤 Sortie (Réponse) : ${outStr} tokens` +
          thinkStr + '\n' +
          `• ⚡ Total échange : ${totalStr} tokens\n\n` +
          `• 📊 Capacité restante : ${remPct} libre (${remStr} / ${limitStr} tokens max)\n` +
          `• 🏷️ Précision : ${srcStr}\n\n` +
          `💡 Note : Cet indicateur mesure l'état de remplissage de la mémoire de cette conversation.\n` +
          `Pour voir vos quotas de compte (ChatGPT 5h & semaine, Google, etc.), cliquez sur le badge Forfait 🔋 à côté.`
        );
      }
    });
  }

  // Topbar & Drawer Quota Badge click opens Settings on providers & quotas tab
  if (el.topbarQuotaBadge) {
    el.topbarQuotaBadge.addEventListener('click', () => {
      openSettings('tab-model');
    });
  }
  if (el.drawerQuotaPill) {
    el.drawerQuotaPill.addEventListener('click', () => {
      closeDrawer();
      openSettings('tab-model');
    });
  }

  // Mobile Topbar New Chat Button
  if (el.btnTopbarNew) {
    el.btnTopbarNew.addEventListener('click', () => {
      createNewConversation('Nouvelle conversation', true);
    });
  }

  // Mobile Status Strip Pills
  if (el.mobileContextPill) {
    el.mobileContextPill.addEventListener('click', () => {
      if (el.topbarContextBadge) el.topbarContextBadge.click();
    });
  }
  if (el.mobileQuotaPill) {
    el.mobileQuotaPill.addEventListener('click', () => {
      openSettings('tab-model');
    });
  }
  if (el.btnMobileEffort) {
    el.btnMobileEffort.addEventListener('click', () => {
      const order = ['low', 'medium', 'high'];
      const currentIdx = order.indexOf(state.settings.effort);
      const nextEffort = order[(currentIdx + 1) % order.length];
      state.settings.effort = nextEffort;
      localStorage.setItem('chassitant_effort', nextEffort);
      updateEffortBadge();
    });
  }

  // Mobile Quick Action Chips (Above input)
  if (el.chipCompact) {
    el.chipCompact.addEventListener('click', () => {
      if (el.btnCompactConv) el.btnCompactConv.click();
    });
  }
  if (el.chipQuota) {
    el.chipQuota.addEventListener('click', () => {
      openSettings('tab-model');
    });
  }
  if (el.chipInventory) {
    el.chipInventory.addEventListener('click', () => {
      openSettings('tab-inventory');
    });
  }
  if (el.chipSettings) {
    el.chipSettings.addEventListener('click', () => {
      openSettings('tab-model');
    });
  }

  // Prompt input auto-resize & keyboard shortcuts
  el.promptInput.addEventListener('input', () => {
    el.promptInput.style.height = 'auto';
    el.promptInput.style.height = Math.min(el.promptInput.scrollHeight, 180) + 'px';
  });

  el.promptInput.addEventListener('focus', () => {
    setTimeout(scrollToBottom, 250);
  });

  el.promptInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  el.btnSend.addEventListener('click', () => {
    if (state.isThinking) {
      cancelCurrentTurn();
    } else {
      sendMessage();
    }
  });

  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && state.isThinking) {
      e.preventDefault();
      cancelCurrentTurn();
    }
  });

  // Effort quick toggle button
  if (el.btnEffortToggle) {
    el.btnEffortToggle.addEventListener('click', () => {
      const order = ['low', 'medium', 'high'];
      const currentIdx = order.indexOf(state.settings.effort);
      const nextEffort = order[(currentIdx + 1) % order.length];
      state.settings.effort = nextEffort;
      localStorage.setItem('chassitant_effort', nextEffort);
      updateEffortBadge();
    });
  }

  // Context compaction button
  if (el.btnCompactConv) {
    el.btnCompactConv.addEventListener('click', async () => {
      if (!state.activeConvId) {
        alert('Veuillez sélectionner ou démarrer une conversation d\'abord.');
        return;
      }
      const provName = (state.providersList || []).find((p) => p.id === state.activeProviderId)?.name || 'l\'IA';
      const confirmed = confirm(`Voulez-vous compacter cette discussion pour alléger l'historique et accélérer les réponses de ${provName} ?`);
      if (!confirmed) return;

      const originalText = el.btnCompactConv.textContent;
      el.btnCompactConv.disabled = true;
      el.btnCompactConv.textContent = '⏳';

      try {
        const res = await apiCall(`/api/conversations/${state.activeConvId}/compact`, {
          method: 'POST',
        });
        if (res.success) {
          alert('✅ Contexte de la conversation compacté avec succès ! Les futurs échanges seront beaucoup plus rapides.');
        } else {
          alert('ℹ️ ' + (res.response || 'Compactage effectué.'));
        }
      } catch (err) {
        alert('❌ Erreur lors du compactage : ' + err.message);
      } finally {
        el.btnCompactConv.disabled = false;
        el.btnCompactConv.textContent = originalText;
      }
    });
  }

  // Suggestion chips
  document.querySelectorAll('.suggestion-chip').forEach((btn) => {
    btn.addEventListener('click', () => {
      const prompt = btn.dataset.prompt;
      if (prompt) {
        el.promptInput.value = prompt;
        sendMessage();
      }
    });
  });

  // Assistant response copy button handler (event delegation)
  el.messagesList.addEventListener('click', async (e) => {
    const btn = e.target.closest('.btn-copy-msg');
    if (!btn) return;
    e.preventDefault();
    e.stopPropagation();

    const bubble = btn.closest('.message-bubble');
    if (!bubble) return;

    let textToCopy = '';
    const rawHolder = bubble.querySelector('.raw-text-source');
    if (rawHolder) {
      textToCopy = (rawHolder.value || rawHolder.textContent || '').trim();
    }

    if (!textToCopy) {
      const clone = bubble.cloneNode(true);
      const unwanted = clone.querySelectorAll(
        '.reasoning-details, .message-footer, .message-meta, .message-actions, .raw-text-source, script, style'
      );
      unwanted.forEach((n) => n.remove());
      textToCopy = (clone.innerText || clone.textContent || '').trim();
    }

    if (!textToCopy) {
      console.warn('No text found to copy in bubble');
      return;
    }

    const originalHtml = btn.innerHTML;
    const ok = await copyToClipboard(textToCopy);

    if (ok) {
      btn.classList.add('copied');
      btn.innerHTML = `
        <svg class="copy-icon" viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <polyline points="20 6 9 17 4 12"></polyline>
        </svg>
        <span class="copy-text">Copié !</span>
      `;
      setTimeout(() => {
        btn.classList.remove('copied');
        btn.innerHTML = originalHtml;
      }, 2000);
    } else {
      const copyText = btn.querySelector('.copy-text');
      if (copyText) copyText.textContent = 'Erreur';
      setTimeout(() => {
        btn.innerHTML = originalHtml;
      }, 2000);
    }
  });
}
