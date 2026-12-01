/**
 * Conversation list: load, render, select, create, rename, delete.
 */

import { apiCall } from './api.js';
import { updateChatView } from './chat.js';
import { closeDrawer } from './drawer.js';
import { attachActiveStream } from './reconnect.js';
import { el, state } from './state.js';
import { escapeHtml } from './utils.js';

// ==========================================================================
// Date Grouping Helper
// ==========================================================================
export function groupConversationsByDate(convs) {
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const yesterday = today - 86400000;
  const sevenDaysAgo = today - (6 * 86400000);

  const groups = {
    today: { title: "Aujourd'hui", items: [] },
    yesterday: { title: 'Hier', items: [] },
    last7Days: { title: '7 derniers jours', items: [] },
    older: { title: 'Plus ancien', items: [] },
  };

  convs.forEach((conv) => {
    const ts = conv.updated_at ? conv.updated_at * 1000 : Date.now();
    if (ts >= today) {
      groups.today.items.push(conv);
    } else if (ts >= yesterday) {
      groups.yesterday.items.push(conv);
    } else if (ts >= sevenDaysAgo) {
      groups.last7Days.items.push(conv);
    } else {
      groups.older.items.push(conv);
    }
  });

  return Object.values(groups).filter((g) => g.items.length > 0);
}

// ==========================================================================
// Conversations Rendering & Management
// ==========================================================================
export async function loadConversations(selectLast = true) {
  try {
    const data = await apiCall('/api/conversations');
    state.conversations = data.conversations || [];
    renderDrawerConversations();

    const savedConvId = localStorage.getItem('chassitant_active_conv');
    if (state.conversations.length > 0) {
      let targetId = savedConvId || state.activeConvId;
      const exists = state.conversations.some((c) => c.id === targetId);
      if (exists && targetId) {
        await selectConversation(targetId);
      } else {
        await selectConversation(state.conversations[0].id);
      }
    } else {
      // Create an initial conversation automatically and make it the active one,
      // otherwise the first message would create a second conversation.
      const initial = await createNewConversation('Nouvelle conversation', false);
      if (initial) await selectConversation(initial.id);
    }
  } catch (err) {
    console.error('Error loading conversations:', err);
    el.drawerContent.innerHTML = `
      <div style="color: var(--color-danger); padding: 16px; font-size: 12px; text-align: center;">
        Erreur chargement : ${escapeHtml(err.message)}
      </div>
    `;
  }
}

export function renderDrawerConversations() {
  const filter = (el.searchInput.value || '').trim().toLowerCase();
  let convs = state.conversations;

  if (filter) {
    convs = convs.filter((c) => (c.title || '').toLowerCase().includes(filter));
  }

  if (convs.length === 0) {
    el.drawerContent.innerHTML = `
      <div style="color: var(--text-muted); padding: 24px 10px; font-size: 12.5px; text-align: center;">
        ${filter ? 'Aucune discussion trouvée' : 'Aucune discussion'}
      </div>
    `;
    return;
  }

  const groups = groupConversationsByDate(convs);
  el.drawerContent.innerHTML = '';

  groups.forEach((group) => {
    const groupEl = document.createElement('div');
    groupEl.className = 'conv-group';

    const titleEl = document.createElement('div');
    titleEl.className = 'conv-group-title';
    titleEl.textContent = group.title;
    groupEl.appendChild(titleEl);

    group.items.forEach((conv) => {
      const itemEl = document.createElement('div');
      itemEl.className = `conv-item ${conv.id === state.activeConvId ? 'active' : ''}`;
      itemEl.dataset.id = conv.id;

      itemEl.innerHTML = `
        <div class="conv-item-left">
          <span class="conv-icon">💬</span>
          <span class="conv-title">${escapeHtml(conv.title || 'Discussion sans titre')}</span>
        </div>
        <div class="conv-actions">
          <button class="btn-icon-action rename" title="Renommer">✏️</button>
          <button class="btn-icon-action delete" title="Supprimer">🗑️</button>
        </div>
      `;

      itemEl.querySelector('.conv-item-left').addEventListener('click', () => {
        selectConversation(conv.id);
        if (window.innerWidth <= 768) {
          closeDrawer();
        }
      });

      itemEl.querySelector('.rename').addEventListener('click', (e) => {
        e.stopPropagation();
        promptRenameConversation(conv.id, conv.title);
      });

      itemEl.querySelector('.delete').addEventListener('click', (e) => {
        e.stopPropagation();
        confirmDeleteConversation(conv.id, conv.title);
      });

      groupEl.appendChild(itemEl);
    });

    el.drawerContent.appendChild(groupEl);
  });
}

