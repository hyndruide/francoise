# 🍸 Françoise — Chatbot IA & Agent Domotique 100 % autonome pour Home Assistant

[![Open your Home Assistant and show the add-on store with a specific repository focused.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fhyndruide%2Ffrancoise)
[![GitHub Release](https://img.shields.io/github/v/release/hyndruide/francoise)](https://github.com/hyndruide/francoise/releases)
[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/default)

**Françoise** est un module complémentaire tout-en-un pour **Home Assistant** qui embarque des agents IA autonomes de dernière génération (**Google Antigravity `agy`**, **OpenAI Codex CLI `codex`**, **Claude**, **Gemini**, **Groq**, **OpenRouter**, **Ollama** ou tout service compatible OpenAI) tournant 24h/24 et 7j/7 directement sur votre box, sans nécessiter de PC allumé.

Grâce à son serveur **MCP natif (`ha-mcp`)** et à la connexion **Device Auth**, vous pouvez utiliser vos abonnements personnels (compte Google ou forfait ChatGPT Plus/Team/Pro) à **0 € de surcoût d'API par token** pour piloter votre maison, rechercher des entités et générer/modifier en direct vos cartes et dashboards Lovelace !

---

### 🌟 En un coup d'œil : Multi-Moteurs IA Disponibles

- 🔵 **Google Antigravity (`agy`)** : Authentification Google OAuth, modèles Gemini (Flash, Pro, Claude).
- 🟢 **OpenAI Codex CLI (`codex`)** : Connecté à votre compte personnel ChatGPT (Device Auth sans clé d'API, 0 € par token) ou clé OpenAI.
- 🟠 **Claude (clé API Anthropic)** : Claude Opus 5.5, Sonnet 5.5 ou Haiku 5.5, facturé au token sur votre compte Anthropic.
- 🔷 **Gemini (clé API Google AI Studio)** : modèles Gemini chargés depuis votre compte (palier gratuit limité, puis facturé au token).
- ⚡ **Groq** : Modèles gratuits ultra-rapides (Llama 3.3 70B, ~500 tok/s).
- 🌐 **OpenRouter** : Modèles gratuits (DeepSeek R1, Llama :free) ou premium.
- 🦙 **Ollama** : Modèles 100 % locaux et privés sur votre réseau (Llama 3.2, Qwen 2.5).
- 🧩 **Autre service compatible OpenAI** : Mistral, DeepSeek, API OpenAI, LM Studio, vLLM… (URL + clé + modèle).

> Les fournisseurs à clé API (Claude, Gemini, Groq, OpenRouter, Ollama, personnalisé) reçoivent l'historique de la discussion et pilotent la maison via les outils Home Assistant (`ha_get_state`, `ha_call_service`, `ha_search`), et consultent le passé en lecture seule (`ha_get_history` pour l'historique des valeurs, `ha_get_statistics` pour les statistiques long terme et les consommations de l'onglet Énergie). Ce qu'ils apprennent de durable sur la maison est gardé dans `/data/HA_NOTES.md` (outil `ha_notes_update`), relu à chaque conversation et jamais écrasé par la réindexation. Les notices et fiches techniques sont gardées dans une bibliothèque (`/data/docs`, outils `docs_search`, `docs_read`, `docs_save`) que l'assistant consulte avant de répondre sur un appareil ; notes et documents se gèrent dans Paramètres → Mémoire. Pour aider à comprendre, l'assistant peut ajouter des schémas (blocs `mermaid`) et des graphiques de mesures (blocs `chart`), dessinés dans le chat avec bascule vers le code, vue tableau et export PNG. Un graphique nomme les entités et la période : le chat va chercher les valeurs dans Home Assistant (`/api/chart-data`), l'assistant ne les recopie pas dans sa réponse.
>
> 🛠️ **Configuration de la maison** : ils peuvent aussi créer et modifier des automatisations, des scripts, des entrées (helpers) et des tableaux de bord, via les outils de `ha-mcp` (`ha_config_set_automation`, `ha_config_set_script`, `ha_config_set_helper`, `ha_config_set_dashboard`…). Le **Profil d'outils MCP** (Paramètres) s'applique aussi à eux : en mode Éco (9 outils, ~1 700 tokens), la suppression reste à faire dans l'interface ; le mode Complet ajoute la suppression (avec confirmation), le test de templates, la documentation des cartes Lovelace et la recherche approfondie (~1 200 tokens de plus).
>
> ⚙️ **Administration avancée (mode Complet)** : le mode Complet donne aussi accès à la configuration des intégrations et des appareils (~2 500 tokens de plus) : lister les intégrations et lire leur configuration (secrets masqués), piloter pas à pas leur assistant « Configurer » (options flow, ex. passer Versatile Thermostat en contrôle direct de vanne) puis les recharger ; renommer, masquer, désactiver ou changer de pièce une entité ou un appareil, créer des pièces ; découvrir les services d'un domaine avec leurs champs ; lire les erreurs récentes de Home Assistant ; et interroger Zigbee2MQTT via l'intégration MQTT (bridge, appareils, exposes, options, reporting, requêtes `device/options`, OTA…). La suppression d'une intégration ou d'un appareil reste à faire dans l'interface, et les fichiers `.storage` ne sont jamais modifiés à la main.
>
> 🌐 **Accès Internet** : ces fournisseurs peuvent aussi chercher sur le web (`web_search`) et lire une page (`web_fetch`) — actualités, prix, horaires, documentation… Claude utilise la recherche web native d'Anthropic (facturée ~10 $ / 1 000 recherches en plus des tokens) ; les autres passent par une recherche Bing intégrée à l'add-on, sans clé ni surcoût. Les adresses du réseau local sont bloquées pour `web_fetch`. Codex active sa recherche web (`--search`) si la CLI installée la propose. `web_fetch` lit aussi les PDF (notices, manuels) et suit les liens d'une page. Les clés se saisissent dans **Paramètres → Fournisseur IA & Modèle** ou dans les options de l'add-on ; elles ne sont jamais renvoyées par l'API.
>
> 🧮 **Calculs (Claude)** : avec une clé API Anthropic, Françoise dispose du bac à sable Python d'Anthropic (`code_execution`) pour faire ses calculs (coûts, consommations, moyennes, dates…) au lieu de les faire de tête. Le code tourne chez Anthropic, isolé : il n'a accès ni à la maison, ni à Home Assistant, ni à Internet. Le bac à sable est conservé pour la suite de la conversation. Gratuit tant que les outils web sont actifs (toujours le cas avec Opus et Sonnet) ; avec Haiku, facturé au temps d'exécution au-delà du quota gratuit d'Anthropic.
>
> 📷 **Photos** : joignez jusqu'à 4 photos par message (bouton 📎, coller une capture avec Ctrl+V, ou glisser-déposer), avec ou sans texte. Elles sont réduites dans le navigateur (1600 px, JPEG, métadonnées GPS supprimées) puis stockées avec la discussion dans `/data/attachments`. Tous les fournisseurs les reçoivent : Claude, Gemini et OpenRouter en natif ; Groq et Ollama avec un modèle « vision » ; agy et Codex lisent le fichier depuis le disque. Seule la photo du dernier message est envoyée au modèle : les plus anciennes apparaissent comme « [photo jointe] » dans l'historique, pour ne pas les repayer à chaque tour.
>
> 📎 **Fichiers** : le même bouton 📎 (ou coller / glisser-déposer) accepte aussi n'importe quel fichier : jusqu'à 4 par message, 15 Mo chacun, 25 Mo au total. Ils sont stockés avec la discussion et téléchargeables depuis le message. Le texte est extrait à l'arrivée (PDF, Word, Excel, PowerPoint, OpenDocument, CSV, texte, JSON, YAML, HTML, code…) et donné au modèle, y compris dans les tours suivants pour qu'il garde le document en tête (60 000 caractères par fichier, 120 000 par message). Claude lit en plus les PDF en natif (mise en page, schémas) et reçoit une copie des fichiers dans son bac à sable Python pour les traiter ; agy et Codex ouvrent les fichiers depuis le disque. Les anciens formats Office (.doc, .xls, .ppt) et les fichiers binaires sont stockés mais pas lus comme du texte.

---

## 🏗️ Architecture 100 % Home Assistant

```text
┌─────────────────────────────────────────────────────────────────────────────┐
│                       Machine Home Assistant (24h/24)                       │
│                                                                             │
│  ┌───────────────────────────────┐     ┌─────────────────────────────────┐  │
│  │     Home Assistant Core       │     │   Module complémentaire Add-on  │  │
│  │                               │     │        (Docker autonome)        │  │
│  │  [ Assist : Voix / Chat ]     │     │                                 │  │
│  │              │                │     │   [ Terminal Ingress (Web UI) ] │  │
│  │              ▼                │     │                  │              │  │
│  │  [ Intégration Françoise ]    │HTTP │                  ▼              │  │
│  │  (custom_components)          │────▶│   [ Serveur API (port 8099) ]   │  │
│  │                               │:8099│                  │              │  │
│  │                               │     │                  ▼              │  │
│  │                               │◀────│   [ Antigravity CLI (agy) ]     │  │
│  │  [ Serveur MCP Home Assistant]│ MCP │                  │              │  │
│  │                               │     │   [ Stockage persistant /data ] │  │
│  └───────────────────────────────┘     └─────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## 🚀 Installation & Configuration

### Étape 1 : Installer le module complémentaire (Add-on Docker)

1. Dans Home Assistant, allez dans **Paramètres** > **Modules complémentaires (Apps)** > **Boutique**.
2. Cliquez sur les **3 petits points** en haut à droite > **Dépôts**.
3. Ajoutez l'URL : `https://github.com/hyndruide/francoise`
4. Dans la liste des modules, sélectionnez **Françoise (Antigravity agy)** et cliquez sur **Installer**.
5. Activez les options **Démarrer au lancement du système**, **Watchdog**, et **Afficher dans la barre latérale**, puis cliquez sur **Démarrer**.

---

### Étape 2 : Première connexion Google (OAuth via Ingress)

1. Cliquez sur l'onglet **Françoise** dans le menu de gauche de Home Assistant.
2. Cliquez sur la roue crantée ⚙️ en haut à droite > onglet **Terminal**.
3. `agy` affiche l'URL de connexion sécurisée Google :
   ```text
   👉 https://accounts.google.com/o/oauth2/auth?...
   ```
4. Ouvrez ce lien dans votre navigateur, connectez-vous avec votre compte Google et autorisez `agy`.
5. Copiez le code d'autorisation retourné par Google et collez-le dans le terminal Home Assistant.
6. **Terminé !** Vos identifiants sont sauvegardés dans le volume `/data` et persistent après chaque redémarrage.

---

### Étape 3 : Installer l'intégration Assist (Optionnel, via HACS)

1. Dans Home Assistant, ouvrez **HACS** > **Intégrations**.
2. Cliquez sur les **3 petits points** en haut à droite > **Dépôts personnalisés**.
3. Ajoutez :
   - **Dépôt** : `https://github.com/hyndruide/francoise`
   - **Type** : `Intégration`
4. Cliquez sur **Ajouter**, recherchez **Françoise** et cliquez sur **Télécharger**.
5. Redémarrez Home Assistant.
6. Allez dans **Paramètres** > **Appareils et services** > **Ajouter une intégration** > **Françoise** :
   - **Hôte** : `localhost`
   - **Port** : `8099`
   - **Jeton API** : Indiqué dans le journal de démarrage de l'Add-on.

---

### Étape 4 : Activer Françoise comme moteur de conversation Assist

1. Rendez-vous dans **Paramètres** > **Assistants vocaux** > **Assist**.
2. Dans le champ **Moteur de conversation**, sélectionnez **Antigravity agy**.
3. Vous pouvez désormais parler ou écrire à votre assistant IA depuis n'importe où !

---

## ⚙️ Options configurables

Depuis **Paramètres > Modules complémentaires > Françoise > Configuration** ou directement depuis l'interface Web (⚙️ > Modèle & Options) :

| Option | Description | Valeur par défaut |
| :--- | :--- | :--- |
| **Modèle** | Modèle utilisé (`default`, `gemini-2.5-flash`, `gemini-2.5-pro`, `claude-3-7-sonnet`, etc.) | `default` |
| **Effort de réflexion** | Niveau de raisonnement de l'agent (`low`, `medium`, `high`, `xhigh`, `max`) | `low` |
| **Pré-prompt / Consignes** | Rôle et directives de l'assistante | Persona complet de Françoise (70 ans, tenancière du "Rouge et le Noir") |
| **Délai d'attente (timeout)** | Temps max alloué avant d'abandonner une requête | `300s` |
| **Auto-approbation MCP** | Autorise `agy` à manipuler les entités sans invite interactive | `Activé` (`--dangerously-skip-permissions`) |

---

## 🤖 Utilisation dans les Automatisations (`chassitant.ask`)

Vous pouvez également interroger l'assistante depuis vos scripts et automatisations :

```yaml
action: chassitant.ask
data:
  prompt: "Vérifie si toutes les portes sont fermées et fais-moi un résumé court."
response_variable: reponse_ia

action: notify.notify
data:
  message: "{{ reponse_ia.response }}"
```
