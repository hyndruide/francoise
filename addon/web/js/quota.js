/**
 * Provider quotas and RTK statistics.
 */

import { apiCall } from './api.js';
import { el, state } from './state.js';
import { escapeHtml } from './utils.js';

export async function loadProviderQuotas() {
  try {
    const data = await apiCall('/api/providers/quota');
    if (!data || !data.success) return;

    state.activeQuota = data.quota || {};
    state.allQuotas = data.all_quotas || {};
    updateQuotaUi();
  } catch (e) {
    console.debug('Failed to load provider quotas:', e);
  }
}

export async function loadRtkStatus() {
  if (!el.rtkStatusBadge || !el.rtkStatusContent) return;
  try {
    const data = await apiCall('/api/rtk/status');
    if (!data || !data.success) {
      el.rtkStatusBadge.textContent = 'Non configuré';
      el.rtkStatusBadge.className = 'auth-status-tag';
      return;
    }

    if (!data.installed) {
      el.rtkStatusBadge.textContent = 'Non installé';
      el.rtkStatusBadge.className = 'auth-status-tag';
      el.rtkStatusContent.innerHTML = `
        <p style="margin: 0; color: var(--text-secondary);">Le binaire <code>rtk</code> (Rust Token Killer) sera actif dès le redémarrage ou la prochaine mise à jour de l'add-on.</p>
      `;
      return;
    }

    const s = data.summary || {};
    const cmds = s.total_commands || 0;
    const saved = s.total_saved || 0;
    const pct = (s.avg_savings_pct || 0).toFixed(1);

    el.rtkStatusBadge.textContent = 'Actif';
    el.rtkStatusBadge.className = 'auth-status-tag ok';
    el.rtkStatusContent.innerHTML = `
      <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 6px;">
        <div style="background: rgba(0,0,0,0.25); padding: 8px; border-radius: 6px;">
          <span style="font-size: 11px; color: var(--text-muted); display: block;">Commandes traitées</span>
          <strong style="color: #60a5fa; font-size: 14px;">${cmds}</strong>
        </div>
        <div style="background: rgba(0,0,0,0.25); padding: 8px; border-radius: 6px;">
          <span style="font-size: 11px; color: var(--text-muted); display: block;">Tokens économisés</span>
          <strong style="color: #34d399; font-size: 14px;">${saved.toLocaleString()} <span style="font-size: 11px; font-weight: normal; color: var(--text-secondary);">(~${pct}%)</span></strong>
        </div>
      </div>
      <p style="margin: 8px 0 0 0; font-size: 11.5px; color: var(--text-muted);">
        ⚡ Filtre proxy transparent en Rust (&lt; 10 ms). Intercepte et compresse automatiquement les commandes <code>git</code>, <code>pytest</code>, <code>docker</code>, et lectures de fichiers.
      </p>
    `;
  } catch (e) {
    console.debug('Failed to load RTK status:', e);
  }
}

