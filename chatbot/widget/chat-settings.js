/**
 * Settings form of the chatbot service (chatbot repo, widget/; served by the service as /api/chat/settings.js).
 * The config lives in the service: GET / PUT /api/chat/config, diagnosis POST /api/chat/config/test,
 * system prompt GET /api/chat/system-prompt, MCP servers + key name per backend GET /api/chat/mcp-info. The host app only gives it a container and its own classes:
 *
 *   const form = window.cvChatSettings.mount(container, opts);   // builds the markup once
 *   form.load();                                                 // (re)loads the config from the service
 *
 * opts (all optional):
 *   apiBase       base of the chat API, default ChatbotHost.apiBase or 'api/'
 *   lang          'de' | 'en' (texts below), strings: overrides of single texts (app-specific descriptions)
 *   idPrefix      element ids, default 'chatbot' → chatbotEnabled, chatbotProxy, chatbotSaveBtn …
 *   testIdPrefix  data-testid prefix, default 'chatbot' → chatbot-enabled, chatbot-proxy, chatbot-save …
 *   classes       the host's classes for the form parts (keys of DEFAULT_CLASSES); the structure classes
 *                 chatbot-group*, chatbot-check*, chatbot-prompt, chatbot-save-row are fixed
 *   appUrl()      base URL of the app ({{app_url}} of the system prompt), default ChatbotHost.appUrl or the page
 *   composeDir    folder name in the "service does not answer" hint, default ChatbotHost.composeDir
 *   unavailableText(status, detail)  own text when GET config fails (falsy = the default text)
 *   onSaved(cfg)  after a successful save (e.g. the app's "saved" toast)
 * Needs chat-widget.js for the diagnosis hints (window.cvChatHintHtml) and cvChatSetEnabled / cvChatCheckReachable;
 * works without it (plain hint text).
 */