export async function selectConversation(convId) {
  state.activeConvId = convId;
  localStorage.setItem('chassitant_active_conv', convId);
  renderDrawerConversations();

  try {
    const data = await apiCall(`/api/conversations/${convId}`);
    // Another conversation was selected while this one was loading: a late
    // response must not overwrite the view (messages would go to the wrong thread).
    if (state.activeConvId !== convId) return;
    state.activeConversation = data.conversation;
    updateChatView();

    // If this conversation has an active background turn, attach live stream!
    if (data.conversation.active_turn && data.conversation.active_turn.is_running) {
      attachActiveStream(convId, data.conversation.active_turn);
    }
  } catch (err) {
    console.error(`Error loading conversation ${convId}:`, err);
  }
}

export async function createNewConversation(title = 'Nouvelle conversation', select = true) {
  try {
    const data = await apiCall('/api/conversations', {
      method: 'POST',
      body: JSON.stringify({ title }),
    });
    const newConv = data.conversation;
    state.conversations.unshift(newConv);
    renderDrawerConversations();
    if (select) {
      await selectConversation(newConv.id);
      el.promptInput.focus();
      if (window.innerWidth <= 768) {
        closeDrawer();
      }
    }
    return newConv;
  } catch (err) {
    alert(`Erreur lors de la création de la discussion : ${err.message}`);
  }
}

export async function promptRenameConversation(convId, currentTitle) {
  const newTitle = prompt('Nouveau titre de la discussion :', currentTitle);
  if (!newTitle || newTitle.trim() === '' || newTitle === currentTitle) return;

  try {
    await apiCall(`/api/conversations/${convId}`, {
      method: 'PATCH',
      body: JSON.stringify({ title: newTitle.trim() }),
    });

    const conv = state.conversations.find((c) => c.id === convId);
    if (conv) conv.title = newTitle.trim();
    if (state.activeConvId === convId) {
      el.activeConvTitle.textContent = newTitle.trim();
    }
    renderDrawerConversations();
  } catch (err) {
    alert(`Erreur de renommage : ${err.message}`);
  }
}

export async function confirmDeleteConversation(convId, title) {
  if (!confirm(`Supprimer définitivement la conversation "${title}" ?`)) return;

  try {
    await apiCall(`/api/conversations/${convId}`, {
      method: 'DELETE',
    });

    state.conversations = state.conversations.filter((c) => c.id !== convId);
    if (state.activeConvId === convId) {
      state.activeConvId = state.conversations.length > 0 ? state.conversations[0].id : null;
      if (state.activeConvId) {
        await selectConversation(state.activeConvId);
      } else {
        await createNewConversation('Nouvelle conversation', true);
      }
    } else {
      renderDrawerConversations();
    }
  } catch (err) {
    alert(`Erreur de suppression : ${err.message}`);
  }
}

export function updateConversationInList(conv) {
  const convIdx = state.conversations.findIndex((c) => c.id === conv.id);
  if (convIdx !== -1) {
    state.conversations[convIdx] = conv;
  } else {
    state.conversations.unshift(conv);
  }
  renderDrawerConversations();
}
