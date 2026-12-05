/**
 * Re-attach to a turn still running in the background (after a reload or a conversation switch).
 */

import { INGRESS_PREFIX, apiCall } from './api.js';
import { getToolFriendlyName, renderMessageHtml, setupCodeBlockActions, updateChatView, updateContextGauge } from './chat.js';
import { updateConversationInList } from './conversations.js';
import { el, state } from './state.js';
import { cancelCurrentTurn, setThinking } from './stream.js';
import { escapeHtml, scrollToBottom } from './utils.js';

export async function attachActiveStream(convId, turnSnapshot) {
  if (document.getElementById(`active-stream-${convId}`)) return;

  setThinking(true);

  const streamRowId = `active-stream-${convId}`;
  const initialElapsed = turnSnapshot.elapsed_seconds || 0;
  const initialSteps = turnSnapshot.steps || [];
  const initialText = turnSnapshot.accumulated_text || '';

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
              <span id="${streamRowId}-timer" style="font-family: monospace; opacity: 0.85;">${initialElapsed.toFixed(1)}s</span>
              <button id="${streamRowId}-cancel-btn" class="btn-cancel-inline" title="Arrêter la réponse">⏹ Annuler</button>
            </div>
          </div>
          <div class="reasoning-body" id="${streamRowId}-steps">
            <div class="reasoning-step-item done">
              <span class="reasoning-step-icon">🔍</span>
              <span class="reasoning-step-text">Reprise de la réflexion en cours...</span>
            </div>
            ${initialSteps.map((st, i) => {
              const name = getToolFriendlyName(st.tool, st.parameters);
              const durStr = st.duration ? `<span class="reasoning-step-badge">${st.duration.toFixed(2)}s</span>` : '';
              return `
                <div class="reasoning-step-item ${st.state === 'running' ? 'active' : 'done'}" id="${streamRowId}-tool-${i}">
                  <span class="reasoning-step-icon">⚡</span>
                  <span class="reasoning-step-text"><strong>${escapeHtml(st.tool)}</strong> : ${escapeHtml(name)} ${durStr}</span>
                </div>
              `;
            }).join('')}
          </div>
        </div>
        <div id="${streamRowId}-content" class="live-content" style="${initialText ? 'display: block;' : 'display: none;'} margin-top: 8px;">
          ${initialText ? (window.marked ? window.marked.parse(initialText) : escapeHtml(initialText)) : ''}
        </div>
      </div>
    </div>
  `;

  el.messagesList.insertAdjacentHTML('beforeend', streamRowHtml);
  scrollToBottom();

  state.activeStreamAbortController = new AbortController();
  state.activeStreamRowId = streamRowId;
  state.currentAccumulatedText = initialText;
  state.currentCollectedSteps = initialSteps;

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

  const startEpoch = (turnSnapshot.started_at ? turnSnapshot.started_at * 1000 : Date.now() - initialElapsed * 1000);
  const timerInterval = setInterval(() => {
    const elapsed = ((Date.now() - startEpoch) / 1000).toFixed(1);
    if (timerText) timerText.textContent = `${elapsed}s`;
  }, 100);

  let accumulatedText = initialText;

  try {
    const url = `${INGRESS_PREFIX}api/conversations/${convId}/stream`;
    const response = await fetch(url, {
      headers: { 'Accept': 'text/event-stream' },
      signal: state.activeStreamAbortController.signal,
    });

    if (!response.ok) {
      clearInterval(timerInterval);
      setThinking(false);
      const refreshed = await apiCall(`/api/conversations/${convId}`);
      if (refreshed.conversation) {
        state.activeConversation = refreshed.conversation;
        updateChatView();
      }
      return;
    }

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
              handleEvent(event);
            } catch (parseErr) {}
          }
        }
      }
    }

    function handleEvent(ev) {
      if (ev.type === 'status') {
        if (statusText) statusText.textContent = ev.message || 'Réflexion en cours...';
      } else if (ev.type === 'tool_start') {
        const friendly = getToolFriendlyName(ev.tool, ev.parameters);
        if (statusText) statusText.textContent = `⚡ Exécution : ${ev.tool}...`;
        if (stepsContainer) {
          stepsContainer.insertAdjacentHTML(
            'beforeend',
            `<div class="reasoning-step-item active" id="${streamRowId}-tool-${ev.step_index || Date.now()}">
              <span class="reasoning-step-icon">⚡</span>
              <span class="reasoning-step-text"><strong>${escapeHtml(ev.tool)}</strong> : ${escapeHtml(friendly)}</span>
            </div>`
          );
          scrollToBottom();
        }
      } else if (ev.type === 'tool_end') {
        const durStr = ev.duration ? `${ev.duration.toFixed(2)}s` : '';
        const stepEl = document.getElementById(`${streamRowId}-tool-${ev.step_index || ''}`);
        if (stepEl) {
          stepEl.className = 'reasoning-step-item done';
          if (durStr) stepEl.insertAdjacentHTML('beforeend', `<span class="reasoning-step-badge">${durStr}</span>`);
        }
        if (statusText) statusText.textContent = '🧠 Analyse des résultats reçus...';
        scrollToBottom();
      } else if (ev.type === 'text_delta') {
        accumulatedText += ev.delta || '';
        if (contentContainer) {
          contentContainer.style.display = 'block';
          contentContainer.innerHTML = window.marked
            ? window.marked.parse(accumulatedText)
            : escapeHtml(accumulatedText).replace(/\n/g, '<br>');
          setupCodeBlockActions(contentContainer, { streaming: true });
        }
        scrollToBottom();
      } else if (ev.type === 'finished') {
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
      } else if (ev.type === 'cancelled') {
        clearInterval(timerInterval);
        setThinking(false);
        if (streamRow) streamRow.remove();
        const msg = ev.assistant_message || {
          role: 'assistant',
          text: '*(Génération interrompue par l\'utilisateur)*',
          created_at: Date.now() / 1000,
          steps: initialSteps,
        };
        if (!state.activeConversation.messages) {
          state.activeConversation.messages = [];
        }
        state.activeConversation.messages.push(msg);
        el.messagesList.insertAdjacentHTML('beforeend', renderMessageHtml(msg));
        setupCodeBlockActions(el.messagesList);
        scrollToBottom();
      } else if (ev.type === 'error') {
        clearInterval(timerInterval);
        setThinking(false);
        if (statusText) statusText.textContent = `❌ ${ev.error || 'Erreur'}`;
      }
    }

    clearInterval(timerInterval);
    setThinking(false);
  } catch (err) {
    clearInterval(timerInterval);
    setThinking(false);
    if (err.name === 'AbortError') return;
    console.debug('attachActiveStream notice:', err);
  }
}