(function () {
  const HOST = window.ChatbotHost || {};
  const STRINGS = {
    de: {
      enable: 'Chat-Bot aktivieren', enableDesc: 'Assistent unten rechts.',
      claudeGroup: 'Claude-Proxy', configured: 'Eingerichtet und aktiv',
      useClaude: 'Claude verwenden', useClaudeDesc: 'Claude (sonnet / opus) über den Claude-Proxy auf dem Host. Nur abschaltbar, solange Ollama aktiv ist.',
      proxy: 'Claude-Proxy', timeout: 'Timeout (s)', mcpUrl: 'MCP-URL (Host)',
      defaultsHint: 'Leere Felder nutzen die Vorgaben aus der <code>.env</code> (grau angezeigt). Die MCP-URL ist die Adresse, unter der Claude auf dem Host die App erreicht.',
      test: 'Verbindung testen', checking: 'Prüfe …',
      ollamaGroup: 'Ollama-Proxy', useOllama: 'Ollama verwenden',
      useOllamaDesc: 'Zweites Modell-Backend: der Ollama-Proxy im LAN (Web, Code-Sandbox, Skills, Bilder, Dateien). Modelle im Modellmenü des Widgets wählen; ein Backendwechsel beginnt ein neues Gespräch.',
      ollamaUrl: 'Ollama-Proxy-URL', defaultModel: 'Standardmodell', proxyDefault: 'Proxy-Vorgabe', fileMode: 'Dateimodus',
      fileSession: 'Session-Ordner je Gespräch', fileDirectory: 'Festes Verzeichnis',
      tools: 'Tools', toolsDesc: 'Ollama darf die Tools des MCP-Servers aufrufen (inkl. dieser App).',
      skills: 'Skills', skillsDesc: 'Die auf dem Host des Ollama-Proxys verfügbaren Skills anbieten.',
      live: 'Live-Ansicht', liveDesc: 'Was der Chat während einer laufenden Anfrage zeigt. Gilt für alle Browser.',
      liveSteps: 'Schritte', liveThinking: 'Nur Denken', liveOff: 'Aus',
      think: 'Denkmodus', thinkDesc: 'Modelle, die es können, denken vor der Antwort (Live-Ansicht „Denken“ im Chat). Gilt für alle Browser.',
      keysMissing: 'Nicht in der .env gesetzt: {keys}.',
      save: 'Speichern',
      prompt: 'System-Prompt', promptInfo: '({n} Zeichen, mit der ersten Nachricht einer Session gesendet)',
      promptHint: 'Vorlage <code>service/profiles/{profile}/system_prompt.md</code> im chatbot-Repo – eine Änderung braucht einen Neubau des <code>chatbot</code>-Containers.',
      noAnswer: 'Der Chatbot-Dienst antwortet nicht (HTTP {status}). Starten (im Ordner {dir}): docker compose up -d chatbot',
      unreachable: 'Der Chatbot-Dienst ist nicht erreichbar.', notReachable: 'Nicht erreichbar.',
      connError: 'Verbindungsfehler',
      mcpServers: 'MCP-Server', mcpKey: 'Schlüssel', mcpNone: 'keine', mcpTools: '{n} Tools', mcpKeyUnknown: 'unbekannt',
      mcpLoading: 'wird geladen …', mcpInfo: 'Wo wird das eingerichtet?',
      claudeMcpHelp: 'Claude bekommt nur den MCP-Server dieser App: der Claude-Proxy startet Claude mit <code>--strict-mcp-config</code>, MCP-Server des Host-Benutzers gelten hier nicht.\n'
        + '{url}\n{internal}\n{key}\n'
        + '- <b>Rechte</b>: Welche Tools Claude nutzen darf, legt der Schlüssel fest (Kanban › Einstellungen › Global › MCP &amp; API). Die Anzahl in Klammern sind die Tools, die er gerade freigibt.',
      claudeUrlEnv: '- <b><code>{env}</code></b> (<code>.env</code>): Adresse, unter der Claude auf dem Host die App erreicht.',
      claudeUrlNone: '- <b>Adresse</b>: das Feld „MCP-URL (Host)“ oben – so erreicht Claude auf dem Host die App.',
      claudeInternalSame: '',   // same address: nothing to add
      claudeInternalEnv: '- <b><code>{env}</code></b> (<code>.env</code>): Adresse, unter der der Dienst die App prüft (Tool-Anzahl und Schlüsselname oben).',
      claudeInternalFixed: '- Der Dienst prüft die App über das Compose-Netz (Tool-Anzahl und Schlüsselname oben) – fest in <code>docker-compose.yml</code>, nichts einzustellen.',
      claudeKeyEnv: '- <b><code>{env}</code></b> (<code>.env</code>): ein Kanban-Zugriffsschlüssel (Kanban › Einstellungen › Global › MCP &amp; API). Leer = ohne Kanban-MCP.',
      claudeKeyApp: '- <b>Schlüssel</b>: keine Variable – die App übergibt ihren internen Schlüssel „Chat bot (internal)“ automatisch (nur im Speicher).',
      ollamaMcpHelp: 'Der Ollama-Proxy verbindet das Modell mit seinem MCP-Server (proxy-ollama: Arbeitsbereich, Web, Code-Sandbox, Skills) und über ihn mit weiteren MCP-Servern.\n'
        + '- <b><code>OLLAMA_PROXY_KEY</code></b> (<code>.env</code>): Zugang zum Ollama-Proxy – derselbe Wert wie <code>OLLAMA_PROXY_API_KEY</code> in der <code>.env</code> auf dessen Host.\n'
        + '- <b><code>OLLAMA_MCP_KEY</code></b> (<code>.env</code>): der Zugriffsschlüssel des MCP-Servers, mit dem Ollama arbeitet – sein Name steht oben. Anlegen im Admin-Frontend von proxy-ollama (Access keys) oder mit <code>proxy-ollama/scripts/create-key.sh</code>; Modus, Verzeichnis, Tools und Dateimodi sind Rechte dieses Schlüssels. Leer = der eigene Schlüssel des Proxys (<code>MCP_ACCESS_KEY</code>).\n'
        + '- <b>Weitere MCP-Server</b>: im Admin-Frontend unter „MCP servers“ anlegen und dem Schlüssel freigeben (im Schlüssel-Editor); ihre Tools heißen <code>&lt;server&gt;__&lt;tool&gt;</code>.',
    },
    en: {
      enable: 'Enable chat bot', enableDesc: 'Assistant at the bottom right.',
      claudeGroup: 'Claude proxy', configured: 'Configured and enabled',
      useClaude: 'Use Claude', useClaudeDesc: 'Claude (sonnet / opus) via the Claude proxy on the host. Can only be switched off while Ollama is enabled.',
      proxy: 'Claude proxy', timeout: 'Timeout (s)', mcpUrl: 'MCP URL (host)',
      defaultsHint: 'Empty fields use the defaults from <code>.env</code> (shown greyed). The MCP URL is where Claude, running on the host, reaches this app.',
      test: 'Test connection', checking: 'Checking …',
      ollamaGroup: 'Ollama proxy', useOllama: 'Use Ollama',
      useOllamaDesc: 'Second model backend: the Ollama proxy in the LAN (web, code sandbox, skills, images, files). Pick its models in the widget\'s model menu; switching backend starts a new conversation.',
      ollamaUrl: 'Ollama proxy URL', defaultModel: 'Default model', proxyDefault: 'proxy default', fileMode: 'File mode',
      fileSession: 'Session folder per conversation', fileDirectory: 'Fixed directory',
      tools: 'Tools', toolsDesc: 'Let Ollama call the MCP server\'s tools (incl. this app).',
      skills: 'Skills', skillsDesc: 'Offer skills available on the Ollama proxy host.',
      live: 'Live view', liveDesc: 'What the chat shows while a request runs. Applies to all browsers.',
      liveSteps: 'Steps', liveThinking: 'Thinking only', liveOff: 'Off',
      think: 'Thinking mode', thinkDesc: 'Models that support it think before answering (live view "thinking" in the chat). Applies to all browsers.',
      keysMissing: 'Not set in .env: {keys}.',
      save: 'Save',
      prompt: 'System prompt', promptInfo: '({n} characters, sent with the first message of a session)',
      promptHint: 'Template <code>service/profiles/{profile}/system_prompt.md</code> in the chatbot repo — a change needs a rebuild of the <code>chatbot</code> container.',
      noAnswer: 'The chatbot service does not answer (HTTP {status}). Start it (in the folder {dir}): docker compose up -d chatbot',
      unreachable: 'The chatbot service is not reachable.', notReachable: 'Not reachable.',
      connError: 'Connection error',
      mcpServers: 'MCP servers', mcpKey: 'Key', mcpNone: 'none', mcpTools: '{n} tools', mcpKeyUnknown: 'unknown',
      mcpLoading: 'loading …', mcpInfo: 'Where is this set up?',
      claudeMcpHelp: 'Claude only gets this app\'s MCP server: the Claude proxy starts Claude with <code>--strict-mcp-config</code>, MCP servers of the host user do not apply here.\n'
        + '{url}\n{internal}\n{key}\n'
        + '- <b>Rights</b>: the key decides which tools Claude may use (Kanban › Settings › Global › MCP &amp; API). The number in brackets is the tools it currently allows.',
      claudeUrlEnv: '- <b><code>{env}</code></b> (<code>.env</code>): where Claude, on the host, reaches the app.',
      claudeUrlNone: '- <b>Address</b>: the field "MCP URL (host)" above – where Claude, on the host, reaches the app.',
      claudeInternalSame: '',   // same address: nothing to add
      claudeInternalEnv: '- <b><code>{env}</code></b> (<code>.env</code>): where the service checks the app (tool count and key name above).',
      claudeInternalFixed: '- The service checks the app over the compose network (tool count and key name above) – fixed in <code>docker-compose.yml</code>, nothing to set.',
      claudeKeyEnv: '- <b><code>{env}</code></b> (<code>.env</code>): a Kanban access key (Kanban › Settings › Global › MCP &amp; API). Empty = without Kanban MCP.',
      claudeKeyApp: '- <b>Key</b>: no variable – the app passes its internal key "Chat bot (internal)" automatically (memory only).',
      ollamaMcpHelp: 'The Ollama proxy connects the model to its MCP server (proxy-ollama: workspace, web, code sandbox, skills) and through it to further MCP servers.\n'
        + '- <b><code>OLLAMA_PROXY_KEY</code></b> (<code>.env</code>): access to the Ollama proxy – the same value as <code>OLLAMA_PROXY_API_KEY</code> in the <code>.env</code> on its host.\n'
        + '- <b><code>OLLAMA_MCP_KEY</code></b> (<code>.env</code>): the MCP server\'s access key Ollama works with – its name is shown above. Create it in the proxy-ollama admin frontend (Access keys) or with <code>proxy-ollama/scripts/create-key.sh</code>; mode, directory, tools and file modes are rights of this key. Empty = the proxy\'s own key (<code>MCP_ACCESS_KEY</code>).\n'
        + '- <b>Further MCP servers</b>: add them in the admin frontend under "MCP servers" and grant them to the key (key editor); their tools are named <code>&lt;server&gt;__&lt;tool&gt;</code>.',
    },
  };
  const DEFAULT_CLASSES = {
    item: 'cvs-item', itemInfo: 'cvs-item-info', itemLabel: 'cvs-item-label', itemDesc: 'cvs-item-desc',
    toggle: 'cvs-toggle', toggleTrack: 'cvs-toggle-track', fieldRow: 'cvs-row', fieldLabel: 'cvs-label',
    input: 'cvs-input', btn: 'cvs-btn', btnPrimary: 'cvs-btn cvs-btn-primary', hint: 'cvs-hint',
    actions: 'cvs-actions', result: 'cvs-result', resultOk: 'cvs-result--ok', resultErr: 'cvs-result--err',
    fold: 'cvs-fold', foldSummary: 'cvs-item-label', unavailable: 'cvs-item-desc',
  };
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // Minimal look of the MCP box and its (i) help; :where() = zero specificity, any host rule wins
  const BASE_CSS = `
    :where(.chatbot-mcp) { margin: .5em 0; }
    :where(.chatbot-mcp-i) { font: inherit; font-size: .9em; color: inherit; background: none; border: 0; padding: 0 .15em;
      cursor: pointer; opacity: .75; text-decoration: underline dotted; }
    :where(.chatbot-mcp-i):hover, :where(.chatbot-mcp-i)[aria-expanded="true"] { opacity: 1; }
    :where(.chatbot-mcp-note) { opacity: .8; font-style: italic; }
    :where(.chatbot-mcp-missing) { font-style: normal; font-weight: 600; opacity: 1; }
    .chatbot-mcp-help { margin: 4px 0; padding: 8px 8px 8px 10px; border-left: 3px solid currentColor; line-height: 1.45;
      font-family: sans-serif; background: color-mix(in srgb, currentColor 6%, transparent); border-radius: 4px; }
    :where(.chatbot-mcp-help) p { margin: 0 0 .3em; }
    :where(.chatbot-mcp-help) > div > div + div { margin-top: .45em; }
    .chatbot-mcp-help .chatbot-mcp-help-item { position: relative; padding-left: 1.2em; text-indent: 0; }
    .chatbot-mcp-help .chatbot-mcp-help-item::before { content: '•'; position: absolute; left: .2em; }
    :where(.chatbot-mcp-help-item) + :where(.chatbot-mcp-help-item) { margin-top: .25em; }`;
  function injectCss() {
    if (document.getElementById('chatbot-settings-css')) return;
    const st = document.createElement('style');
    st.id = 'chatbot-settings-css';
    st.textContent = BASE_CSS;
    document.head.prepend(st);   // first in <head>: the host's stylesheets come after it
  }

  function mount(container, opts = {}) {
    injectCss();
    const API = opts.apiBase || HOST.apiBase || 'api/';
    const TXT = { ...STRINGS[opts.lang === 'de' ? 'de' : 'en'], ...(opts.strings || {}) };
    const t = (k, vars) => { const s = TXT[k] ?? k; return vars ? s.replace(/\{(\w+)\}/g, (m, n) => (n in vars ? vars[n] : m)) : s; };
    const C = { ...DEFAULT_CLASSES, ...(opts.classes || {}) };
    const P = opts.idPrefix || 'chatbot', T = opts.testIdPrefix || 'chatbot';
    const appUrl = () => {
      try { return (opts.appUrl || HOST.appUrl)?.() || new URL('./', location.href.split('#')[0]).href; }
      catch (_) { return location.origin + '/'; }
    };
    // id + data-testid of one element: a('Proxy', 'proxy') → id="chatbotProxy" data-testid="chatbot-proxy"
    const a = (id, tid) => `id="${P}${id}"${tid ? ` data-testid="${T}-${tid}"` : ''}`;
    const $ = id => container.querySelector('#' + P + id);

    const toggleItem = (id, tid, label, desc) => `
      <label class="${C.item}">
        <div class="${C.itemInfo}"><div class="${C.itemLabel}">${label}</div>${desc ? `<div class="${C.itemDesc}">${desc}</div>` : ''}</div>
        <div class="${C.toggle}"><input type="checkbox" ${a(id, tid)}><span class="${C.toggleTrack}"></span></div>
      </label>`;
    const field = (id, label, input, rowId) => `
      <div class="${C.fieldRow}"${rowId ? ' ' + a(rowId) : ''}><label class="${C.fieldLabel}" for="${P}${id}">${label}</label>${input}</div>`;
    const text = (id, tid, type = 'text', extra = '') =>
      `<input ${a(id, tid)} class="${C.input}" type="${type}" autocomplete="off" spellcheck="false"${extra}>`;
    const resultBox = (id, tid) => `<div ${a(id, tid)} class="${C.result} chatbot-checks" style="display:none"></div>`;
    // MCP servers + key name of one backend (GET /api/chat/mcp-info), filled after load()
    // body: servers + key (renderMcp); help: where it is set up, opened by the (i) behind "MCP servers"
    const mcpBox = (id, tid, extra = '') => `<div class="${C.hint} chatbot-mcp" ${a(id, tid)}>
        <div ${a(id + 'Body')}></div>
        <div class="chatbot-mcp-help" ${a(id + 'Help', tid + '-help')} hidden>${extra}<div ${a(id + 'HelpText')}></div></div>
      </div>`;
    const group = (id, tid, title, body, hidden) => `
      <details class="chatbot-group" ${a(id, tid)}${hidden ? ' style="display:none"' : ''}>
        <summary><span class="chatbot-group-title">${title}</span><span class="chatbot-group-ok" ${a(id + 'Ok', tid + '-ok')} title="${esc(t('configured'))}" hidden>✓</span></summary>
        <div class="chatbot-group-body">${body}</div>
      </details>`;

    container.innerHTML = `
      <p class="${C.unavailable}" ${a('Unavailable', 'unavailable')} style="display:none"></p>
      <div ${a('Fields', 'fields')}>
        ${toggleItem('Enabled', 'enabled', t('enable'), t('enableDesc'))}
        ${group('Claude', 'claude', t('claudeGroup'), `
          ${toggleItem('ClaudeEnabled', 'claude-enabled', t('useClaude'), t('useClaudeDesc'))}
          ${field('Proxy', t('proxy'), text('Proxy', 'proxy'))}
          ${field('Timeout', t('timeout'), `<input ${a('Timeout', 'timeout')} class="${C.input}" type="number" step="10">`)}
          ${field('McpUrl', t('mcpUrl'), text('McpUrl', 'mcp-url', 'url'), 'McpRow')}
          <p class="${C.hint}">${t('defaultsHint')}</p>
          ${mcpBox('ClaudeMcp', 'claude-mcp')}
          <div class="${C.actions}"><button class="${C.btn}" ${a('TestBtn', 'test')}>${t('test')}</button></div>
          ${resultBox('Result', 'result')}`)}
        ${group('Ollama', 'ollama', t('ollamaGroup'), `
          ${toggleItem('OllamaEnabled', 'ollama-enabled', t('useOllama'), t('useOllamaDesc'))}
          ${field('OllamaUrl', t('ollamaUrl'), text('OllamaUrl', 'ollama-url'))}
          ${field('OllamaModel', t('defaultModel'), text('OllamaModel', 'ollama-model', 'text', ` placeholder="${esc(t('proxyDefault'))}"`))}
          ${field('OllamaTimeout', t('timeout'), `<input ${a('OllamaTimeout', 'ollama-timeout')} class="${C.input}" type="number" step="10">`)}
          ${field('OllamaFileMode', t('fileMode'), `<select ${a('OllamaFileMode', 'ollama-filemode')} class="${C.input}">
              <option value="session">${t('fileSession')}</option><option value="directory">${t('fileDirectory')}</option></select>`)}
          ${toggleItem('OllamaTools', 'ollama-tools', t('tools'), t('toolsDesc'))}
          ${toggleItem('OllamaSkills', 'ollama-skills', t('skills'), t('skillsDesc'))}
          ${toggleItem('OllamaThink', 'ollama-think', t('think'), t('thinkDesc'))}
          ${field('OllamaLive', t('live'), `<select ${a('OllamaLive', 'ollama-live')} class="${C.input}" title="${esc(t('liveDesc'))}">
              <option value="steps">${t('liveSteps')}</option><option value="thinking">${t('liveThinking')}</option><option value="off">${t('liveOff')}</option></select>`)}
          ${mcpBox('OllamaMcp', 'ollama-mcp', `<p class="${C.hint}" ${a('OllamaKeys', 'ollama-keys')} hidden></p>`)}
          <div class="${C.actions}"><button class="${C.btn}" ${a('OllamaTestBtn', 'ollama-test')}>${t('test')}</button></div>
          ${resultBox('OllamaResult', 'ollama-result')}`, true)}
        <div class="${C.actions} chatbot-save-row">
          <button class="${C.btnPrimary}" ${a('SaveBtn', 'save')}>${t('save')}</button>
        </div>
        <details class="${C.fold}" ${a('PromptFold')}>
          <summary class="${C.foldSummary}">${t('prompt')} <span ${a('PromptInfo')} class="${C.hint}"></span></summary>
          <textarea ${a('Prompt', 'prompt')} class="${C.input} chatbot-prompt" rows="12" readonly></textarea>
          <p class="${C.hint}" ${a('PromptHint')}></p>
        </details>
      </div>`;

    let loaded = false;

    function showResult(html, ok, id = 'Result') {
      const el = $(id);
      el.innerHTML = html;
      el.className = `${C.result} chatbot-checks` + (ok === false ? ' ' + C.resultErr : ok ? ' ' + C.resultOk : '');
      el.style.display = html ? '' : 'none';
    }

    /** Diagnosis stages (container / proxy / Claude / MCP / Ollama) with the service's hints. */
    function renderChecks(d, keep) {
      const icon = ok => (ok === true ? '✓' : ok === false ? '✗' : '–');
      const rows = (d.checks || []).filter(c => !keep || keep(c.key)).map(c => `
        <div class="chatbot-check chatbot-check--${c.ok === true ? 'ok' : c.ok === false ? 'err' : 'na'}" data-testid="${T}-check-${esc(c.key)}">
          <span class="chatbot-check-icon">${icon(c.ok)}</span>
          <span class="chatbot-check-label">${esc(c.label)}</span>
          <span class="chatbot-check-detail">${esc(c.detail || '')}</span>
          ${c.ok === false && c.hint ? `<div class="chatbot-check-hint">${window.cvChatHintHtml ? window.cvChatHintHtml(c.hint) : esc(c.hint)}</div>` : ''}
        </div>`).join('');
      return (d.ok || keep ? '' : `<div class="chatbot-check-msg">${esc(d.message || t('notReachable'))}</div>`) + rows;
    }

    async function loadPrompt() {
      try {
        const r = await fetch(API + 'chat/system-prompt?app_url=' + encodeURIComponent(appUrl()));
        if (!r.ok) return;
        const d = await r.json();
        let txt = d.template || '';
        for (const [k, v] of Object.entries(d.values || {})) txt = txt.split('{{' + k + '}}').join(v);
        $('Prompt').value = txt;
        $('PromptInfo').textContent = t('promptInfo', { n: (d.chars || txt.length).toLocaleString(opts.lang === 'de' ? 'de-DE' : 'en-GB') });
      } catch (_) { /* service down: the fold stays empty */ }
    }

    /** Green check right of a group heading: configured and enabled. */
    function updateBadges() {
      $('ClaudeOk').hidden = !$('ClaudeEnabled').checked;
      if ($('Ollama').style.display === 'none') return;
      const url = $('OllamaUrl');
      const configured = !!(url.value.trim() || url.placeholder.startsWith('http')) && !$('OllamaKeys').dataset.missing;
      $('OllamaOk').hidden = !($('OllamaEnabled').checked && configured);
    }
    ['ClaudeEnabled', 'OllamaEnabled', 'OllamaUrl'].forEach(id => {
      $(id).addEventListener('input', updateBadges);
      $(id).addEventListener('change', updateBadges);
    });

    /** Ollama group (second backend): filled from cfg.ollama; the keys themselves never reach the browser. */
    function loadOllama(cfg) {
      $('Ollama').style.display = cfg.ollama_available ? '' : 'none';
      if (!cfg.ollama_available) return;
      const o = cfg.ollama || {};
      $('OllamaEnabled').checked = !!o.enabled;
      $('OllamaUrl').value = o.url || '';
      $('OllamaUrl').placeholder = cfg.ollama_default_url || 'http://host:8098';
      $('OllamaModel').value = o.model || '';
      $('OllamaTimeout').value = o.timeout || '';
      $('OllamaTimeout').min = cfg.ollama_timeout_min || 30;
      $('OllamaTimeout').max = cfg.ollama_timeout_max || 900;
      $('OllamaFileMode').value = o.file_mode === 'directory' ? 'directory' : 'session';
      $('OllamaTools').checked = o.tools !== false;
      $('OllamaSkills').checked = o.skills !== false;
      $('OllamaThink').checked = o.think !== false;
      $('OllamaLive').value = ['steps', 'thinking', 'off'].includes(o.live) ? o.live : 'steps';
      const missing = [];
      if (!cfg.ollama_key_set) missing.push('OLLAMA_PROXY_KEY');
      if (!cfg.ollama_mcp_key_set) missing.push('OLLAMA_MCP_KEY');
      // only the missing keys, shown by renderMcp outside the (i) help; nothing when all are set
      $('OllamaKeys').textContent = missing.length ? t('keysMissing', { keys: missing.join(', ') }) : '';
      $('OllamaKeys').dataset.missing = missing.join(',');
    }

    function ollamaBody() {
      if ($('Ollama').style.display === 'none') return null;
      const timeout = $('OllamaTimeout').value.trim();
      return {
        enabled: $('OllamaEnabled').checked,
        url: $('OllamaUrl').value.trim(),
        model: $('OllamaModel').value.trim(),
        tools: $('OllamaTools').checked,
        skills: $('OllamaSkills').checked,
        think: $('OllamaThink').checked,
        live: $('OllamaLive').value,
        file_mode: $('OllamaFileMode').value,
        ...(timeout ? { timeout: Number(timeout) } : {}),
      };
    }

    /** One backend's MCP servers and key name (never the key itself). */
    function renderMcp(id, tid, info) {
      const el = $(id + 'Body');
      if (!info) { el.innerHTML = ''; return; }
      if (info.loading) info = { servers: [], note: t('mcpLoading') };
      const servers = (info.servers || []).map(s => {
        const n = s.tools == null ? '' : ` (${esc(t('mcpTools', { n: s.tools }))})`;
        const title = [s.description, s.url].filter(Boolean).join(' · ');
        return `<span class="chatbot-mcp-server"${title ? ` title="${esc(title)}"` : ''}><code>${esc(s.name)}</code>${n}</span>`;
      }).join(', ');
      const key = info.key_name ? esc(info.key_name) : (info.servers || []).length ? esc(t('mcpKeyUnknown')) : '–';
      const note = info.error || info.note;
      const open = !$(id + 'Help').hidden;
      const infoBtn = `<button type="button" class="chatbot-mcp-i" data-help="${id}Help" data-testid="${T}-${tid}-info"`
        + ` title="${esc(t('mcpInfo'))}" aria-label="${esc(t('mcpInfo'))}" aria-expanded="${open}">(i)</button>`;
      const missing = id === 'OllamaMcp' && $('OllamaKeys').dataset.missing ? $('OllamaKeys').textContent : '';
      el.innerHTML = `<div data-testid="${T}-${tid}-servers"><strong>${esc(t('mcpServers'))}</strong> ${infoBtn}: ${servers || esc(t('mcpNone'))}</div>`
        + `<div data-testid="${T}-${tid}-key"><strong>${esc(t('mcpKey'))}:</strong> ${key}</div>`
        + (note ? `<div class="chatbot-mcp-note">${esc(note)}</div>` : '')
        + (missing ? `<div class="chatbot-mcp-note chatbot-mcp-missing">${esc(missing)}</div>` : '');
    }

    /** Help texts of the (i): one step per line, "- " sub items (same format as the diagnosis hints). */
    const helpHtml = s => s.split('\n').filter(l => l.trim()).map(l => l.startsWith('- ') ? `<div class="chatbot-mcp-help-item">${l.slice(2)}</div>` : `<div>${l}</div>`).join('');
    function fillHelp(cfg) {
      const env = cfg.mcp_env || {};
      const keyEnv = env.key || cfg.mcp_key_env;
      const url = env.url ? t('claudeUrlEnv', { env: esc(env.url) }) : t('claudeUrlNone');
      const internal = env.url_internal && env.url_internal === env.url ? t('claudeInternalSame')
        : env.url_internal ? t('claudeInternalEnv', { env: esc(env.url_internal) }) : t('claudeInternalFixed');
      const key = keyEnv ? t('claudeKeyEnv', { env: esc(keyEnv) }) : t('claudeKeyApp');
      $('ClaudeMcpHelpText').innerHTML = helpHtml(t('claudeMcpHelp', { url, internal, key }));
      $('OllamaMcpHelpText').innerHTML = helpHtml(t('ollamaMcpHelp'));
    }
    container.addEventListener('click', e => {
      const btn = e.target.closest('.chatbot-mcp-i');
      if (!btn || !container.contains(btn)) return;
      e.preventDefault();
      const help = container.querySelector('#' + P + btn.dataset.help);
      help.hidden = !help.hidden;
      btn.setAttribute('aria-expanded', String(!help.hidden));
    });

    async function loadMcp() {
      try {
        const r = await fetch(API + 'chat/mcp-info');
        const d = r.ok ? await r.json() : {};
        renderMcp('ClaudeMcp', 'claude-mcp', d.claude || { servers: [], error: 'HTTP ' + r.status });
        renderMcp('OllamaMcp', 'ollama-mcp', d.ollama || { servers: [] });
      } catch (_) {
        renderMcp('ClaudeMcp', 'claude-mcp', { servers: [], error: t('connError') });
        renderMcp('OllamaMcp', 'ollama-mcp', { servers: [], error: t('connError') });
      }
    }

    function unavailable(msg) {
      $('Unavailable').textContent = msg;
      $('Unavailable').style.display = '';
      $('Fields').style.display = 'none';
      loaded = false;
    }

    async function load() {
      showResult('');
      try {
        const r = await fetch(API + 'chat/config');
        if (!r.ok) {
          const detail = (await r.json().catch(() => ({}))).detail || '';
          return unavailable(typeof opts.unavailableText === 'function' && opts.unavailableText(r.status, detail)
            || t('noAnswer', { status: r.status, dir: opts.composeDir || HOST.composeDir || 'CV-App' }));
        }
        const cfg = await r.json();
        $('Unavailable').style.display = 'none';
        $('Fields').style.display = '';
        $('Enabled').checked = cfg.enabled !== false;
        $('ClaudeEnabled').checked = cfg.claude_enabled !== false;
        $('Proxy').value = cfg.proxy || '';
        $('Proxy').placeholder = cfg.default_proxy || '';
        $('Timeout').value = cfg.timeout || '';
        $('Timeout').min = cfg.timeout_min || 90;
        $('Timeout').max = cfg.timeout_max || 600;
        $('Timeout').placeholder = cfg.timeout_default || 180;
        $('McpRow').style.display = cfg.mcp === false ? 'none' : '';
        $('McpUrl').value = cfg.mcp_url || '';
        $('McpUrl').placeholder = cfg.default_mcp_url || 'http://127.0.0.1:<port>/api/mcp';
        $('PromptHint').innerHTML = t('promptHint', { profile: esc(cfg.profile || '<profile>') });
        loadOllama(cfg);
        fillHelp(cfg);
        $('ClaudeMcp').style.display = cfg.mcp === false ? 'none' : '';
        renderMcp('ClaudeMcp', 'claude-mcp', { loading: true });
        renderMcp('OllamaMcp', 'ollama-mcp', { loading: true });
        updateBadges();
        loaded = true;
        loadPrompt();
        loadMcp();
      } catch (_) {
        unavailable(t('unreachable'));
      }
    }

    $('SaveBtn').addEventListener('click', async () => {
      if (!loaded) return;   // never overwrite the service's config with unknown form values
      const timeout = $('Timeout').value.trim();
      const body = {
        enabled: $('Enabled').checked,
        claude_enabled: $('ClaudeEnabled').checked,
        proxy: $('Proxy').value.trim(),
        ...($('McpRow').style.display === 'none' ? {} : { mcp_url: $('McpUrl').value.trim() }),
        ...(timeout ? { timeout: Number(timeout) } : {}),
      };
      const ollama = ollamaBody();
      if (ollama) body.ollama = ollama;
      try {
        const r = await fetch(API + 'chat/config', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) { showResult(`✗ ${esc(d.detail || d.error || 'HTTP ' + r.status)}`, false); return; }
        showResult('');
        showResult('', null, 'OllamaResult');
        window.cvChatSetEnabled?.(d.enabled !== false);
        try { opts.onSaved?.(d); } catch (_) { /* host hook */ }
        loadPrompt();
        loadMcp();
      } catch (_) { showResult(`✗ ${esc(t('connError'))}`, false); }
    });

    /** Test connection of one group: shows only that group's diagnosis stages. */
    function bindTest(btnId, resultId, build, keep) {
      $(btnId).addEventListener('click', async () => {
        const btn = $(btnId);
        btn.disabled = true;
        showResult(esc(t('checking')), null, resultId);
        try {
          const r = await fetch(API + 'chat/config/test', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(build()) });
          const d = await r.json().catch(() => ({}));
          if (!r.ok) showResult(`✗ ${esc(d.detail || d.error || 'HTTP ' + r.status)}`, false, resultId);
          else {
            const ok = (d.checks || []).filter(c => keep(c.key)).every(c => c.ok !== false);
            showResult(renderChecks(d, keep), ok, resultId);
            window.cvChatCheckReachable?.(true);
          }
        } catch (_) { showResult(`✗ ${esc(t('connError'))}`, false, resultId); }
        btn.disabled = false;
      });
    }
    bindTest('TestBtn', 'Result', () => ({ proxy: $('Proxy').value.trim(), claude_test: true }), k => !k.startsWith('ollama_'));
    bindTest('OllamaTestBtn', 'OllamaResult', () => ({ proxy: $('Proxy').value.trim(), ollama_url: $('OllamaUrl').value.trim() }), k => k.startsWith('ollama_'));

    return { load };
  }

  window.cvChatSettings = { mount };
})();
