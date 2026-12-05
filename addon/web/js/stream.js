/**
 * Sending messages and live SSE streaming (reasoning trace, cancel, reconnect).
 */

import { INGRESS_PREFIX, apiCall } from './api.js';
import { hasPendingFiles, hasPendingImages, isProcessingImages, takePendingFiles, takePendingImages } from './attachments.js';
import { getToolFriendlyName, renderMessageHtml, setupCodeBlockActions, updateChatView, updateContextGauge } from './chat.js';
import { createNewConversation, updateConversationInList } from './conversations.js';
import { openSettings } from './settings.js';
import { el, state } from './state.js';
import { escapeHtml, scrollToBottom } from './utils.js';

// ==========================================================================
// Send Message Flow (Real-time SSE Streaming & Live Reasoning Trace)
// ==========================================================================
export async function sendMessage() {
  const prompt = el.promptInput.value.trim();
  if (state.isThinking) return;
  if (isProcessingImages()) {
    alert('Préparation des pièces jointes en cours, réessayez dans un instant.');
    return;
  }
  if (!prompt && !hasPendingImages() && !hasPendingFiles()) return;

  // Check for quota / usage command: open dedicated quota view without posting to chat
  const cleanCmd = prompt.trim().toLowerCase();
  if (cleanCmd === '/usage' || cleanCmd === 'à/usage' || cleanCmd === '/quota' || cleanCmd === '/stats' || cleanCmd === '/tokens' || cleanCmd === '/rtk' || cleanCmd === '/gain') {
    el.promptInput.value = '';
    el.promptInput.style.height = 'auto';
    openSettings('tab-model');
    return;
  }

  if (!state.activeConvId) {
    await createNewConversation('Nouvelle conversation', true);
  }

  const convId = state.activeConvId;
  localStorage.setItem('chassitant_active_conv', convId);
  const images = takePendingImages();
  const files = takePendingFiles();

  // Clear input and reset height
  el.promptInput.value = '';
  el.promptInput.style.height = 'auto';

  // Hide welcome banner if visible
  el.welcomeHero.style.display = 'none';

  // Append user message immediately to the UI
  const userMsg = {
    role: 'user',
    text: prompt,
    created_at: Date.now() / 1000,
    localImages: images,
    localFiles: files.map((f) => ({ name: f.name, size: f.size })),
  };
  if (!state.activeConversation.messages) {
    state.activeConversation.messages = [];
  }
  state.activeConversation.messages.push(userMsg);
  el.messagesList.insertAdjacentHTML('beforeend', renderMessageHtml(userMsg));
  scrollToBottom();

  // Set thinking state
  setThinking(true);

  // Create live stream assistant bubble
  const streamRowId = 'active-stream-row-' + Date.now();
  const streamRowHtml = `
    <div class="message-row assistant" id="${streamRowId}">
      <div class="message-avatar">🤖</div>
      <div class="message-bubble" style="min-width: 280px;">
        <div class="reasoning-box live" id="${streamRowId}-reasoning">
          <div class="reasoning-header">
            <div class="reasoning-title">
              <span class="reasoning-spinner"></span>
              <span id="${streamRowId}-status">🧠 Réflexion en cours...</span>
            </div>
            <div style="display: flex; align-items: center; gap: 8px;">
              <span id="${streamRowId}-timer" style="font-family: monospace; opacity: 0.85;">0.0s</span>
              <button id="${streamRowId}-cancel-btn" class="btn-cancel-inline" title="Arrêter la réponse">⏹ Annuler</button>
            </div>
          </div>
          <div class="reasoning-body" id="${streamRowId}-steps">
            <div class="reasoning-step-item active">
              <span class="reasoning-step-icon">🔍</span>
              <span class="reasoning-step-text">Analyse de la demande...</span>
            </div>
          </div>
        </div>
        <div id="${streamRowId}-content" class="live-content" style="display: none; margin-top: 8px;"></div>
      </div>
    </div>
  `;
  el.messagesList.insertAdjacentHTML('beforeend', streamRowHtml);
  scrollToBottom();

  state.activeStreamAbortController = new AbortController();
  state.activeStreamRowId = streamRowId;
  state.currentAccumulatedText = '';
  state.currentCollectedSteps = [];

  const cancelBtn = document.getElementById(`${streamRowId}-cancel-btn`);
  if (cancelBtn) {
    cancelBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      cancelCurrentTurn();
    });
  }

  const streamRow = document.getElementById(streamRowId);
  const reasoningBox = document.getElementById(`${streamRowId}-reasoning`);
  const statusText = document.getElementById(`${streamRowId}-status`);
  const timerText = document.getElementById(`${streamRowId}-timer`);
  const stepsContainer = document.getElementById(`${streamRowId}-steps`);
  const contentContainer = document.getElementById(`${streamRowId}-content`);

  const startTime = Date.now();
  const timerInterval = setInterval(() => {
    const elapsed = ((Date.now() - startTime) / 1000).toFixed(1);
    if (timerText) timerText.textContent = `${elapsed}s`;
  }, 100);

  let accumulatedText = '';
  const collectedSteps = [];

  try {
    const cleanEndpoint = `api/conversations/${convId}/send`;
    const url = `${INGRESS_PREFIX}${cleanEndpoint}`;

    const response = await fetch(url, {
      method: 'POST',
      signal: state.activeStreamAbortController.signal,
      headers: {
        'Content-Type': 'application/json',
        'Accept': 'text/event-stream',
      },
      body: JSON.stringify({
        prompt,
        images,
        files: files.map((f) => ({ name: f.name, data: f.data })),
        model: state.settings.model,
        effort: state.settings.effort,
        timeout: state.settings.timeout,
        pre_prompt: state.settings.prePrompt,
        stream: true,
      }),
    });

    if (!response.ok) {
      const errText = await response.text();
      throw new Error(`HTTP ${response.status}: ${errText}`);
    }

    const contentType = response.headers.get('content-type') || '';
    if (!contentType.includes('text/event-stream')) {
      // Fallback for standard JSON response
      const data = await response.json();
      clearInterval(timerInterval);
      setThinking(false);
      if (streamRow) streamRow.remove();

      if (data.conversation) {
        state.activeConversation = data.conversation;
        el.activeConvTitle.textContent = data.conversation.title;
        updateConversationInList(data.conversation);
      }
      if (data.message) {
        state.activeConversation.messages.push(data.message);
        el.messagesList.insertAdjacentHTML('beforeend', renderMessageHtml(data.message));
        setupCodeBlockActions(el.messagesList);
      }
      scrollToBottom();
      return;
    }

    // Stream Reader for SSE
    const reader = response.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split('\n\n');
      buffer = parts.pop();

      for (const block of parts) {
        for (const line of block.split('\n')) {
          if (line.startsWith('data: ')) {
            const jsonStr = line.slice(6).trim();
            if (!jsonStr) continue;
            try {
              const event = JSON.parse(jsonStr);
              handleStreamEvent(event);
            } catch (parseErr) {
              console.debug('SSE parse warning:', parseErr);
            }
          }
        }
      }
    }

    function handleStreamEvent(ev) {
      const type = ev.type;

      if (type === 'status') {
        if (statusText) statusText.textContent = ev.message || 'Réflexion en cours...';
      } else if (type === 'init') {
        if (statusText) statusText.textContent = '🧠 Élaboration du plan d\'action...';
        if (stepsContainer) {
          stepsContainer.insertAdjacentHTML(
            'beforeend',
            `<div class="reasoning-step-item active">
              <span class="reasoning-step-icon">⚡</span>
              <span class="reasoning-step-text">Recherche et préparation des outils...</span>
            </div>`
          );
          scrollToBottom();
        }
      } else if (type === 'tool_start') {
        const friendly = getToolFriendlyName(ev.tool, ev.parameters);
        if (statusText) statusText.textContent = `⚡ Exécution : ${ev.tool}...`;
        collectedSteps.push({
          type: 'tool',
          tool: ev.tool,
          parameters: ev.parameters,
          state: 'running',
          id: 'step-' + (ev.step_index || collectedSteps.length),
        });
        state.currentCollectedSteps = collectedSteps;
        if (stepsContainer) {
          stepsContainer.insertAdjacentHTML(
            'beforeend',
            `<div class="reasoning-step-item active" id="live-tool-${ev.step_index || collectedSteps.length}">
              <span class="reasoning-step-icon">⚡</span>
              <span class="reasoning-step-text"><strong>${escapeHtml(ev.tool)}</strong> : ${escapeHtml(friendly)}</span>
            </div>`
          );
          scrollToBottom();
        }
      } else if (type === 'tool_end') {
        const durStr = ev.duration ? `${ev.duration.toFixed(2)}s` : '';
        const stepEl = document.getElementById(`live-tool-${ev.step_index || ''}`);
        if (stepEl) {
          stepEl.className = 'reasoning-step-item done';
          if (durStr) {
            stepEl.insertAdjacentHTML('beforeend', `<span class="reasoning-step-badge">${durStr}</span>`);
          }
        }
        state.currentCollectedSteps = collectedSteps;
        if (statusText) statusText.textContent = '🧠 Analyse des résultats reçus...';
        scrollToBottom();
      } else if (type === 'text_delta') {
        accumulatedText += ev.delta || '';
        state.currentAccumulatedText = accumulatedText;
        if (contentContainer) {
          contentContainer.style.display = 'block';
          contentContainer.innerHTML = window.marked
            ? window.marked.parse(accumulatedText)
            : escapeHtml(accumulatedText).replace(/\n/g, '<br>');
          setupCodeBlockActions(contentContainer, { streaming: true });
        }
        scrollToBottom();
      } else if (type === 'cancelled') {
        clearInterval(timerInterval);
        setThinking(false);
        if (streamRow) streamRow.remove();

        const finalMsg = ev.assistant_message || {
          role: 'assistant',
          text: '*(Génération interrompue par l\'utilisateur)*',
          created_at: Date.now() / 1000,
          steps: collectedSteps,
        };
        if (!state.activeConversation.messages) {
          state.activeConversation.messages = [];
        }
        state.activeConversation.messages.push(finalMsg);
        el.messagesList.insertAdjacentHTML('beforeend', renderMessageHtml(finalMsg));
        setupCodeBlockActions(el.messagesList);
        scrollToBottom();
      } else if (type === 'finished') {
        clearInterval(timerInterval);
        setThinking(false);

        if (streamRow) streamRow.remove();

        if (ev.conversation) {
          state.activeConversation = ev.conversation;
          el.activeConvTitle.textContent = ev.conversation.title;
          updateConversationInList(ev.conversation);
        }

        if (ev.message) {
          state.activeConversation.messages.push(ev.message);
          el.messagesList.insertAdjacentHTML('beforeend', renderMessageHtml(ev.message));
          setupCodeBlockActions(el.messagesList);
        }
        updateContextGauge(state.activeConversation);
        scrollToBottom();
      } else if (type === 'error') {
        clearInterval(timerInterval);
        setThinking(false);
        if (statusText) {
          statusText.textContent = `❌ ${ev.error || 'Erreur inconnue'}`;
        }
        if (reasoningBox) {
          reasoningBox.style.borderColor = 'rgba(239, 68, 68, 0.4)';
        }
      }
    }

    clearInterval(timerInterval);
    setThinking(false);

  } catch (err) {
    clearInterval(timerInterval);
    if (err.name === 'AbortError') {
      setThinking(false);
      // Handled cleanly by cancelCurrentTurn()
      return;
    }
    console.warn('Send stream failed or connection interrupted:', err);

    // Attempt auto-recovery: check if backend is still processing or has completed
    try {
      const checkResp = await apiCall(`/api/conversations/${convId}`);
      if (checkResp && checkResp.conversation) {
        const activeTurn = checkResp.conversation.active_turn;
        if (activeTurn && activeTurn.is_running) {
          console.log('Turn is still active on backend, attempting stream reconnection...');
          if (streamRow) streamRow.remove();
          await subscribeToConversationStream(convId, activeTurn.accumulated_text || accumulatedText);
          return;
        }

        // If turn completed while connection blipped, load real completed conversation
        const lastMsg = checkResp.conversation.messages?.slice(-1)[0];
        if (lastMsg && lastMsg.role === 'assistant') {
          setThinking(false);
          if (streamRow) streamRow.remove();
          state.activeConversation = checkResp.conversation;
          updateChatView();
          return;
        }
      }
    } catch (recoveryErr) {
      console.warn('Auto-recovery check failed:', recoveryErr);
    }

    setThinking(false);
    if (streamRow) streamRow.remove();

    const errorMsg = {
      role: 'assistant',
      text: `⚠️ **Erreur lors de la communication avec l'assistant :**\n\n${err.message || 'network error'}\n\n*(Si le traitement était en cours, actualisez la page pour récupérer la réponse).*`,
      created_at: Date.now() / 1000,
    };
    state.activeConversation.messages.push(errorMsg);
    el.messagesList.insertAdjacentHTML('beforeend', renderMessageHtml(errorMsg));
    scrollToBottom();
  }
}