export function updateQuotaUi() {
  const q = state.activeQuota;
  if (!q || !el.topbarQuotaBadge) return;

  const pid = q.provider || state.activeProviderId || 'agy';
  let icon = '🔋';
  let label = 'Forfait';

  if (pid === 'codex') {
    icon = '🟢';
    if (q.quota_5h_percent !== null && q.quota_5h_percent !== undefined) {
      label = `ChatGPT: 5h ${q.quota_5h_percent}% • Semaine ${q.quota_week_percent || 100}%`;
    } else {
      label = 'ChatGPT Plus/Pro';
    }
  } else if (pid === 'agy') {
    icon = '🟣';
    label = q.is_authenticated ? 'Google: Inclus' : 'Google: Déconnecté';
  } else if (pid === 'groq') {
    icon = '⚡';
    label = 'Groq: Gratuit';
  } else if (pid === 'openrouter') {
    icon = '🌐';
    label = q.credits_remaining !== undefined ? `Crédits: $${q.credits_remaining}` : 'OpenRouter';
  } else if (pid === 'ollama') {
    icon = '🦙';
    label = 'Ollama: Local';
  } else if (pid === 'anthropic') {
    icon = '🟠';
    label = q.is_authenticated ? 'Claude: à l\'usage' : 'Claude: clé manquante';
  } else if (pid === 'gemini') {
    icon = '🔷';
    label = q.is_authenticated ? 'Gemini: à l\'usage' : 'Gemini: clé manquante';
  } else if (pid === 'custom') {
    icon = '🧩';
    label = q.is_authenticated ? 'API personnalisée' : 'API non configurée';
  }

  if (el.topbarQuotaIcon) el.topbarQuotaIcon.textContent = icon;
  if (el.topbarQuotaText) el.topbarQuotaText.textContent = label;
  el.topbarQuotaBadge.style.display = 'inline-flex';
  el.topbarQuotaBadge.title = `Forfait & Quota compte IA (${q.display_name || pid}) :\n${q.summary || 'Actif'}\n(Cliquez pour détails)`;

  if (el.drawerQuotaIcon) el.drawerQuotaIcon.textContent = icon;
  if (el.drawerQuotaText) el.drawerQuotaText.textContent = label;
  if (el.drawerQuotaPill) {
    el.drawerQuotaPill.title = `Forfait & Quota (${q.display_name || pid}) : ${q.summary || 'Actif'}\n(Cliquez pour détails)`;
  }

  if (el.mobileQuotaIcon) el.mobileQuotaIcon.textContent = icon;
  if (el.mobileQuotaText) {
    let mobileShort = label;
    if (pid === 'agy') mobileShort = q.is_authenticated ? 'Google Inclus' : 'Non connecté';
    else if (pid === 'codex') mobileShort = q.quota_5h_percent !== null && q.quota_5h_percent !== undefined ? `5h: ${q.quota_5h_percent}%` : 'ChatGPT';
    el.mobileQuotaText.textContent = mobileShort;
  }
  if (el.mobileQuotaPill) {
    el.mobileQuotaPill.title = `Forfait & Quota (${q.display_name || pid}) : ${q.summary || 'Actif'}`;
  }

  // Update settings modal card if present
  if (el.providerQuotaCard && el.providerQuotaContent) {
    if (el.providerQuotaIcon) el.providerQuotaIcon.textContent = icon;
    if (el.providerQuotaBadge) {
      el.providerQuotaBadge.textContent = q.is_authenticated ? 'Connecté' : 'Non connecté';
      el.providerQuotaBadge.className = q.is_authenticated ? 'auth-status-tag ok' : 'auth-status-tag danger';
    }

    if (!q.is_authenticated) {
      el.providerQuotaContent.innerHTML = `
        <div><strong>Plan :</strong> Non connecté</div>
        <div style="margin-top: 4px; color: var(--text-muted);">${escapeHtml(q.summary || 'Veuillez vous connecter pour activer ce fournisseur.')}</div>
      `;
      return;
    }

    let extraHtml = '';
    if (pid === 'codex') {
      const h5 = q.quota_5h_percent !== null && q.quota_5h_percent !== undefined ? `${q.quota_5h_percent}% libre` : 'Actif';
      const sem = q.quota_week_percent !== null && q.quota_week_percent !== undefined ? `${q.quota_week_percent}% libre` : 'Actif';
      extraHtml = `
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin: 8px 0;">
          <div style="background: rgba(0,0,0,0.25); padding: 8px; border-radius: 6px;">
            <span style="font-size: 11px; color: var(--text-muted); display: block;">⏳ Quota 5 heures (Burst)</span>
            <strong style="color: #34d399; font-size: 14px;">${escapeHtml(h5)}</strong>
          </div>
          <div style="background: rgba(0,0,0,0.25); padding: 8px; border-radius: 6px;">
            <span style="font-size: 11px; color: var(--text-muted); display: block;">📅 Quota Semaine</span>
            <strong style="color: #34d399; font-size: 14px;">${escapeHtml(sem)}</strong>
          </div>
        </div>
        <div style="font-size: 11.5px; margin-top: 6px; display: flex; flex-direction: column; gap: 4px;">
          <div>🔗 Suivi de l'utilisation : <a href="${q.quota_url || 'https://chatgpt.com/settings/usage?tab=overview'}" target="_blank" style="color: #60a5fa; text-decoration: underline;">chatgpt.com/settings/usage</a></div>
          <div>📈 Statistiques détaillées Cloud : <a href="${q.analytics_url || 'https://chatgpt.com/codex/cloud/settings/analytics'}" target="_blank" style="color: #60a5fa; text-decoration: underline;">chatgpt.com/codex/cloud/settings/analytics</a></div>
        </div>
      `;
    } else if (pid === 'agy') {
      extraHtml = `
        <div style="background: rgba(0,0,0,0.25); padding: 8px; border-radius: 6px; margin: 8px 0;">
          <span style="font-size: 11px; color: var(--text-muted); display: block;">Compte Google actif</span>
          <strong style="color: #a78bfa; font-size: 13px;">${escapeHtml(q.account || 'Connecté')}</strong>
          <p style="margin: 4px 0 0 0; font-size: 11px; color: var(--text-secondary);">Accès illimité aux modèles Gemini et Claude selon votre quota Google (politique fair-use, sans décompte horaire 5h/semaine).</p>
        </div>
      `;
    } else if (pid === 'openrouter') {
      extraHtml = `
        <div style="background: rgba(0,0,0,0.25); padding: 8px; border-radius: 6px; margin: 8px 0;">
          <span style="font-size: 11px; color: var(--text-muted); display: block;">Solde de crédits OpenRouter</span>
          <strong style="color: #60a5fa; font-size: 14px;">$${escapeHtml(String(q.credits_remaining || '0'))}</strong>
        </div>
      `;
    }

    el.providerQuotaContent.innerHTML = `
      <div><strong>Plan :</strong> ${escapeHtml(q.plan || 'Standard')}</div>
      <div style="margin-top: 2px;">${escapeHtml(q.summary || '')}</div>
      ${extraHtml}
      ${q.note ? `<div style="margin-top: 6px; font-size: 11px; color: var(--text-muted); font-style: italic;">ℹ️ ${escapeHtml(q.note)}</div>` : ''}
    `;
  }
}
