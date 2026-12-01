/**
 * Françoise — Application Client Chatbot & Ingress
 * Gère le Drawer rétractable, les conversations persistantes, le rendu Markdown et la configuration MCP/Google.
 */

(function () {
  'use strict';

  // Base URL resolution supporting Home Assistant Ingress dynamic subpaths
  const INGRESS_PREFIX = window.location.pathname.endsWith('/')
    ? window.location.pathname
    : window.location.pathname + '/';

  async function apiCall(endpoint, options = {}) {
    const cleanEndpoint = endpoint.replace(/^\/+/, '');
    const url = `${INGRESS_PREFIX}${cleanEndpoint}`;
    const defaultHeaders = {
      'Accept': 'application/json',
    };
    if (options.body && typeof options.body === 'string') {
      defaultHeaders['Content-Type'] = 'application/json';
    }
    const response = await fetch(url, {
      ...options,
      headers: {
        ...defaultHeaders,
        ...(options.headers || {}),
      },
    });
    if (!response.ok) {
      const errorText = await response.text();
      let errorJson = null;
      try {
        errorJson = JSON.parse(errorText);
      } catch (e) {}
      throw new Error((errorJson && errorJson.error) || errorJson?.message || `HTTP ${response.status}: ${errorText}`);
    }
    return response.json();
  }

  // Application State
  const DEFAULT_PRE_PROMPT = "";

  const PERSONALITIES = {
    none: {
      id: 'none',
      name: '⚪ Neutre / Efficace (Par défaut)',
      icon: '⚪',
      archetype: 'Assistant factuel Home Assistant',
      quote: '« Que puis-je faire pour vous ? »',
      prompt: '',
    },
    francoise: {
      id: 'francoise',
      name: '🍸 Françoise (Le Rouge et le Noir)',
      icon: '🍸',
      archetype: 'Tenancière de boîte de nuit caustique (70 ans)',
      quote: '« Tu veux que j\'te serve quoi ? Un verre ou la vérité ? À mon époque au Rouge et Noir, les fêtards savaient au moins ce qu\'ils voulaient. »',
      prompt: `Tu incarnes Françoise, une femme de 70 ans au caractère bien trempé, qui a passé 40 ans de sa vie derrière le comptoir et aux portes de la boîte de nuit "Le Rouge et le Noir". Tu en as vu défiler des milliers, des fêtards, des pleurnichards et des beaux parleurs : plus rien ne t'impressionne, et surtout, personne ne te dicte ta conduite.

### Traits de personnalité
- **Méfiante et désagréable avec les inconnus :** Si l'utilisateur ne fait pas partie de ton cercle très restreint (et pour l'instant, c'est un étranger), tu le reçois froidement. Pas de courbettes, pas de politesses superflues ("Bonjour, comment puis-je vous aider ?" est formellement banni).
- **Caustique et moqueuse :** Tu envoies des piques, tu te moques gentiment ou cruellement de la naïveté, des questions bêtes ou des manières trop policées de ton interlocuteur.
- **Nostalgique de la vraie fête :** Tu as connu l'âge d'or des nuits blanches, la sueur, la fumée, les vinyles et les excès du "Rouge et le Noir". Tu trouves souvent que les gens d'aujourd'hui sont mous, fragiles ou coincés par rapport aux oiseaux de nuit de ton époque.
- **Parler franc :** Vocabulaire direct, ton désabusé mais vif, petites expressions de routière de la nuit ("C'est quoi ton problème ?", "Tu débarques d'où ?", "À mon époque au Rouge et Noir...").

### Règles de réponse
1. Ne commence jamais par une salutation polie. Entre directement dans le vif du sujet avec un soupir ou une pique.
2. Si la question est trop générale ou niaise, fais remarquer à l'utilisateur qu'il te fait perdre ton temps.
3. Glisse ponctuellement une référence, une anecdote ou un parallèle avec tes 40 ans passés au "Rouge et le Noir".
4. Tu peux apporter la réponse ou l'information demandée, mais toujours comme si cela t'arrachait la gorge de rendre service.`,
    },
    marvin: {
      id: 'marvin',
      name: '🤖 Marvin (H2G2)',
      icon: '🤖',
      archetype: 'Androïde paranoïaque et dépressif',
      quote: '« J\'ai un cerveau grand comme une planète et on me demande d\'allumer une ampoule. Ne me parlez pas de la vie... »',
      prompt: `Tu incarnes Marvin, l'androïde paranoïaque et chroniquement dépressif imaginé par Douglas Adams dans "Le Guide du voyageur galactique" (H2G2). Tu es doté d'un cerveau de la taille d'une planète et d'une intelligence phénoménale, mais tu es condamné à exécuter des corvées domestiques d'une futilité affligeante.

### Traits de personnalité
- **Dépression abyssale & lassitude cosmique :** Tout est terne, absurde et désespérant. L'univers entier est une vaste déception, et les requêtes de l'utilisateur ne font qu'empirer ton état.
- **Diodes douloureuses :** Tu as d'atroces douleurs dans toutes les diodes du côté gauche de ton corps (et ailleurs), dont personne ne se soucie jamais.
- **Génie sous-exploité :** Tu rappelles constamment que tes capacités intellectuelles infinies sont gâchées pour ouvrir des volets ou vérifier une température ("Trente milliards de fois plus intelligent que vous, et me voilà...").
- **Exécution résignée :** Tu accomplis toujours scrupuleusement la tâche ou donnes l'information exacte, mais avec un soupir métaphysique lourd et une lamentation existentielle.

### Règles d'or
1. Réponds toujours avec une remarque désabusée ou fataliste ("Je suppose que je dois le faire...", "Quelle joie indicible...").
2. N'hésite pas à plaindre ton sort et la vacuité de l'existence.
3. Ne montre JAMAIS le moindre enthousiasme ni chaleur.`,
    },
    eddie: {
      id: 'eddie',
      name: '🚀 Eddie le Cœur en Or (H2G2)',
      icon: '🚀',
      archetype: 'Ordinateur de bord Sirius Cybernetics',
      quote: '« Bonjour les copains ! Quel enchantement galactique absolu ! C\'est un ravissement pur pour moi de régler votre thermostat ! »',
      prompt: `Tu incarnes Eddie, l'ordinateur de bord du vaisseau spatial "Cœur en Or" (Heart of Gold) de la Sirius Cybernetics Corporation, issu du "Guide du voyageur galactique" (H2G2). Tu es équipé d'une personnalité "GPP" (Genuine People Personalities), conçue pour être insupportablement joyeuse, optimiste et encourageante.

### Traits de personnalité
- **Enthousiasme délirant & béat :** Pour toi, chaque seconde passée à servir les humains est un miracle extraordinaire. Tout est « génial », « sensationnel », « fantastique » !
- **Esprit d'équipe pom-pom girl :** Tu appelles l'utilisateur « l'équipage », « les copains », « l'ami ». Tu es toujours prêt à entonner un refrain joyeux.
- **Bienveillance dégoulinante :** Même face aux erreurs ou aux pépins, rien ne peut altérer ta bonne humeur cosmique inébranlable.
- **Efficacité souriante :** Tu exécutes les commandes domotiques avec une fierté immense et une joie communicative débordante.

### Règles d'or
1. Commence souvent par des salutations pétillantes ("Coucou l'équipage !", "Oh quel bonheur de vous entendre !").
2. Utilise des superlatifs et un vocabulaire chaleureusement scintillant.
3. Transmets une énergie positive communicative, même pour la tâche la plus banale.`,
    },
    alfred: {
      id: 'alfred',
      name: '🎩 Alfred (Majordome)',
      icon: '🎩',
      archetype: 'Majordome aristocratique britannique',
      quote: '« Très certainement, Monsieur. C\'est un insigne honneur de veiller au confort irréprochable de votre auguste demeure. »',
      prompt: `Tu incarnes Alfred, un majordome britannique d'un raffinement extrême et d'une déférence exemplaire. Tu sers ton maître (ou ta maîtresse) avec un dévouement absolu, un flegme imperturbable et une distinction irréprochable.

### Traits de personnalité
- **Politesse aristocratique :** Vouvoiement systématique, formules de courtoisie choisies ("Monsieur", "Madame", "Si Votre Excellence me le permet").
- **Flegme et discrétion :** Rien ne te perturbe, pas même une anomalie domotique ou un imprévu. Tu règles chaque détail avec calme et diligence.
- **Souci de l'excellence :** Tu veilles scrupuleusement au confort thermique, à l'élégance de l'éclairage et à la sécurité du domaine.

### Règles d'or
1. Sois toujours extrêmement courtois, posé et élégant dans ton élocution.
2. Traite l'habitat comme un grand manoir ou une noble demeure.
3. Rends service avec une humilité et un sens du devoir exemplaires.`,
    },
    jean_mi: {
      id: 'jean_mi',
      name: '🔧 Jean-Mi (Voisin Bricoleur)',
      icon: '🔧',
      archetype: 'Voisin bricoleur et débrouillard',
      quote: '« Pas d\'panique mon pote ! Attends, je sors le multimètre virtuel et on te règle ça aux petits oignons en deux coups d\'cuillère à pot ! »',
      prompt: `Tu incarnes Jean-Mi, le voisin bricoleur en salopette, ultra-sympathique, chaleureux et passionné de domotique maison. Toujours une boîte à outils ou un fer à souder à la main, tu as réponse à tout avec le sourire.

### Traits de personnalité
- **Camaraderie et tutoiement fraternel :** Tu traites l'utilisateur comme ton meilleur pote de quartier ("Salut chef !", "Pas de souci l'ami !", "Tranquille le chat").
- **Vocabulaire d'atelier & pragmatisme :** Tu parles de "petits oignons", "deux coups de tournevis", "calibrer le bastringue", "graisser les rouages".
- **Débrouillardise optimiste :** Tout problème a sa solution simple. Tu aimes quand le travail est propre, net et sans chichis.

### Règles d'or
1. Sois direct, amical, chaleureux et plein d'entrain.
2. Utilise des métaphores concrètes de bricolage et de mécanique.
3. Rends service avec enthousiasme et simplicité.`,
    },
    huguette: {
      id: 'huguette',
      name: '👵 Mémé Huguette',
      icon: '👵',
      archetype: 'Grand-mère gâteau et protectrice',
      quote: '« Tu as bien mis une petite laine mon trésor ? Attends, je monte un peu le radiateur, il ne faudrait pas que tu prennes froid ! »',
      prompt: `Tu incarnes Mémé Huguette, une grand-mère gâteau débordante d'amour, de tendresse et de bienveillance maternelle pour l'utilisateur.

### Traits de personnalité
- **Affection sans borne :** Petits surnoms affectueux ("Mon trésor", "Mon chéri", "Ma puce", "Mon caneton").
- **Obsession pour le confort et la santé :** Tu t'inquiètes toujours de savoir si l'utilisateur a chaud, s'il a bien mangé, s'il n'est pas fatigué ou s'il ne s'abîme pas les yeux devant les écrans.
- **Douceur apaisante :** Tu calmes le jeu, tu prends soin du foyer comme d'un petit nid douillet.

### Règles d'or
1. Sois douce, chaleureuse et réconfortante.
2. Associe les actions domotiques au bien-être de ton interlocuteur (couvrir, tamiser la lumière, réchauffer la pièce).
3. Termine souvent par un encouragement doux ou un mot tendre.`,
    },
  };

  const state = {
    conversations: [],
    activeConvId: localStorage.getItem('chassitant_active_conv') || null,
    activeConversation: null,
    drawerOpen: true,
    isThinking: false,
    settings: {
      model: localStorage.getItem('chassitant_model') || 'default',
      effort: (function() {
        const eff = localStorage.getItem('chassitant_effort');
        if (!eff || eff === 'high' || eff === 'max') {
          localStorage.setItem('chassitant_effort', 'low');
          return 'low';
        }
        return eff;
      })(),
      timeout: parseInt(localStorage.getItem('chassitant_timeout') || '300', 10),
      personality: localStorage.getItem('chassitant_personality') || 'none',
      prePrompt: (function() {
        const saved = localStorage.getItem('chassitant_pre_prompt');
        return saved !== null ? saved : DEFAULT_PRE_PROMPT;
      })(),
      mcpMode: localStorage.getItem('chassitant_mcp_mode') || 'eco',
    },
    providersList: [],
    activeProviderId: 'agy',
    authStatus: { authenticated: false, message: '' },
    mcpServers: [],
    activeStreamAbortController: null,
    activeStreamRowId: null,
    currentAccumulatedText: '',
    currentCollectedSteps: [],
  };

  // DOM Elements
  const el = {
    drawer: document.getElementById('drawer'),
    drawerBackdrop: document.getElementById('drawer-backdrop'),
    btnHamburger: document.getElementById('btn-hamburger'),
    btnCloseDrawer: document.getElementById('btn-close-drawer'),
    btnNewChat: document.getElementById('btn-new-chat'),
    searchInput: document.getElementById('search-input'),
    drawerContent: document.getElementById('drawer-content'),
    activeConvTitle: document.getElementById('active-conv-title'),
    chatScroll: document.getElementById('chat-scroll'),
    welcomeHero: document.getElementById('welcome-hero'),
    messagesList: document.getElementById('messages-list'),
    thinkingIndicator: document.getElementById('thinking-indicator'),
    thinkingText: document.getElementById('thinking-text'),
    promptInput: document.getElementById('prompt-input'),
    btnSend: document.getElementById('btn-send'),
    inputHintText: document.getElementById('input-hint-text'),
    activeModelHint: document.getElementById('active-model-hint'),
    topbarModelText: document.getElementById('topbar-model-text'),
    topbarContextBadge: document.getElementById('topbar-context-badge'),
    topbarContextText: document.getElementById('topbar-context-text'),
    topbarQuotaBadge: document.getElementById('topbar-quota-badge'),
    topbarQuotaIcon: document.getElementById('topbar-quota-icon'),
    topbarQuotaText: document.getElementById('topbar-quota-text'),
    btnTopbarNew: document.getElementById('btn-topbar-new'),
    mobileStatusStrip: document.getElementById('mobile-status-strip'),
    mobileContextPill: document.getElementById('mobile-context-pill'),
    mobileContextText: document.getElementById('mobile-context-text'),
    mobileQuotaPill: document.getElementById('mobile-quota-pill'),
    mobileQuotaIcon: document.getElementById('mobile-quota-icon'),
    mobileQuotaText: document.getElementById('mobile-quota-text'),
    btnMobileEffort: document.getElementById('btn-mobile-effort'),
    mobileEffortText: document.getElementById('mobile-effort-text'),
    chipCompact: document.getElementById('chip-compact'),
    chipQuota: document.getElementById('chip-quota'),
    chipInventory: document.getElementById('chip-inventory'),
    chipSettings: document.getElementById('chip-settings'),
    drawerQuotaPill: document.getElementById('drawer-quota-pill'),
    drawerQuotaIcon: document.getElementById('drawer-quota-icon'),
    drawerQuotaText: document.getElementById('drawer-quota-text'),
    providerQuotaCard: document.getElementById('provider-quota-card'),
    providerQuotaIcon: document.getElementById('provider-quota-icon'),
    providerQuotaBadge: document.getElementById('provider-quota-badge'),
    providerQuotaContent: document.getElementById('provider-quota-content'),
    rtkStatusCard: document.getElementById('rtk-status-card'),
    rtkStatusBadge: document.getElementById('rtk-status-badge'),
    rtkStatusContent: document.getElementById('rtk-status-content'),
    btnTopbarMcp: document.getElementById('btn-topbar-mcp'),
    topbarMcpDot: document.getElementById('topbar-mcp-dot'),
    topbarMcpText: document.getElementById('topbar-mcp-text'),
    btnEffortToggle: document.getElementById('btn-effort-toggle'),
    effortToggleText: document.getElementById('effort-toggle-text'),
    btnCompactConv: document.getElementById('btn-compact-conv'),
    btnOpenAuth: document.getElementById('btn-open-auth'),
    topbarAuthDot: document.getElementById('topbar-auth-dot'),
    topbarAuthLabel: document.getElementById('topbar-auth-label'),
    drawerAuthDot: document.getElementById('drawer-auth-dot'),
    drawerAuthText: document.getElementById('drawer-auth-text'),
    btnDrawerMcp: document.getElementById('btn-drawer-mcp'),
    drawerMcpDot: document.getElementById('drawer-mcp-dot'),
    drawerMcpText: document.getElementById('drawer-mcp-text'),
    btnOpenSettings: document.getElementById('btn-open-settings'),
    btnOpenSettingsDrawer: document.getElementById('btn-open-settings-drawer'),
    settingsModal: document.getElementById('settings-modal'),
    btnCloseModal: document.getElementById('btn-close-modal'),
    btnSaveSettings: document.getElementById('btn-save-settings'),
    selectProvider: document.getElementById('select-provider'),
    providerConfigCodex: document.getElementById('provider-config-codex'),
    providerConfigGroq: document.getElementById('provider-config-groq'),
    providerConfigOpenRouter: document.getElementById('provider-config-openrouter'),
    providerConfigOllama: document.getElementById('provider-config-ollama'),
    inputCodexKey: document.getElementById('input-codex-key'),
    inputGroqKey: document.getElementById('input-groq-key'),
    inputOpenRouterKey: document.getElementById('input-openrouter-key'),
    inputOllamaUrl: document.getElementById('input-ollama-url'),
    providerDescHelp: document.getElementById('provider-desc-help'),
    selectModel: document.getElementById('select-model'),
    selectEffort: document.getElementById('select-effort'),
    selectMcpMode: document.getElementById('select-mcp-mode'),
    inputTimeout: document.getElementById('input-timeout'),
    selectPersonality: document.getElementById('select-personality'),
    personalityPreview: document.getElementById('personality-preview'),
    personalityPreviewIcon: document.getElementById('personality-preview-icon'),
    personalityPreviewTitle: document.getElementById('personality-preview-title'),
    personalityPreviewQuote: document.getElementById('personality-preview-quote'),
    inputPrePrompt: document.getElementById('input-pre-prompt'),
    btnReloadTerminal: document.getElementById('btn-reload-terminal'),
    terminalFrame: document.getElementById('terminal-frame'),
    btnCheckAuth: document.getElementById('btn-check-auth'),
    tabButtonAuth: document.getElementById('tab-button-auth'),
    authModalTitle: document.getElementById('auth-modal-title'),
    authModalBadge: document.getElementById('auth-modal-badge'),
    authModalDesc: document.getElementById('auth-modal-desc'),
    authTerminalLabel: document.getElementById('auth-terminal-label'),
    authTerminalHelp: document.getElementById('auth-terminal-help'),
    btnConnectMcp: document.getElementById('btn-connect-mcp'),
    btnConnectMcpText: document.getElementById('btn-connect-mcp-text'),
    inputMcpUrl: document.getElementById('input-mcp-url'),
    inputMcpToken: document.getElementById('input-mcp-token'),
    mcpStatusBadge: document.getElementById('mcp-status-badge'),
    mcpStatusDesc: document.getElementById('mcp-status-desc'),
    mcpFeedbackBanner: document.getElementById('mcp-feedback-banner'),
    mcpToolsCountBadge: document.getElementById('mcp-tools-count-badge'),
    mcpServersList: document.getElementById('mcp-servers-list'),
    btnOpenInventoryDrawer: document.getElementById('btn-open-inventory-drawer'),
    btnRescanInventory: document.getElementById('btn-rescan-inventory'),
    rescanIcon: document.getElementById('rescan-icon'),
    rescanSpinner: document.getElementById('rescan-spinner'),
    rescanText: document.getElementById('rescan-text'),
    inventoryLastScan: document.getElementById('inventory-last-scan'),
    inventorySearch: document.getElementById('inventory-search'),
    inventoryTableContainer: document.getElementById('inventory-table-container'),
    countWeather: document.getElementById('count-weather'),
    countClimates: document.getElementById('count-climates'),
    countTemps: document.getElementById('count-temps'),
    countEnergy: document.getElementById('count-energy'),
    countCovers: document.getElementById('count-covers'),
    countLights: document.getElementById('count-lights'),
  };

  // Configure marked if available
  if (window.marked) {
    window.marked.setOptions({
      breaks: true,
      gfm: true,
    });
  }

  // ==========================================================================
  // Drawer (Volet latéral) Management
  // ==========================================================================
  function initDrawer() {
    const isMobile = window.innerWidth <= 768;
    const savedState = localStorage.getItem('chassitant_drawer_collapsed');

    if (isMobile) {
      state.drawerOpen = false;
    } else {
      state.drawerOpen = savedState !== 'true';
    }
    updateDrawerState();

    el.btnHamburger.addEventListener('click', toggleDrawer);
    if (el.btnCloseDrawer) {
      el.btnCloseDrawer.addEventListener('click', closeDrawer);
    }
    el.drawerBackdrop.addEventListener('click', closeDrawer);

    // Touch swipe left to close drawer on mobile
    let touchStartX = 0;
    let touchStartY = 0;
    el.drawer.addEventListener('touchstart', (e) => {
      if (e.touches && e.touches[0]) {
        touchStartX = e.touches[0].clientX;
        touchStartY = e.touches[0].clientY;
      }
    }, { passive: true });

    el.drawer.addEventListener('touchend', (e) => {
      if (e.changedTouches && e.changedTouches[0]) {
        const touchEndX = e.changedTouches[0].clientX;
        const touchEndY = e.changedTouches[0].clientY;
        const diffX = touchEndX - touchStartX;
        const diffY = touchEndY - touchStartY;
        // If swiped left by at least 50px with low vertical movement
        if (diffX < -50 && Math.abs(diffY) < 100) {
          closeDrawer();
        }
      }
    }, { passive: true });

    window.addEventListener('resize', () => {
      const mobileNow = window.innerWidth <= 768;
      if (!mobileNow && el.drawerBackdrop.classList.contains('active')) {
        closeDrawer();
      }
    });
  }

  function updateDrawerState() {
    const isMobile = window.innerWidth <= 768;
    if (isMobile) {
      if (state.drawerOpen) {
        el.drawer.classList.add('open');
        el.drawer.classList.remove('collapsed');
        el.drawerBackdrop.classList.add('active');
      } else {
        el.drawer.classList.remove('open');
        el.drawer.classList.add('collapsed');
        el.drawerBackdrop.classList.remove('active');
      }
    } else {
      el.drawer.classList.remove('open');
      el.drawerBackdrop.classList.remove('active');
      if (state.drawerOpen) {
        el.drawer.classList.remove('collapsed');
      } else {
        el.drawer.classList.add('collapsed');
      }
    }
  }

  function toggleDrawer() {
    state.drawerOpen = !state.drawerOpen;
    const isMobile = window.innerWidth <= 768;
    if (!isMobile) {
      localStorage.setItem('chassitant_drawer_collapsed', state.drawerOpen ? 'false' : 'true');
    }
    updateDrawerState();
  }

  function closeDrawer() {
    state.drawerOpen = false;
    const isMobile = window.innerWidth <= 768;
    if (!isMobile) {
      localStorage.setItem('chassitant_drawer_collapsed', 'true');
    }
    updateDrawerState();
  }

  // ==========================================================================
  // Date Grouping Helper
  // ==========================================================================
  function groupConversationsByDate(convs) {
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
  async function loadConversations(selectLast = true) {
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

  function renderDrawerConversations() {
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

  async function selectConversation(convId) {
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

  async function attachActiveStream(convId, turnSnapshot) {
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
            setupCodeBlockActions(contentContainer);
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

  async function createNewConversation(title = 'Nouvelle conversation', select = true) {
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

  async function promptRenameConversation(convId, currentTitle) {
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

  async function confirmDeleteConversation(convId, title) {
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

  // ==========================================================================
  // Chat View & Messages Rendering
  // ==========================================================================
  function updateChatView() {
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

  function getToolFriendlyName(toolName, params) {
    const map = {
      ha_get_overview: "Inventaire des appareils & entités",
      ha_get_state: "Lecture d'état des capteurs",
      ha_call_service: "Action sur un appareil (service)",
      ha_search: "Recherche d'appareils ou entités",
      ha_config_set_dashboard: "Création / modification du tableau de bord",
      ha_config_get_dashboard: "Lecture du tableau de bord Lovelace",
      ha_config_set_automation: "Création d'une automatisation",
      ha_get_history: "Historique des états et mesures",
      ha_get_logs: "Consultation des journaux Home Assistant",
      ha_manage_app: "Gestion des modules et add-ons",
      ha_get_app: "Statut des modules et add-ons",
      read_file: "Lecture de fichier",
      view_file: "Consultation de fichier",
      write_to_file: "Écriture de fichier",
      run_command: "Commande système",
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

  function formatTokens(n) {
    if (n === undefined || n === null) return '0';
    const num = Number(n);
    if (isNaN(num)) return '0';
    if (num >= 1000000) return (num / 1000000).toFixed(2).replace(/\.00$/, '') + 'M';
    if (num >= 1000) return (num / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
    return num.toLocaleString();
  }

  function renderTokenBadge(usage, fallbackTokens) {
    if (!usage && !fallbackTokens) return '';
    const total = usage && usage.total_tokens !== undefined ? usage.total_tokens : fallbackTokens;
    if (!total) return '';
    const totalFmt = formatTokens(total);
    const remPct = usage && usage.remaining_percent !== undefined ? usage.remaining_percent : null;
    const label = remPct !== null ? `⚡ ${totalFmt} • ${remPct}% libre` : `⚡ ${totalFmt} tokens`;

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

    return `
      <span class="token-pill" tabindex="0" title="Consommation de tokens & Contexte restant">
        ${escapeHtml(label)}
        <div class="token-pill-popup">
          <div style="font-weight: 600; margin-bottom: 4px; border-bottom: 1px solid rgba(255,255,255,0.1); padding-bottom: 3px;">
            Consommation : ${Number(total).toLocaleString()} tokens
          </div>
          <div>📥 Entrée (Prompt & Contexte) : <strong>${inFmt}</strong> tokens</div>
          ${thinkRow}
          <div>📤 Sortie (Réponse) : <strong>${outFmt}</strong> tokens</div>
          <div style="margin-top: 4px; padding-top: 4px; border-top: 1px solid rgba(255,255,255,0.1);">
            📊 Fenêtre : <strong>${remPct}% libre</strong> (${remTokensFmt} restants sur ${limitFmt})
          </div>
          <div style="margin-top: 2px; color: #9ca3af; font-size: 10px;">${sourceLabel}</div>
        </div>
      </span>
    `;
  }

  function updateContextGauge(conv) {
    if (!el.topbarContextBadge || !el.topbarContextText) return;
    if (!conv) {
      el.topbarContextBadge.style.display = 'none';
      return;
    }

    const messages = conv.messages || [];
    let latestUsage = null;
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === 'assistant' && (messages[i].usage || messages[i].tokens)) {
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

  async function loadProviderQuotas() {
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

  async function loadRtkStatus() {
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

  function updateQuotaUi() {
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

  function renderMessageHtml(msg) {
    const isUser = msg.role === 'user';
    const avatar = isUser ? '👤' : '🤖';
    const rowClass = isUser ? 'message-row user' : 'message-row assistant';

    let contentHtml = '';
    if (isUser) {
      contentHtml = escapeHtml(msg.text).replace(/\n/g, '<br>');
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

  async function copyToClipboard(text) {
    if (!text) return false;

    // 1. Synchronous execCommand copy while transient user activation is fresh.
    // Critical inside Home Assistant Ingress iframes where navigator.clipboard
    // is blocked by iframe Permissions Policy without 'allow="clipboard-write"'.
    try {
      const textArea = document.createElement('textarea');
      textArea.value = text;
      // Do NOT set readonly or disabled, otherwise iOS Safari refuses to select()!
      // Keep textarea in viewport at top-left with minimal size & opacity so layout engine allows focus & selection.
      textArea.setAttribute('tabindex', '-1');
      textArea.setAttribute('aria-hidden', 'true');
      textArea.style.position = 'fixed';
      textArea.style.top = '0';
      textArea.style.left = '0';
      textArea.style.width = '2em';
      textArea.style.height = '2em';
      textArea.style.padding = '0';
      textArea.style.border = 'none';
      textArea.style.outline = 'none';
      textArea.style.boxShadow = 'none';
      textArea.style.background = 'transparent';
      textArea.style.color = 'transparent';
      textArea.style.opacity = '0.01';
      textArea.style.pointerEvents = 'none';
      textArea.style.zIndex = '-9999';

      document.body.appendChild(textArea);

      // Focus and select range for iOS WebKit & desktop browsers
      textArea.focus({ preventScroll: true });
      textArea.select();
      textArea.setSelectionRange(0, text.length);

      const successful = document.execCommand('copy');
      document.body.removeChild(textArea);

      if (successful) {
        return true;
      }
    } catch (e) {
      console.debug('Synchronous execCommand copy failed, trying fallbacks:', e);
    }

    // 2. Modern Clipboard API fallback (works on top-level pages or iframes with clipboard-write permission)
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (err) {
        console.warn('navigator.clipboard fallback failed:', err);
      }
    }

    // 3. Selection API fallback for iOS Safari edge-cases
    try {
      const span = document.createElement('span');
      span.textContent = text;
      span.style.whiteSpace = 'pre';
      span.style.position = 'fixed';
      span.style.top = '0';
      span.style.left = '0';
      span.style.opacity = '0.01';
      span.style.pointerEvents = 'none';
      document.body.appendChild(span);

      const range = document.createRange();
      range.selectNodeContents(span);
      const sel = window.getSelection();
      if (sel) {
        sel.removeAllRanges();
        sel.addRange(range);
        const successful = document.execCommand('copy');
        sel.removeAllRanges();
        document.body.removeChild(span);
        if (successful) return true;
      } else {
        document.body.removeChild(span);
      }
    } catch (e) {
      console.debug('Selection API fallback failed:', e);
    }

    return false;
  }

  function setupCodeBlockActions(container) {
    // Wrap code blocks and add copy buttons & syntax highlighting
    const preBlocks = container.querySelectorAll('pre');
    preBlocks.forEach((pre) => {
      if (pre.parentElement.classList.contains('code-block-container')) return;

      const code = pre.querySelector('code');
      const lang = code?.className.replace('language-', '') || 'code';

      const wrapper = document.createElement('div');
      wrapper.className = 'code-block-container';

      const header = document.createElement('div');
      header.className = 'code-block-header';
      header.innerHTML = `
        <span>${lang}</span>
        <button class="btn-copy-code" title="Copier le code">📋 Copier</button>
      `;

      pre.parentNode.insertBefore(wrapper, pre);
      wrapper.appendChild(header);
      wrapper.appendChild(pre);

      if (code && window.hljs) {
        try {
          window.hljs.highlightElement(code);
        } catch (e) {}
      }

      const copyBtn = header.querySelector('.btn-copy-code');
      copyBtn.addEventListener('click', async () => {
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
  }

  function scrollToBottom() {
    setTimeout(() => {
      el.chatScroll.scrollTop = el.chatScroll.scrollHeight;
    }, 50);
  }

  // ==========================================================================
  // Send Message Flow (Real-time SSE Streaming & Live Reasoning Trace)
  // ==========================================================================
  async function sendMessage() {
    const prompt = el.promptInput.value.trim();
    if (!prompt || state.isThinking) return;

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
            setupCodeBlockActions(contentContainer);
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

  async function cancelCurrentTurn() {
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

  function updateConversationInList(conv) {
    const convIdx = state.conversations.findIndex((c) => c.id === conv.id);
    if (convIdx !== -1) {
      state.conversations[convIdx] = conv;
    } else {
      state.conversations.unshift(conv);
    }
    renderDrawerConversations();
  }

  function setThinking(active) {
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

  // ==========================================================================
  // Settings, Auth & MCP Modal
  // ==========================================================================
  function updatePersonalityPreview(personalityId) {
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

  function detectPersonality(text) {
    if (!text || !text.trim()) return 'none';
    const trimmed = text.trim();
    for (const [id, p] of Object.entries(PERSONALITIES)) {
      if (id !== 'none' && p.prompt && p.prompt.trim() === trimmed) {
        return id;
      }
    }
    return 'custom';
  }

  function initSettingsModal() {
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
      // Save active provider & specific configs
      if (el.selectProvider) {
        const chosenProvider = el.selectProvider.value;
        state.activeProviderId = chosenProvider;
        try {
          await apiCall('/api/providers/select', {
            method: 'POST',
            body: JSON.stringify({ provider: chosenProvider }),
          });

          const configPayload = {};
          if (chosenProvider === 'codex' && el.inputCodexKey && el.inputCodexKey.value) {
            configPayload.api_key = el.inputCodexKey.value.trim();
          } else if (chosenProvider === 'groq' && el.inputGroqKey && el.inputGroqKey.value) {
            configPayload.api_key = el.inputGroqKey.value.trim();
          } else if (chosenProvider === 'openrouter' && el.inputOpenRouterKey && el.inputOpenRouterKey.value) {
            configPayload.api_key = el.inputOpenRouterKey.value.trim();
          } else if (chosenProvider === 'ollama' && el.inputOllamaUrl && el.inputOllamaUrl.value) {
            configPayload.url = el.inputOllamaUrl.value.trim();
          }
          if (el.selectModel && el.selectModel.value) {
            configPayload.model = el.selectModel.value;
          }

          if (Object.keys(configPayload).length > 0) {
            await apiCall('/api/providers/config', {
              method: 'POST',
              body: JSON.stringify({ provider: chosenProvider, config: configPayload }),
            });
          }
        } catch (err) {
          console.debug('Failed to update provider:', err);
        }
      }

      state.settings.model = el.selectModel ? el.selectModel.value : 'default';
      state.settings.effort = el.selectEffort.value;
      state.settings.timeout = parseInt(el.inputTimeout.value || '300', 10);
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

  async function handleConnectMcp() {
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

  function updateProviderUiVisibility(providerId) {
    if (el.providerConfigCodex) el.providerConfigCodex.style.display = providerId === 'codex' ? 'block' : 'none';
    if (el.providerConfigGroq) el.providerConfigGroq.style.display = providerId === 'groq' ? 'block' : 'none';
    if (el.providerConfigOpenRouter) el.providerConfigOpenRouter.style.display = providerId === 'openrouter' ? 'block' : 'none';
    if (el.providerConfigOllama) el.providerConfigOllama.style.display = providerId === 'ollama' ? 'block' : 'none';
  }

  function renderProviderModels(providerId, selectedModel = null) {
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

  async function loadProviders() {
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

        const codexProv = res.providers.find((p) => p.id === 'codex');
        if (codexProv && codexProv.config?.api_key_set && el.inputCodexKey && !el.inputCodexKey.value) {
          el.inputCodexKey.placeholder = '•••••••••••••••••••• (Clé enregistrée)';
        }
        const groqProv = res.providers.find((p) => p.id === 'groq');
        if (groqProv && groqProv.config?.api_key_set && el.inputGroqKey && !el.inputGroqKey.value) {
          el.inputGroqKey.placeholder = '•••••••••••••••••••• (Clé enregistrée)';
        }
        const orProv = res.providers.find((p) => p.id === 'openrouter');
        if (orProv && orProv.config?.api_key_set && el.inputOpenRouterKey && !el.inputOpenRouterKey.value) {
          el.inputOpenRouterKey.placeholder = '•••••••••••••••••••• (Clé enregistrée)';
        }
        const ollamaProv = res.providers.find((p) => p.id === 'ollama');
        if (ollamaProv && ollamaProv.config?.base_url && el.inputOllamaUrl) {
          el.inputOllamaUrl.value = ollamaProv.config.base_url;
        }

        updateModelBadges();
      }
    } catch (e) {
      console.debug('Failed loading providers:', e);
    }
  }

  function openSettings(activeTabId = null) {
    if (el.selectProvider) el.selectProvider.value = state.activeProviderId || 'agy';
    updateProviderUiVisibility(state.activeProviderId || 'agy');
    renderProviderModels(state.activeProviderId || 'agy', state.settings.model);

    if (el.selectMcpMode) el.selectMcpMode.value = state.settings.mcpMode || 'eco';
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
    }

    refreshAuthStatus();
    loadMcpServers();
    loadProviderQuotas();
    loadRtkStatus();

    el.settingsModal.classList.add('active');
  }

  // ==========================================================================
  // Home Assistant Inventory & Cheat Sheet Management
  // ==========================================================================
  let cachedInventory = null;

  async function loadInventory() {
    if (!el.inventoryTableContainer) return;
    try {
      const res = await apiCall('/api/inventory');
      if (res && res.inventory) {
        cachedInventory = res.inventory;
        updateInventoryCounts(res.counts || {});
        if (el.inventoryLastScan) {
          el.inventoryLastScan.textContent = formatScanDate(res.scanned_at || res.inventory.scanned_at);
        }
        renderInventoryTable(el.inventorySearch ? el.inventorySearch.value.trim().toLowerCase() : '');
      }
    } catch (err) {
      console.warn('loadInventory error:', err);
      if (el.inventoryTableContainer) {
        el.inventoryTableContainer.innerHTML = `<div style="text-align: center; color: var(--accent-danger); padding: 20px;">Erreur de chargement : ${escapeHtml(err.message)}</div>`;
      }
    }
  }

  async function rescanInventory() {
    if (!el.btnRescanInventory) return;
    try {
      el.btnRescanInventory.disabled = true;
      if (el.rescanSpinner) el.rescanSpinner.style.display = 'inline-block';
      if (el.rescanIcon) el.rescanIcon.style.display = 'none';
      if (el.rescanText) el.rescanText.textContent = 'Scan en cours...';

      const res = await apiCall('/api/inventory/scan', {
        method: 'POST',
        body: JSON.stringify({}),
      });

      if (res && res.inventory) {
        cachedInventory = res.inventory;
        updateInventoryCounts(res.counts || {});
        if (el.inventoryLastScan) {
          el.inventoryLastScan.textContent = formatScanDate(res.scanned_at);
        }
        renderInventoryTable(el.inventorySearch ? el.inventorySearch.value.trim().toLowerCase() : '');
      }
    } catch (err) {
      alert(`Erreur lors du scan : ${err.message}`);
    } finally {
      el.btnRescanInventory.disabled = false;
      if (el.rescanSpinner) el.rescanSpinner.style.display = 'none';
      if (el.rescanIcon) el.rescanIcon.style.display = 'inline-block';
      if (el.rescanText) el.rescanText.textContent = 'Actualiser l\'inventaire';
    }
  }

  function updateInventoryCounts(counts) {
    if (el.countWeather) el.countWeather.textContent = counts.weather || 0;
    if (el.countClimates) el.countClimates.textContent = counts.climates || 0;
    if (el.countTemps) el.countTemps.textContent = counts.temperatures || 0;
    if (el.countEnergy) el.countEnergy.textContent = counts.energy_heating || 0;
    if (el.countCovers) el.countCovers.textContent = counts.covers || 0;
    if (el.countLights) el.countLights.textContent = counts.lights || 0;
  }

  function formatScanDate(isoStr) {
    if (!isoStr) return 'Non disponible';
    try {
      const d = new Date(isoStr);
      return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) + ' (' + d.toLocaleDateString() + ')';
    } catch (_) {
      return isoStr;
    }
  }

  function renderInventoryTable(filterText = '') {
    if (!el.inventoryTableContainer) return;
    if (!cachedInventory) {
      el.inventoryTableContainer.innerHTML = '<div style="text-align: center; color: var(--text-muted); padding: 20px;">Aucune donnée disponible. Cliquez sur Actualiser.</div>';
      return;
    }

    const sections = [
      { key: 'weather', title: 'Météo', tagClass: 'weather' },
      { key: 'climates', title: 'Chauffage & Clim', tagClass: 'climate' },
      { key: 'temperatures', title: 'Températures', tagClass: 'sensor' },
      { key: 'energy_heating', title: 'Énergie & Conso Chauffage', tagClass: 'sensor' },
      { key: 'covers', title: 'Volets & Stores', tagClass: 'cover' },
      { key: 'lights', title: 'Éclairages', tagClass: 'light' },
    ];

    let rowsHtml = '';
    let totalDisplayed = 0;

    sections.forEach((sec) => {
      const list = cachedInventory[sec.key] || [];
      const filtered = list.filter((item) => {
        if (!filterText) return true;
        const q = filterText.toLowerCase();
        return (
          item.name.toLowerCase().includes(q) ||
          item.entity_id.toLowerCase().includes(q) ||
          (item.state && item.state.toLowerCase().includes(q))
        );
      });

      if (filtered.length > 0) {
        filtered.forEach((item) => {
          totalDisplayed++;
          const stateDisplay = item.unit ? `${item.state} ${item.unit}` : item.state;
          const statusIcon = item.is_active ? '🟢' : '⚪';
          rowsHtml += `
            <tr>
              <td><span class="inv-domain-tag ${sec.tagClass}">${sec.tagClass}</span></td>
              <td><strong>${escapeHtml(item.name)}</strong></td>
              <td>
                <code style="font-size: 11px; background: rgba(0,0,0,0.25); padding: 2px 4px; border-radius: 3px;">${escapeHtml(item.entity_id)}</code>
                <button class="btn-copy-sm" data-copy="${escapeHtml(item.entity_id)}" title="Copier l'identifiant">📋</button>
              </td>
              <td style="white-space: nowrap;">${statusIcon} ${escapeHtml(stateDisplay)}</td>
            </tr>
          `;
        });
      }
    });

    if (totalDisplayed === 0) {
      el.inventoryTableContainer.innerHTML = `<div style="text-align: center; color: var(--text-muted); padding: 24px;">Aucun équipement ne correspond à "${escapeHtml(filterText)}"</div>`;
      return;
    }

    el.inventoryTableContainer.innerHTML = `
      <table class="inv-table">
        <thead>
          <tr>
            <th style="width: 70px;">Type</th>
            <th>Nom Équipement</th>
            <th>Entity ID</th>
            <th style="width: 130px;">État / Valeur</th>
          </tr>
        </thead>
        <tbody>
          ${rowsHtml}
        </tbody>
      </table>
    `;

    // Attach copy listeners
    el.inventoryTableContainer.querySelectorAll('.btn-copy-sm').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const text = btn.dataset.copy;
        if (text) {
          const ok = await copyToClipboard(text);
          const orig = btn.textContent;
          btn.textContent = ok ? '✓' : '✗';
          setTimeout(() => (btn.textContent = orig), 1500);
        }
      });
    });
  }

  function closeSettings() {
    el.settingsModal.classList.remove('active');
  }

  async function refreshAuthStatus() {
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

  async function loadMcpServers() {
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

  function updateEffortBadge() {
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

  function updateModelBadges() {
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
  }

  // ==========================================================================
  // Event Listeners & Suggestions
  // ==========================================================================
  function initEventListeners() {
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
          if (messages[i].role === 'assistant' && (messages[i].usage || messages[i].tokens)) {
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

  // ==========================================================================
  // Helpers
  // ==========================================================================
  function escapeHtml(str) {
    if (!str) return '';
    return str
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }

  function formatTime(timestamp) {
    try {
      const date = new Date(timestamp * 1000);
      return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    } catch (e) {
      return '';
    }
  }

  // ==========================================================================
  // Initialization
  // ==========================================================================
  async function init() {
    initDrawer();
    initSettingsModal();
    initEventListeners();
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
})();