export async function cancelCurrentTurn() {
  if (!state.isThinking) return;
  const convId = state.activeConvId;
  console.log('Cancelling current turn for conversation:', convId);

  // 1. Abort client stream fetch immediately
  if (state.activeStreamAbortController) {
    try {
      state.activeStreamAbortController.abort();
    } catch (_) {}
  }

  // 2. Request backend to terminate running agy process
  if (convId) {
    try {
      fetch(`${INGRESS_PREFIX}api/conversations/${convId}/cancel`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      }).catch((err) => console.debug('Cancel API warning:', err));
    } catch (_) {}
  }

  // 3. Remove live reasoning UI and append cancelled message bubble
  const streamRow = document.getElementById(state.activeStreamRowId);
  if (streamRow) streamRow.remove();

  const partial = state.currentAccumulatedText ? state.currentAccumulatedText.trim() : '';
  const cancelNotice = '*(Génération interrompue par l\'utilisateur)*';
  const finalText = partial ? `${partial}\n\n${cancelNotice}` : cancelNotice;

  const cancelledMsg = {
    role: 'assistant',
    text: finalText,
    created_at: Date.now() / 1000,
    steps: state.currentCollectedSteps || [],
  };

  if (!state.activeConversation.messages) {
    state.activeConversation.messages = [];
  }
  state.activeConversation.messages.push(cancelledMsg);
  el.messagesList.insertAdjacentHTML('beforeend', renderMessageHtml(cancelledMsg));
  setupCodeBlockActions(el.messagesList);
  scrollToBottom();

  setThinking(false);
  el.promptInput.focus();
}

export function setThinking(active) {
  state.isThinking = active;
  el.thinkingIndicator.style.display = 'none';
  if (active) {
    el.btnSend.classList.add('btn-cancel');
    el.btnSend.disabled = false;
    el.btnSend.title = "Arrêter la réponse (Échap)";
    el.btnSend.setAttribute('aria-label', "Arrêter la réponse");
    el.btnSend.innerHTML = '⏹';
    if (el.inputHintText) {
      el.inputHintText.innerHTML = 'Appuyez sur <strong>Échap</strong> ou le bouton <strong>⏹</strong> pour arrêter la réponse';
    }
    scrollToBottom();
  } else {
    el.btnSend.classList.remove('btn-cancel');
    el.btnSend.disabled = false;
    el.btnSend.title = "Envoyer le message (Entrée)";
    el.btnSend.setAttribute('aria-label', "Envoyer le message");
    el.btnSend.innerHTML = '➤';
    if (el.inputHintText) {
      el.inputHintText.innerHTML = 'Astuce : <strong>Entrée</strong> pour envoyer, <strong>Maj + Entrée</strong> pour saut de ligne';
    }
  }
}
