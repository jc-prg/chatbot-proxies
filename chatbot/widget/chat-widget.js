/**
 * Chat widget shared by the CV-App and the Kanban app (chatbot repo, widget/; served by the chatbot
 * service as /api/chat/widget.js + widget.css). Overlay bottom right, resizable, dockable as a column.
 *
 * The host app configures it with `window.ChatbotHost` before this script loads (all optional):
 *   apiBase        base of the chat API ('api/' = relative, '/api/' = app-absolute), default 'api/'
 *   storagePrefix  localStorage prefix for UI state + draft, default 'cv_chat'
 *   lang           'de' | 'en' (texts below), strings: overrides of single texts
 *   brandHtml      header title (HTML), default 'CV<span>AI</span>'; bubbleSvg: icon of the round button
 *   classes        {panel, header, title, bubble}: extra classes, so the app's own panel styles / skins apply
 *   appUrl()       base URL of the app (links into it open in the same window; sent as app_url)
 *   viewContext()  what is open right now → {view, area, board?, record?: {type, id, title}, tabs?, note?, details?: [string], url?}
 *                  (url: deep link of the open object; the widget adds location.href when it is missing)
 *   lookupIds(ids) → {id: {route, type, label, block_type?}} for record ids in answers (idPattern: RegExp)
 *   idTypeLabels   {type: label} for the link titles
 *   onAiActivity({pending, answered})  the AI may have changed data (refresh / poll records)
 *   confirm(msg)   no longer used — confirmations are always a dialog inside the chat panel
 *   dock           {minViewport, reserve, extraReserve(), changeEvent, maxFraction} — docked column
 *                  (maxFraction: at most this share of the window width, e.g. 1/3)
 *   settingsUrl    URL (or function) of the chatbot settings page, target of the burger menu entry (default: appUrl())
 *   openSettings   function: opens the settings in place instead of navigating to settingsUrl (return false = not handled)
 *   settingsPath, composeDir  texts in the diagnosis
 *   hideWhenVisible [selectors]   while one is shown (inline display not none): body.cv-chat-host-hidden, no chat
 *   modalSelector, modalExclude   while a matching element (or an open <dialog>) is shown: body.cv-chat-host-modal,
 *                                 no chat on phones
 *   overlapWhenVisible [selectors] while one is shown: body.cv-chat-host-overlap (the host's theme may lower the chat)
 *   onLinkHash     {pattern, handler(hash)}  hashchange to a matching hash (chat link into the open page)
 *   headerIconMin  {id: px}  panel width from which a header icon stays in the header (default
 *                  {'cv-chat-clear': 455, 'cv-chat-delete': 500}); narrower: in the burger menu
 * Settings form for the service config: chat-settings.js (/api/chat/settings.js, window.cvChatSettings).
 */
(function () {
  const HOST = window.ChatbotHost || {};
  const API = HOST.apiBase || 'api/';
  const LANG = HOST.lang === 'en' ? 'en' : 'de';
  const LOCALE = LANG === 'en' ? 'en-GB' : 'de-DE';
  const STRINGS = {
    de: {
      copyCmd: 'Befehl kopieren', copied: 'Kopiert', copyFailed: 'Kopieren nicht möglich', copy: 'Kopieren',
      open: 'Assistent öffnen', dragWidth: 'Breite ziehen', resetTitle: 'Gespräch zurücksetzen', resetBtn: 'Neu',
      close: 'Schließen', menu: 'Menü', menuNew: 'Neue Session', menuDelete: 'Aktuelle Session löschen', deleteCurrentConfirm: 'Aktuelle Session wirklich löschen? Verlauf und Dateien gehen verloren.', menuInfo: 'Session-Infos', menuSettings: 'Chatbot-Einstellungen', log: 'Protokoll', inputGrip: 'Höhe des Eingabefelds ziehen (Doppelklick: zurücksetzen)',
      placeholder: 'Nachricht eingeben…', send: 'Senden', logTitle: 'Kommunikationsprotokoll',
      modelActive: '<b>{label}</b> ist aktiv – empfohlenes Modell für diesen Schritt.',
      modelRecommend: '<b>Modellwechsel empfohlen:</b> Für diesen Schritt {label} verwenden.',
      modelSwitchBtn: 'Zu {label} wechseln', tipTime: 'Zeit', tipTokens: 'Tokens',
      thinking: 'Claude denkt…', thinkingOllama: 'Ollama denkt…', slow: 'Das dauert länger als üblich…', cancel: 'Abbrechen', ok: 'OK',
      infoNew: '(neu)', usageHead: 'Tokenverbrauch der Session ({calls} Nachrichten, {api} Modell-Durchläufe):',
      usageIn: 'Input neu:      ', usageCw: 'Cache schreiben: ', usageCr: 'Cache lesen:    ', usageOut: 'Output:         ',
      usageTotal: 'Gesamt:         ', usageCost: 'Kosten (Listenpreis)', usageNone: 'Tokenverbrauch: noch keine Antwort in dieser Session', ctxHead: 'Kontext, der mit der nächsten Nachricht gesendet wird:', ctxNone: '(keiner)', ctxArea: 'Ansicht: ', ctxBoard: 'Board: ', ctxRecord: 'Datensatz: ', ctxTabs: 'Reiter: ', ctxNote: 'Notiz: ', ctxUrl: 'URL: ',
      offlineDefault: 'Der Chat-Bot ist aktuell nicht erreichbar.', offlineHead: 'Chat-Bot nicht erreichbar: ',
      details: 'Details: {path}', settingsPath: 'Einstellungen › Chat-Bot',
      containerDown: 'Der Chatbot-Dienst (Container) läuft nicht.',
      containerHint: 'Auf dem Server im Ordner {dir} starten: `docker compose up -d chatbot`\nLog: `docker compose logs --tail 50 chatbot`',
      cContainer: 'Chatbot-Container', cProxy: 'Claude-Proxy', cClaude: 'Claude', notChecked: 'nicht geprüft',
      noAnswer: 'keine Antwort (HTTP {status})', statusFailed: 'Statusabfrage fehlgeschlagen (HTTP {status}).',
      statusFailedHint: 'Log: `docker compose logs --tail 50 chatbot`',
      serverDown: 'Der Server der App ist nicht erreichbar.', serverDownHint: 'Netzwerkverbindung prüfen oder die Seite neu laden.',
      modelClick: 'Klicken zum Modellwechsel', modelSwitched: 'Modell gewechselt zu {label}',
      exportTitle: 'Gespräch als Markdown speichern', menuSessions: 'Frühere Session laden', sessionsTitle: 'Frühere Sessions', sessionsBack: '← Zurück zum Chat', sessionsEmpty: 'Keine früheren Sessions vorhanden.', sessionsSearch: 'Sessions durchsuchen …', sessionsNoMatch: 'Keine Session gefunden.', sessionsSearching: 'Suche', sessionsExpires: 'del: {n}d', sessionsExpiresToday: 'del: heute', sessionsFull: '{n} Nachrichten', sessionsFullDel: 'gelöscht in {n} Tagen', sessionsFullDelToday: 'wird heute gelöscht', sessionsWhere: { prompt: 'Frage', answer: 'Antwort', error: 'Fehler', id: 'ID' }, sessionsFailed: 'Sessions konnten nicht geladen werden ({status}).', sessionsNoTitle: '(ohne Titel)', sessionsTurns: '{n} Nachr.', sessionDelete: 'Session löschen', sessionDeleteOk: 'Löschen', sessionDeleteConfirm: 'Session „{title}“ wirklich löschen? Verlauf und Dateien gehen verloren.', sessionDeleteFailed: 'Session konnte nicht gelöscht werden ({status}).', locToggle: 'Standort teilen',
      attach: 'Datei anhängen', uploading: 'Lade {name} hoch …', uploadFailed: 'Upload fehlgeschlagen: {error}', fileMissing: 'Datei nicht vorhanden',
      boxThinking: 'DENKT', boxThoughts: 'GEDANKEN', boxWorking: 'ARBEITET', boxWriting: 'SCHREIBT', sumThoughts: 'Gedanken', sumTools: '{n} Werkzeuge', sumTool: '1 Werkzeug', boxTools: '{n} WERKZEUGE', boxTool: '1 WERKZEUG', liveSteps: 'Schritte', liveThinking: 'Denken', liveOff: 'aus',
      liveMode: 'Live-Ansicht: {mode} (Einstellungen › Ollama-Proxy)',
      unfinished: 'Die Antwort ist möglicherweise unvollständig.', finishOpen: 'Offenes fertigstellen',
      finishPrompt: 'Bitte stelle den offenen Teil deiner letzten Antwort fertig.',
      powerCountdown: 'Der Ollama-Server schaltet sich in {t} ab (Keepalive)', powerOn: 'Einschalten', powerStart: 'Ollama starten', powerStartShort: 'Starten', powerStarting: 'Wird gestartet …', powerRequested: 'Start von Ollama angefordert – bitte einen Moment warten …', powerFailed: 'Einschalten fehlgeschlagen: {error}', powerTimeout: 'Ollama antwortet noch nicht – später erneut versuchen.',
      retry: 'Erneut', proceed: 'Fortsetzen', proceedPrompt: 'Bitte fahre fort.',
      modelGroupClaude: 'Claude', modelGroupOllama: 'Ollama (Server)', modelOllamaError: 'Ollama nicht verfügbar: {error}', modelClaudeError: 'Claude nicht verfügbar: {error}', backendDownOllama: 'Ollama-Proxy nicht erreichbar: {error}', backendDownClaude: 'Claude-Proxy nicht erreichbar: {error}', backendSwitchTo: 'Zu {label} wechseln', modelImageTools: 'Kann Bilder generieren', modelVisionTools: 'Kann Bilder ansehen (Vision)',
      backendSwitchConfirm: 'Ein Wechsel zwischen Claude und Ollama beginnt ein neues Gespräch. Fortfahren?',
      sessionEnded: ' · Session beendet', sessionEndedMsg: 'Session beendet — nächste Nachricht startet ein neues Gespräch.',
      sessionClosing: 'Session wird in {t} geschlossen',
      sideRight: 'Chat nach rechts verschieben', sideLeft: 'Chat nach links verschieben',
      undock: 'Als Fenster lösen', dock: 'Als Spalte einklinken',
      fsTitle: 'Schriftgröße: {cur} % → {next} %',
      resetFailed: 'Zurücksetzen fehlgeschlagen (Fehler {status}).', connError: 'Verbindungsfehler. Läuft der Chatbot-Service?',
      logEmpty: 'Noch keine Kommunikation protokolliert.', noData: '(keine Daten)',
      lTime: 'Zeit', lModel: 'Modell', lDuration: 'Dauer', lTokens: 'Tokens', lTps: 'Leistung', tokPerSec: 'Tokens/s', lSysPrompt: 'System-Prompt', yes: 'ja',
      lSessionIn: 'Session in', lSessionClaude: 'Session Claude', lNew: 'neu', lError: 'Fehler', lCli: 'CLI-Befehl',
      lRequest: 'Anfrage', lContext: 'Kontext (vor der Anfrage mitgeschickt)', lResponse: 'Antwort (formatiert)',
      lRaw: 'Raw Output (Claude JSON)', lRawOllama: 'Raw Output (Ollama JSON)', lTools: 'Tool-Aufrufe ({n})', confirmCancel: 'Aktuelle Anfrage wirklich abbrechen?', errStatus: 'Fehler {status}',
    },
    en: {
      copyCmd: 'Copy command', copied: 'Copied', copyFailed: 'Copying not possible', copy: 'Copy',
      open: 'Open assistant', dragWidth: 'Drag to resize', resetTitle: 'Start a new conversation', resetBtn: 'New',
      close: 'Close', menu: 'Menu', menuNew: 'New session', menuDelete: 'Delete current session', deleteCurrentConfirm: 'Really delete the current session? History and files will be lost.', menuInfo: 'Session infos', menuSettings: 'Chatbot settings', log: 'Log', inputGrip: 'Drag to resize the input (double-click: reset)',
      placeholder: 'Type a message…', send: 'Send', logTitle: 'Communication log',
      modelActive: '<b>{label}</b> is active – the recommended model for this step.',
      modelRecommend: '<b>Model change recommended:</b> use {label} for this step.',
      modelSwitchBtn: 'Switch to {label}', tipTime: 'Time', tipTokens: 'Tokens',
      thinking: 'Claude is thinking…', thinkingOllama: 'Ollama is thinking…', slow: 'This is taking longer than usual…', cancel: 'Cancel', ok: 'OK',
      infoNew: '(new)', usageHead: 'Token usage of this session ({calls} messages, {api} model turns):',
      usageIn: 'Input new:   ', usageCw: 'Cache write: ', usageCr: 'Cache read:  ', usageOut: 'Output:      ',
      usageTotal: 'Total:       ', usageCost: 'Cost (list price)', usageNone: 'Token usage: no answer in this session yet', ctxHead: 'Context sent with the next message:', ctxNone: '(none)', ctxArea: 'View: ', ctxBoard: 'Board: ', ctxRecord: 'Record: ', ctxTabs: 'Tabs: ', ctxNote: 'Note: ', ctxUrl: 'URL: ',
      offlineDefault: 'The chat bot is not reachable right now.', offlineHead: 'Chat bot not reachable: ',
      details: 'Details: {path}', settingsPath: 'Settings › Chat bot',
      containerDown: 'The chat bot service (container) is not running.',
      containerHint: 'Start it on the server in the {dir} folder: `docker compose up -d chatbot`\nLog: `docker compose logs --tail 50 chatbot`',
      cContainer: 'Chat bot container', cProxy: 'Claude proxy', cClaude: 'Claude', notChecked: 'not checked',
      noAnswer: 'no answer (HTTP {status})', statusFailed: 'Status check failed (HTTP {status}).',
      statusFailedHint: 'Log: `docker compose logs --tail 50 chatbot`',
      serverDown: 'The app server is not reachable.', serverDownHint: 'Check the network connection or reload the page.',
      modelClick: 'Click to switch the model', modelSwitched: 'Model switched to {label}',
      exportTitle: 'Save conversation as Markdown', menuSessions: 'Load earlier session', sessionsTitle: 'Earlier sessions', sessionsBack: '← Back to chat', sessionsEmpty: 'No earlier sessions available.', sessionsSearch: 'Search sessions …', sessionsNoMatch: 'No session found.', sessionsSearching: 'Searching', sessionsExpires: 'del: {n}d', sessionsExpiresToday: 'del: today', sessionsFull: '{n} messages', sessionsFullDel: 'deleted in {n} days', sessionsFullDelToday: 'deleted today', sessionsWhere: { prompt: 'Question', answer: 'Answer', error: 'Error', id: 'ID' }, sessionsFailed: 'Could not load sessions ({status}).', sessionsNoTitle: '(untitled)', sessionsTurns: '{n} msgs', sessionDelete: 'Delete session', sessionDeleteOk: 'Delete', sessionDeleteConfirm: 'Really delete session “{title}”? History and files will be lost.', sessionDeleteFailed: 'Could not delete the session ({status}).', locToggle: 'Share location',
      attach: 'Attach file', uploading: 'Uploading {name} …', uploadFailed: 'Upload failed: {error}', fileMissing: 'File not found',
      boxThinking: 'THINKING', boxThoughts: 'THOUGHTS', boxWorking: 'WORKING', boxWriting: 'WRITING', sumThoughts: 'Thoughts', sumTools: '{n} Tools', sumTool: '1 Tool', boxTools: '{n} TOOLS', boxTool: '1 TOOL', liveSteps: 'steps', liveThinking: 'thinking', liveOff: 'off',
      liveMode: 'Live view: {mode} (settings › Ollama proxy)',
      unfinished: 'The answer may be incomplete.', finishOpen: 'Finish the open part',
      finishPrompt: 'Please finish the open part of your last answer.',
      powerCountdown: 'The Ollama server switches off in {t} (keepalive)', powerOn: 'Switch on', powerStart: 'Start Ollama', powerStartShort: 'Start', powerStarting: 'Starting …', powerRequested: 'Ollama start requested – please wait a moment …', powerFailed: 'Switching on failed: {error}', powerTimeout: 'Ollama does not answer yet – try again later.',
      retry: 'Retry', proceed: 'Continue', proceedPrompt: 'Please continue.',
      modelGroupClaude: 'Claude', modelGroupOllama: 'Ollama (server)', modelOllamaError: 'Ollama unavailable: {error}', modelClaudeError: 'Claude unavailable: {error}', backendDownOllama: 'Ollama proxy not reachable: {error}', backendDownClaude: 'Claude proxy not reachable: {error}', backendSwitchTo: 'Switch to {label}', modelImageTools: 'Can generate images', modelVisionTools: 'Can view images (vision)',
      backendSwitchConfirm: 'Switching between Claude and Ollama starts a new conversation. Continue?',
      sessionEnded: ' · session ended', sessionEndedMsg: 'Session ended — the next message starts a new conversation.',
      sessionClosing: 'Session closes in {t}',
      sideRight: 'Move chat to the right', sideLeft: 'Move chat to the left',
      undock: 'Detach as a window', dock: 'Dock as a column',
      fsTitle: 'Font size: {cur} % → {next} %',
      resetFailed: 'Reset failed (error {status}).', connError: 'Connection error. Is the chat bot service running?',
      logEmpty: 'Nothing logged yet.', noData: '(no data)',
      lTime: 'Time', lModel: 'Model', lDuration: 'Duration', lTokens: 'Tokens', lTps: 'Speed', tokPerSec: 'tokens/s', lSysPrompt: 'System prompt', yes: 'yes',
      lSessionIn: 'Session in', lSessionClaude: 'Claude session', lNew: 'new', lError: 'Error', lCli: 'CLI command',
      lRequest: 'Request', lContext: 'Context (sent before the request)', lResponse: 'Answer (formatted)',
      lRaw: 'Raw output (Claude JSON)', lRawOllama: 'Raw output (Ollama JSON)', lTools: 'Tool calls ({n})', confirmCancel: 'Really cancel the current request?', errStatus: 'Error {status}',
    },
  };
  const TXT = { ...STRINGS[LANG], ...(HOST.strings || {}) };
  /** Text by key; {name} placeholders from vars. */
  function t(key, vars) {
    const s = TXT[key] ?? key;
    return vars ? s.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? vars[k] : m)) : s;
  }
  const appUrl = () => {
    try { return HOST.appUrl ? HOST.appUrl() : new URL('./', location.href.split('#')[0]).href; }
    catch (_) { return location.origin + '/'; }
  };
  // ── Diagnosis hints: one line per step, "- " = sub item, `command` = code with copy icon ──
  const _hEsc = t => String(t ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const _COPY_SVG = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
  function _hintInline(text) {
    return String(text).split(/(`[^`]+`)/).map(part => {
      if (part.length > 2 && part.startsWith('`') && part.endsWith('`')) {
        const cmd = part.slice(1, -1);
        return `<span class="cvh-cmd"><code>${_hEsc(cmd)}</code><button type="button" class="cvh-copy" data-copy="${_hEsc(cmd)}" title="${_hEsc(t('copyCmd'))}" aria-label="${_hEsc(t('copyCmd'))}">${_COPY_SVG}</button></span>`;
      }
      return _hEsc(part);
    }).join('');
  }
  window.cvChatHintHtml = function (hint) {
    if (!hint) return '';
    const out = [];
    let sub = null;
    for (const raw of String(hint).split('\n')) {
      const line = raw.trim();
      if (!line) continue;
      if (line.startsWith('- ')) {
        if (!sub) { sub = []; out.push(sub); }
        sub.push(`<li>${_hintInline(line.slice(2))}</li>`);
      } else {
        sub = null;
        out.push(`<div class="cvh-step"><span class="cvh-arrow">→</span><span>${_hintInline(line)}</span></div>`);
      }
    }
    return '<div class="cvh">' + out.map(x => Array.isArray(x) ? `<ul class="cvh-sub">${x.join('')}</ul>` : x).join('') + '</div>';
  };
  async function _copyText(text) {
    try { await navigator.clipboard.writeText(text); return true; } catch (_) { /* no secure context */ }
    const ta = document.createElement('textarea');
    ta.value = text; ta.setAttribute('readonly', ''); ta.style.cssText = 'position:fixed;top:-1000px;opacity:0';
    document.body.appendChild(ta); ta.select();
    let ok = false; try { ok = document.execCommand('copy'); } catch (_) {}
    ta.remove();
    return ok;
  }
  document.addEventListener('click', async e => {
    const btn = e.target.closest && e.target.closest('.cvh-copy');
    if (!btn) return;
    e.preventDefault(); e.stopPropagation();
    const ok = await _copyText(btn.dataset.copy || '');
    btn.classList.add(ok ? 'copied' : 'failed');
    btn.title = ok ? t('copied') : t('copyFailed');
    setTimeout(() => { btn.classList.remove('copied', 'failed'); btn.title = t('copyCmd'); }, 1500);
  });

  'use strict';

  // Verlauf, Session-ID, laufende Anfrage und Tokenverbrauch liegen im Chatbot-Dienst
  // (GET /api/chat/history), damit alle Browser dasselbe Gespräch sehen. Lokal nur UI-Zustand + Entwurf.
  const PREFIX            = HOST.storagePrefix || 'cv_chat';
  const KEY_UI            = PREFIX + '_ui';
  const KEY_DRAFT         = PREFIX + '_draft';
  if (PREFIX === 'cv_chat') {
    ['cv_chat_session_id', 'cv_chat_history', 'cv_chat_pending_job', 'cv_chat_last_activity', 'cv_chat_session_usage']
      .forEach(k => { try { localStorage.removeItem(k); } catch (_) {} });   // frühere lokale Ablage
  }
  let SESSION_TIMEOUT_MS = 30 * 60 * 1000;   // vom Dienst überschrieben (timeout_s)
  const WARN_BEFORE_MS     =  5 * 60 * 1000;
  const MIN_W = 360;
  const MIN_H = 520;

  function loadUi() {
    try { return JSON.parse(localStorage.getItem(KEY_UI) || '{}'); }
    catch { return {}; }
  }

  function saveUi(patch) {
    try { localStorage.setItem(KEY_UI, JSON.stringify({ ...loadUi(), ...patch })); } catch (_) { /* storage blocked */ }
  }
  function loadDraft() { try { return localStorage.getItem(KEY_DRAFT) || ''; } catch (_) { return ''; } }
  function saveDraft(v) { try { if (v) localStorage.setItem(KEY_DRAFT, v); else localStorage.removeItem(KEY_DRAFT); } catch (_) {} }

  // Stylesheet next to this script (…/widget.js → …/widget.css), unless the page already links it
  const SCRIPT_SRC = (document.currentScript && document.currentScript.src) || '';

  function injectStyles() {
    if (document.querySelector('link[data-chat-widget-css]')) return;
    const href = HOST.cssHref || (SCRIPT_SRC ? SCRIPT_SRC.replace(/widget\.js(?=$|\?)/, 'widget.css') : API + 'chat/widget.css');
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = href;
    link.dataset.chatWidgetCss = '';
    document.head.appendChild(link);
  }

  function buildHTML() {
    const bubble = document.createElement('button');
    bubble.id = 'cv-chat-bubble';
    bubble.title = t('open');
    bubble.innerHTML = `<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">
      <path d="M20 2H4c-1.1 0-2 .9-2 2v18l4-4h14c1.1 0 2-.9 2-2V4c0-1.1-.9-2-2-2z"/>
    </svg>`;

    const panel = document.createElement('div');
    panel.id = 'cv-chat-panel';
    panel.innerHTML = `
      <div id="cv-chat-resize-handle"></div>
      <div id="cv-chat-dock-resizer" title="${escapeHtml(t('dragWidth'))}"></div>
      <div id="cv-chat-header">
        <button id="cv-chat-burger" type="button" aria-haspopup="menu" aria-expanded="false" title="${escapeHtml(t('menu'))}" aria-label="${escapeHtml(t('menu'))}"><svg viewBox="0 0 16 16" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M2 4h12M2 8h12M2 12h12"/></svg></button>
        <div class="cv-chat-htitle"><span class="cv-chat-brand">${HOST.brandHtml || 'CV<span class="cv-chat-brand-accent">AI</span>'}</span> <span id="cv-chat-model">Claude</span><span id="cv-chat-timeout"></span></div>
        <div class="cv-chat-hicons"></div>
        <div class="cv-chat-hactions" role="menu">
          <button id="cv-chat-clear" class="cv-mi" type="button" role="menuitem" title="${escapeHtml(t('menuNew'))}"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 3v10M3 8h10"/></svg></button>
          <button id="cv-chat-delete" class="cv-mi" type="button" role="menuitem" hidden title="${escapeHtml(t('menuDelete'))}"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 4.5h11M6 4.5V3h4v1.5M4 4.5l.7 9h6.6l.7-9M6.7 7v4.5M9.3 7v4.5"/></svg></button>
          <button id="cv-chat-info" class="cv-mi" type="button" role="menuitem" title="${escapeHtml(t('menuInfo'))}"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="8" r="6.5"/><path d="M8 7.2V11.5"/><circle cx="8" cy="4.8" r=".6" fill="currentColor"/></svg></button>
          <div id="cv-chat-info-text" hidden></div>
          <button id="cv-chat-fs" class="cv-mi" type="button" role="menuitem"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1 13.5 4 5.25 7 13.5M2.2 10.2h3.6"/><path d="M8.5 13.5 12 2.5l3.5 11M9.7 9.65h4.6"/></svg></button>
          <button id="cv-chat-dock" class="cv-mi" type="button" role="menuitem"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="1.5" y="2.5" width="13" height="11" rx="1.5"/><path class="cv-dock-bar" d="M10 2.5v11"/><rect class="cv-dock-fill" x="10" y="2.5" width="4.5" height="11" fill="currentColor" stroke="none" opacity=".55"/></svg></button>
          <button id="cv-chat-hside" class="cv-mi" type="button" role="menuitem"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 8h12M10 4l4 4-4 4"/></svg></button>
          <button id="cv-chat-export" class="cv-mi" type="button" role="menuitem" hidden title="${escapeHtml(t('exportTitle'))}"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 2v8M4.5 6.5 8 10l3.5-3.5M2.5 13.5h11"/></svg></button>
          <button id="cv-chat-sessions-menu" class="cv-mi" type="button" role="menuitem" hidden title="${escapeHtml(t('menuSessions'))}"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 8a5.5 5.5 0 1 0 1.8-4.1M2.5 2.5v3h3M8 5v3.2l2 1.3"/></svg></button>
          <button id="cv-chat-log-menu" class="cv-mi" type="button" role="menuitem" title="${escapeHtml(t('log'))}"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 2.5h10v11H3zM5.5 6h5M5.5 8.5h5M5.5 11h3"/></svg></button>
          <hr class="cv-mi-sep">
          <a id="cv-chat-settings" class="cv-mi" role="menuitem" title="${escapeHtml(t('menuSettings'))}"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="8" r="2.2"/><path d="M8 1.5v1.8M8 12.7v1.8M1.5 8h1.8M12.7 8h1.8M3.4 3.4l1.3 1.3M11.3 11.3l1.3 1.3M3.4 12.6l1.3-1.3M11.3 4.7l1.3-1.3"/></svg></a>
        </div>
        <button id="cv-chat-close" type="button" title="${escapeHtml(t('close'))}" aria-label="${escapeHtml(t('close'))}">×</button>
      </div>
      <div id="cv-chat-messages"></div>
      <div id="cv-chat-attach-list" hidden></div>
      <div id="cv-chat-input-row">
        <button id="cv-chat-log-btn">${escapeHtml(t('log'))}</button>
        <div id="cv-chat-input-grip" title="${escapeHtml(t('inputGrip'))}"></div>
        <button id="cv-chat-attach" type="button" hidden title="${escapeHtml(t('attach'))}">📎</button>
        <input type="file" id="cv-chat-file" multiple hidden>
        <textarea id="cv-chat-input" rows="2" placeholder="${escapeHtml(t('placeholder'))}"></textarea>
        <button id="cv-chat-send">${escapeHtml(t('send'))}</button>
      </div>
      <div id="cv-chat-log-overlay">
        <div id="cv-chat-log-header">
          <span>${escapeHtml(t('logTitle'))}</span>
          <button id="cv-chat-log-close">×</button>
        </div>
        <div id="cv-chat-log-body"></div>
      </div>
    `;

    const sideBtn = document.createElement('button');
    sideBtn.id = 'cv-chat-side';
    sideBtn.type = 'button';
    sideBtn.innerHTML = `<svg viewBox="0 0 14 16" xmlns="http://www.w3.org/2000/svg"><path d="M0 8 14 0v16z"/></svg>`;

    // Panel classes of the host app (e.g. Kanban: .panel / .panel-hdr / .panel-hdr-title), so its skins apply
    const cls = HOST.classes || {};
    if (cls.panel)  panel.classList.add(...cls.panel.split(/\s+/));
    if (cls.header) panel.querySelector('#cv-chat-header').classList.add(...cls.header.split(/\s+/));
    if (cls.title)  panel.querySelector('.cv-chat-brand').classList.add(...cls.title.split(/\s+/));
    if (cls.bubble) bubble.classList.add(...cls.bubble.split(/\s+/));
    if (HOST.bubbleSvg) bubble.innerHTML = HOST.bubbleSvg;

    document.body.appendChild(bubble);
    document.body.appendChild(sideBtn);   // direkt nach dem Icon (CSS-Geschwisterselektor)
    document.body.appendChild(panel);
    return { bubble, panel, sideBtn };
  }

  function attachResize(panel) {
    const handle = panel.querySelector('#cv-chat-resize-handle');
    // Panel ist fixiert an bottom/right (bzw. bottom/left auf der linken Seite) — beim Ziehen
    // nach außen/oben wächst es
    const RIGHT_OFFSET = 24;
    const BOTTOM_OFFSET = 84;

    handle.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      handle.setPointerCapture(e.pointerId); // alle Events ans Handle, auch außerhalb des Fensters

      const left = document.body.classList.contains('cv-chat-left');
      const startX = e.clientX;
      const startY = e.clientY;
      const startW = panel.offsetWidth;
      const startH = panel.offsetHeight;

      const rightEdge  = window.innerWidth  - RIGHT_OFFSET;
      const bottomEdge = window.innerHeight - BOTTOM_OFFSET;
      const maxW = rightEdge  - 8;
      const maxH = bottomEdge - 8;

      let pendingW = startW;
      let pendingH = startH;
      let rafId = null;

      panel.style.willChange = 'width, height';
      document.body.style.userSelect = 'none';
      document.body.style.cursor = left ? 'nesw-resize' : 'nwse-resize';

      function applySize() {
        rafId = null;
        panel.style.width  = pendingW + 'px';
        panel.style.height = pendingH + 'px';
      }

      function onMove(e) {
        const dx = left ? e.clientX - startX : startX - e.clientX;
        const dy = startY - e.clientY;
        pendingW = Math.min(Math.max(MIN_W, startW + dx), maxW);
        pendingH = Math.min(Math.max(MIN_H, startH + dy), maxH);
        if (!rafId) rafId = requestAnimationFrame(applySize);
      }

      function onUp() {
        if (rafId) { cancelAnimationFrame(rafId); applySize(); }
        handle.removeEventListener('pointermove', onMove);
        handle.removeEventListener('pointerup', onUp);
        handle.removeEventListener('pointercancel', onUp);
        document.body.style.userSelect = '';
        document.body.style.cursor = '';
        panel.style.willChange = '';
        saveUi({ w: panel.offsetWidth, h: panel.offsetHeight });
      }

      handle.addEventListener('pointermove', onMove);
      handle.addEventListener('pointerup', onUp);
      handle.addEventListener('pointercancel', onUp);
    });
  }

  function escapeHtml(s) {
    return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g, '&quot;');
  }

  function renderMarkdown(text) {
    // Fenced code blocks (```...```)
    const codeBlocks = [];
    text = text.replace(/```(\w*)\n?([\s\S]*?)```/g, (_, lang, code) => {
      if (lang.toLowerCase() === 'svg' && /^\s*<svg[\s>]/i.test(code) && code.length <= 200000) {
        // SVG nur als <img src="data:…">: keine Skripte, keine externen Ressourcen (wie im Testclient)
        let b64 = '';
        try { b64 = btoa(unescape(encodeURIComponent(code.trim()))); } catch (_) { /* ungültig → als Code */ }
        if (b64) {
          const i = codeBlocks.push(`<img class="cv-svg-img" alt="SVG" src="data:image/svg+xml;base64,${b64}">`) - 1;
          return `\x00CODE${i}\x00`;
        }
      }
      const idx = codeBlocks.push(`<pre><code>${escapeHtml(code.trimEnd())}</code></pre>`) - 1;
      return `\x00CODE${idx}\x00`;
    });

    // Inline code
    const inlineCodes = [];
    text = text.replace(/`([^`]+)`/g, (_, code) => {
      const idx = inlineCodes.push(`<code>${escapeHtml(code)}</code>`) - 1;
      return `\x00INLINE${idx}\x00`;
    });

    // Escape remaining HTML
    text = escapeHtml(text);

    // Links: [Label](URL), <URL> und nackte URLs → öffnen in neuem Fenster.
    // Als Platzhalter, damit _ / * in URLs nicht als Kursiv/Fett gelesen werden.
    const links = [];
    // Links in diese App (gleiche Basis-URL oder nur "#/…") laden im selben Fenster
    let appBase = '\x00';
    try { appBase = new URL(appUrl(), location.href).href; } catch (_) { /* z.B. about:blank */ }
    const isAppLink = (url) => {
      const u = url.replace(/&amp;/g, '&');
      if (u.startsWith('#')) return true;
      try {
        const abs = new URL(u, location.href);
        return abs.href.startsWith(appBase) || (abs.origin + abs.pathname + '/') === appBase;
      } catch (_) { return false; }
    };
    const linkHtml = (url, label) => {
      if (url.startsWith('workspace:')) {   // Datei im Workspace des Ollama-Backends: Chip mit Download/Vorschau
        const p = url.slice(10).replace(/&amp;/g, '&').replace(/"/g, '%22');
        const i = links.push(`<a href="#" class="cv-ws-link" data-ws-path="${p}">${label}</a>`) - 1;
        return `\x00LINK${i}\x00`;
      }
      const href = url.replace(/"/g, '%22');
      const attrs = isAppLink(url) ? '' : ' target="_blank" rel="noopener noreferrer"';
      const idx = links.push(`<a href="${href}"${attrs}>${label}</a>`) - 1;
      return `\x00LINK${idx}\x00`;
    };
    // URL als Linktext: Umbruchstellen nach / ? # = & (<wbr>), damit lange URLs an Pfadgrenzen statt mitten im Wort
    // umbrechen; Kopieren und das Linkziel bleiben unverändert
    const urlLabel = (url) => url.replace(/(\/+|[?#=]|&amp;)/g, '$1<wbr>');
    // Satzzeichen am Ende gehören nicht zur URL; ")" nur, wenn keine Klammer offen ist
    const trimUrl = (url) => {
      let rest = '';
      for (;;) {
        const m = url.match(/(?:[.,;:!?'"]|&quot;)$/);
        if (m) { rest = m[0] + rest; url = url.slice(0, -m[0].length); continue; }
        if (url.endsWith(')') && (url.split('(').length < url.split(')').length)) {
          rest = ')' + rest; url = url.slice(0, -1); continue;
        }
        return [url, rest];
      }
    };
    text = text.replace(/\[([^\]\n]+)\]\(((?:https?:\/\/|mailto:|#\/|workspace:)[^\s)]+(?:\([^\s)]*\)[^\s)]*)*)\)/g,
      (_, label, url) => linkHtml(url, label));
    text = text.replace(/&lt;((?:https?:\/\/|mailto:)[^\s&]+(?:&amp;[^\s&]+)*)&gt;/g,
      (_, url) => linkHtml(url, urlLabel(url)));
    text = text.replace(/\bhttps?:\/\/(?:(?!&lt;|&gt;)[^\s<>"\x00])+/g, (m) => {
      const [url, rest] = trimUrl(m);
      return linkHtml(url, urlLabel(url)) + rest;
    });

    // Headings (## / ###)
    text = text.replace(/^######\s+(.+)$/gm, '<strong>$1</strong>');
    text = text.replace(/^#####\s+(.+)$/gm,  '<strong>$1</strong>');
    text = text.replace(/^####\s+(.+)$/gm,   '<strong>$1</strong>');
    text = text.replace(/^###\s+(.+)$/gm,    '<strong>$1</strong>');
    text = text.replace(/^##\s+(.+)$/gm,     '<strong style="font-size:1.05em">$1</strong>');
    text = text.replace(/^#\s+(.+)$/gm,      '<strong style="font-size:1.1em">$1</strong>');

    // Bold + italic
    text = text.replace(/\*\*\*(.+?)\*\*\*/g, '<strong><em>$1</em></strong>');
    text = text.replace(/\*\*(.+?)\*\*/g,     '<strong>$1</strong>');
    text = text.replace(/\*(.+?)\*/g,         '<em>$1</em>');
    text = text.replace(/_(.+?)_/g,           '<em>$1</em>');

    // Listen (- / * / + und 1. / 1)), mehrzeilige Einträge, Leerzeilen zwischen Einträgen, verschachtelt
    text = renderLists(text);

    // Tables (| col | col | with separator row)
    // Spaltenbreiten: der Browser gibt kurzen Spalten neben einer Spalte mit langem Fließtext nur ihre
    // Mindestbreite (Wort für Wort umbrochen). Darum je Spalte aus dem sichtbaren Text:
    // kurze Spalten (≤ TABLE_NOWRAP Zeichen) brechen gar nicht um, längere bekommen eine Mindestbreite
    // (längstes Wort, bei mittellangem Text etwa ein Drittel davon, höchstens TABLE_MIN_MAX ch).
    // Breite Tabellen scrollen waagrecht in .cv-table-wrap statt die Blase zu sprengen.
    const TABLE_NOWRAP = 16, TABLE_MIN_MAX = 26;
    const cellText = (c) => c
      .replace(/\x00(LINK|INLINE)(\d+)\x00/g, (_, k, i) => (k === 'LINK' ? links : inlineCodes)[+i] || '')
      .replace(/<[^>]*>/g, '').replace(/&[#\w]+;/g, 'x').replace(/[*_]/g, '').trim();
    text = text.replace(/^(\|.+\|\n)([ \t]*\|[ \t]*[-:]+[ \t]*(?:\|[ \t]*[-:]+[ \t]*)*\|?\n)((?:\|.+\|\n?)*)/gm, (_, header, _sep, body) => {
      const split = (line) => line.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
      const head = split(header);
      const rows = body.trim().split('\n').filter(Boolean).map(split);
      const cols = head.map((_, i) => {
        const texts = [head[i], ...rows.map(r => r[i] || '')].map(cellText);
        const maxLen  = Math.max(...texts.map(t => t.length));
        const maxWord = Math.max(...texts.map(t => Math.max(0, ...t.split(/\s+/).map(w => w.length))));
        if (maxLen <= TABLE_NOWRAP) return { cls: ' class="cv-nw"', style: '' };
        const min = Math.min(TABLE_MIN_MAX, Math.max(maxWord, Math.min(Math.ceil(maxLen / 3), 20)));
        return { cls: '', style: ` style="min-width:${min}ch"` };
      });
      const cell = (tag, c, i, withStyle) =>
        `<${tag}${cols[i]?.cls || ''}${withStyle ? cols[i]?.style || '' : ''}>${c}</${tag}>`;
      const headerHtml = '<tr>' + head.map((c, i) => cell('th', c, i, true)).join('') + '</tr>';
      const bodyHtml   = rows.map(r => '<tr>' + r.map((c, i) => cell('td', c, i, false)).join('') + '</tr>').join('');
      return `<div class="cv-table-wrap"><table><thead>${headerHtml}</thead><tbody>${bodyHtml}</tbody></table></div>`;
    });

    // Horizontal rules
    text = text.replace(/^---+$/gm, '<hr>');

    // Paragraphs: double newline → paragraph break, single → <br>
    text = text.split(/\n{2,}/).map(block => {
      const t = block.trim();
      if (/^<(ul|ol|pre|hr|table|div class="cv-table-wrap")/.test(t)) return block;
      // Block enthält nur eine hr → kein p-Wrapper
      if (t === '<hr>') return block;
      return '<p>' + block.replace(/\n/g, '<br>') + '</p>';
    }).join('\n');

    // Keine <br> zwischen oder neben List-Elementen
    text = text.replace(/<br>\s*(<\/?(?:li|ul|ol))/gi, '$1');
    text = text.replace(/(<\/?(?:li|ul|ol)[^>]*>)\s*<br>/gi, '$1');

    // Restore code blocks and inline code
    text = text.replace(/\x00CODE(\d+)\x00/g,   (_, i) => codeBlocks[i]);
    text = text.replace(/\x00INLINE(\d+)\x00/g, (_, i) => inlineCodes[i]);
    text = text.replace(/\x00LINK(\d+)\x00/g,   (_, i) => links[i]);

    return text;
  }

  // Listen zeilenweise: ein Eintrag umfasst seine Folgezeilen (eingerückt oder direkt anschließend),
  // Leerzeilen trennen Einträge nicht, solange danach ein Eintrag oder eingerückter Text folgt.
  // Tiefer eingerückte Einträge werden verschachtelt. Nummerierte Einträge behalten die Nummer aus
  // dem Text (<li value="N">), auch wenn die Liste durch Text oder Code unterbrochen ist.
  // Jede Liste kommt als eigene Zeile mit Leerzeilen davor/danach heraus (eigener Absatz-Block).
  function renderLists(text) {
    const ITEM = /^([ \t]*)([-*+]|\d{1,4}[.)])[ \t]+(.*)$/;
    const lines = text.split('\n');
    const indentOf = (s) => s.replace(/\t/g, '    ').length;
    const lineIndent = (l) => indentOf(l.match(/^[ \t]*/)[0]);
    const isBlank = (l) => !l || !l.trim();
    const item = (l) => {
      const m = l.match(ITEM);
      if (!m) return null;
      const ordered = /\d/.test(m[2]);
      return { indent: indentOf(m[1]), ordered, num: ordered ? parseInt(m[2], 10) : 0, text: m[3] };
    };
    let i = 0;

    // Eine Liste ab Zeile i auf Einrückung `indent`; endet vor der ersten Zeile, die nicht dazugehört
    function parseList(indent) {
      let html = '', type = null;
      while (i < lines.length) {
        const it = item(lines[i]);
        if (!it || it.indent < indent) break;
        const t = it.ordered ? 'ol' : 'ul';
        if (type && t !== type) { html += `</${type}>`; type = null; }   // Wechsel ul ↔ ol
        if (!type) { type = t; html += it.ordered ? (it.num !== 1 ? `<ol start="${it.num}">` : '<ol>') : '<ul>'; }
        i++;
        let body = it.text, gap = false;
        while (i < lines.length) {
          const l = lines[i];
          if (isBlank(l)) {
            // Leerzeilen: Eintrag geht weiter, wenn danach eingerückter Text oder ein Eintrag dieser Liste folgt
            let j = i; while (j < lines.length && isBlank(lines[j])) j++;
            if (j >= lines.length) break;
            const nx = item(lines[j]);
            if (nx ? nx.indent < indent : lineIndent(lines[j]) <= indent) break;
            gap = true; i = j; continue;
          }
          const sub = item(l);
          if (sub && sub.indent > indent) { body += parseList(sub.indent); gap = false; continue; }
          if (sub) break;                                                       // nächster Eintrag
          if (gap && lineIndent(l) <= indent) break;                            // Text nach Leerzeile ohne Einrückung
          body += (gap ? '<br><br>' : '<br>') + l.trim();                       // Folgezeile
          gap = false; i++;
        }
        html += it.ordered ? `<li value="${it.num}">${body}</li>` : `<li>${body}</li>`;
        // Leerzeilen zwischen zwei Einträgen derselben Ebene überspringen
        let j = i; while (j < lines.length && isBlank(lines[j])) j++;
        const nx = j < lines.length ? item(lines[j]) : null;
        if (nx && nx.indent >= indent && j > i) i = j;
      }
      return type ? html + `</${type}>` : html;
    }

    const out = [];
    while (i < lines.length) {
      const it = item(lines[i]);
      if (!it) { out.push(lines[i]); i++; continue; }
      out.push('', parseList(it.indent), '');
    }
    return out.join('\n');
  }

  const INFO_SVG = `<svg width="13" height="13" viewBox="0 0 16 16" fill="none" xmlns="http://www.w3.org/2000/svg"><circle cx="8" cy="8" r="7" stroke="currentColor" stroke-width="1.5"/><rect x="7.25" y="7" width="1.5" height="5" rx="0.75" fill="currentColor"/><circle cx="8" cy="4.5" r="1" fill="currentColor"/></svg>`;
  const COPY_SVG  = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg>`;
  const CHECK_SVG = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>`;

  function makeCopyBtn(rawText) {
    const btn = document.createElement('button');
    btn.className = 'cv-copy-btn';
    btn.title = t('copy');
    btn.innerHTML = COPY_SVG;
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      navigator.clipboard.writeText(rawText).then(() => {
        btn.innerHTML = CHECK_SVG;
        setTimeout(() => { btn.innerHTML = COPY_SVG; }, 1500);
      }).catch(() => {});
    });
    return btn;
  }

  // ── Datensatz-IDs verlinken ────────────────────────────────────────────────
  // IDs in einer Antwort (als `code` oder im Text; Muster HOST.idPattern, Standard UUID) löst die App
  // auf (HOST.lookupIds); gefundene werden zu Links auf den Datensatz (selbes Fenster). Ohne lookupIds: nichts.
  const UUID_RE = new RegExp((HOST.idPattern || /\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/).source, 'gi');
  const UUID_TEST = new RegExp(UUID_RE.source, 'i');   // ohne /g: test() ohne lastIndex-Zustand
  const ID_TYPE_LABELS = HOST.idTypeLabels || {};
  const idCache = new Map();   // id → Treffer oder null (nicht gefunden)

  async function resolveIds(ids) {
    if (typeof HOST.lookupIds !== 'function') return;
    const missing = ids.filter(id => !idCache.has(id));
    for (let i = 0; i < missing.length; i += 100) {
      const chunk = missing.slice(i, i + 100);
      try {
        const found = await HOST.lookupIds(chunk);
        if (!found) continue;   // bei Fehler nicht cachen, nächster Versuch bei der nächsten Antwort
        chunk.forEach(id => idCache.set(id, found[id] || null));
      } catch (_) { /* offline o.ä. */ }
    }
  }

  function idLink(id, hit, inner) {
    const a = document.createElement('a');
    a.href = hit.route;
    a.className = 'cv-id-link';
    const typ = ID_TYPE_LABELS[hit.type] || hit.type;
    a.title = `${typ}${hit.block_type ? ' (' + hit.block_type + ')' : ''}: ${hit.label}`;
    a.appendChild(inner);
    return a;
  }

  async function linkRecordIds(root) {
    // Kandidaten: Textknoten außerhalb von <a> und <pre>
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: n => (n.parentElement.closest('a, pre') ? NodeFilter.FILTER_REJECT
                        : (UUID_TEST.test(n.nodeValue) ?NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP)),
    });
    const nodes = [];
    for (let n; (n = walker.nextNode());) nodes.push(n);
    if (!nodes.length) return;
    const ids = [...new Set(nodes.flatMap(n => (n.nodeValue.match(UUID_RE) || []).map(s => s.toLowerCase())))];
    await resolveIds(ids);
    if (!ids.some(id => idCache.get(id))) return;

    for (const node of nodes) {
      if (!root.contains(node)) continue;
      const parent = node.parentElement;
      // `id` als Inline-Code: ganzes <code> verlinken
      if (parent.tagName === 'CODE' && parent.childNodes.length === 1) {
        const id = node.nodeValue.trim().toLowerCase();
        const hit = idCache.get(id);
        if (hit && node.nodeValue.trim().toLowerCase() === id) {
          const a = idLink(id, hit, document.createTextNode(''));
          parent.before(a);
          a.replaceChildren(parent);
          continue;
        }
      }
      // sonst: IDs im Fließtext einzeln ersetzen
      const text = node.nodeValue;
      const frag = document.createDocumentFragment();
      let last = 0, changed = false;
      text.replace(UUID_RE, (m, off) => {
        const hit = idCache.get(m.toLowerCase());
        if (!hit) return m;
        frag.appendChild(document.createTextNode(text.slice(last, off)));
        frag.appendChild(idLink(m.toLowerCase(), hit, document.createTextNode(m)));
        last = off + m.length;
        changed = true;
        return m;
      });
      if (!changed) continue;
      frag.appendChild(document.createTextNode(text.slice(last)));
      node.replaceWith(frag);
    }
  }

  // Ollama-Modellname gekürzt auf den ersten Teil („qwen4_moe:35b-a3b“ → „qwen4_moe“); die volle Bezeichnung steht
  // im Tooltip. Gibt es mehrere Varianten desselben Namens, bleibt das Tag dran, damit man sie unterscheiden kann.
  function shortModel(modelId) {
    const full = String(modelId).replace(/^ollama:/, '');
    const [base, ...tag] = full.split(':');
    const same = (modelList || []).filter(m => m.backend === 'ollama' && m.id.replace(/^ollama:/, '').split(':')[0] === base);
    return same.length > 1 && tag.length ? full : base;
  }

  function formatModelLabel(modelId) {
    if (!modelId || modelId === '(default)') return 'Claude';
    if (String(modelId).startsWith('ollama:')) return shortModel(modelId);
    if (modelId === 'sonnet') return 'Claude Sonnet';
    if (modelId === 'opus')   return 'Claude Opus';
    // Fallback für vollständige IDs: "claude-opus-4-6" → "Claude Opus 4.6"
    const parts = modelId.replace(/^claude-/, '').split('-');
    const name    = parts[0].charAt(0).toUpperCase() + parts[0].slice(1);
    const version = parts.slice(1).join('.');
    return version ? `Claude ${name} ${version}` : `Claude ${name}`;
  }

  // ── Modellwechsel-Empfehlung ────────────────────────────────────────────────
  // Skills geben im Chatbot als letzte Zeile „CMD_HINT_MODEL_CHANGE:<model>“ aus.
  // Die Zeile wird aus der Antwort entfernt und als eigener Hinweis darunter gezeigt.
  const MODEL_HINT_RE = /^[ \t>*_`]*CMD_HINT_MODEL_CHANGE:[ \t]*([A-Za-z0-9._-]+)[ \t*_`.]*$/gm;
  let modelCtl = null;   // { current(), switchTo(model) }, gesetzt in init()
  let modelList = null;  // [{id, backend, label}] aus GET chat/models; nur mit aktivem Ollama gesetzt
  let syncModelFromState = null;   // gesetzt in init(): Modell/Features aus dem Gesprächszustand übernehmen

  function extractModelHint(text) {
    if (modelCtl && modelCtl.backend() === 'ollama') return { text, model: null };   // Ollama kennt die Zeile nicht
    let model = null;
    const clean = String(text ?? '').replace(MODEL_HINT_RE, (_, m) => { model = m.toLowerCase(); return ''; });
    if (!model) return { text, model: null };
    if (model.includes('opus')) model = 'opus';
    else if (model.includes('sonnet')) model = 'sonnet';
    return { text: clean.replace(/\s+$/, ''), model };
  }

  function updateModelHint(el) {
    const model = el.dataset.model;
    const label = formatModelLabel(model);
    const active = modelCtl && modelCtl.current() === model;
    const canSwitch = modelCtl && modelCtl.allowed(model);
    el.classList.toggle('done', !!active);
    el.innerHTML = active
      ? `<span class="cv-model-hint-icon">✓</span><span>${t('modelActive', { label: _hEsc(label) })}</span>`
      : `<span class="cv-model-hint-icon">⚠</span><span>${t('modelRecommend', { label: _hEsc(label) })}</span>` +
        (canSwitch ? `<button type="button" class="cv-model-hint-btn">${t('modelSwitchBtn', { label: _hEsc(label) })}</button>` : '');
    const btn = el.querySelector('.cv-model-hint-btn');
    if (btn) btn.addEventListener('click', () => { btn.disabled = true; modelCtl.switchTo(model); });
  }

  function updateModelHints() {
    document.querySelectorAll('.cv-model-hint').forEach(updateModelHint);
  }

  function appendModelHint(container, model) {
    const el = document.createElement('div');
    el.className = 'cv-msg cv-model-hint';
    el.dataset.model = model;
    updateModelHint(el);
    container.appendChild(el);
  }

  // ── Workspace-Dateien (Ollama): Download und Bildvorschau über GET chat/file ──
  const IMG_EXT = /\.(png|jpe?g|webp|gif|svg)$/i;
  const wsBlobs = new Map();   // path → Promise<{url, type}>

  function loadWorkspaceFile(path) {
    if (!wsBlobs.has(path)) {
      wsBlobs.set(path, fetch(API + 'chat/file?path=' + encodeURIComponent(path))
        .then(async r => {
          if (!r.ok) { let m = ''; try { m = (await r.json()).detail || ''; } catch (_) {} throw new Error(m || ('HTTP ' + r.status)); }
          const blob = await r.blob();
          return { url: URL.createObjectURL(blob), type: blob.type };
        })
        .catch(e => { wsBlobs.delete(path); throw e; }));
    }
    return wsBlobs.get(path);
  }

  // Existenz einer Workspace-Datei ohne Download (GET chat/file/info): true / false (404) / null (unbekannt)
  const wsExists = new Map();   // path → Promise<boolean|null>
  function checkWorkspaceFile(path) {
    if (!wsExists.has(path)) {
      wsExists.set(path, fetch(API + 'chat/file/info?path=' + encodeURIComponent(path))
        .then(r => (r.ok ? true : r.status === 404 ? false : null))
        .catch(() => null)
        .then(v => { if (v !== false) wsExists.delete(path); return v; }));   // nur "fehlt" bleibt gemerkt
    }
    return wsExists.get(path);
  }

  function markMissing(a, path) {
    a.classList.add('failed');
    a.title = path + ': ' + t('fileMissing');
  }

  function showImageOverlay(src) {
    const ov = document.createElement('div');
    ov.className = 'cv-img-overlay';
    const img = document.createElement('img');
    img.src = src;
    ov.appendChild(img);
    const close = () => { ov.remove(); document.removeEventListener('keydown', onKey, true); };
    const onKey = e => { if (e.key === 'Escape') { e.stopPropagation(); close(); } };
    ov.addEventListener('click', close);
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(ov);
  }

  function wireWorkspaceContent(div) {
    div.querySelectorAll('img.cv-svg-img').forEach(img => img.addEventListener('click', () => showImageOverlay(img.src)));
    div.querySelectorAll('a.cv-ws-link').forEach(a => {
      let path = a.dataset.wsPath || '';
      try { path = decodeURIComponent(path); } catch (_) { /* roh lassen */ }
      a.title = path;
      const isImg = IMG_EXT.test(path);
      a.addEventListener('click', async e => {
        e.preventDefault();
        try {
          const f = await loadWorkspaceFile(path);
          if (isImg) { showImageOverlay(f.url); return; }
          const dl = document.createElement('a');
          dl.href = f.url;
          dl.download = path.split('/').pop();
          document.body.appendChild(dl);
          dl.click();
          dl.remove();
        } catch (err) { a.classList.add('failed'); a.title = path + ': ' + err.message; }
      });
      if (!isImg) {   // Links auf fehlende Dateien sofort rot und durchgestrichen, wie fehlende Bilder
        checkWorkspaceFile(path).then(ok => { if (ok === false) markMissing(a, path); });
      }
      if (isImg) {   // Vorschau unter dem Link
        loadWorkspaceFile(path).then(f => {
          const img = document.createElement('img');
          img.className = 'cv-ws-thumb';
          img.src = f.url;
          img.alt = path;
          img.addEventListener('click', () => showImageOverlay(f.url));
          a.after(img);
        }).catch(err => { a.classList.add('failed'); a.title = path + ': ' + err.message; });
      }
    });
  }

  // Hooks, die init() setzt: Text als neue Nachricht senden / letzte Frage des Nutzers
  const chatHooks = { send: null, lastUser: null, reloadModels: null, ollamaStarting: null };
  // Ollama answers again (last models check): "server is switched off" errors are obsolete — not shown any more
  let ollamaReachable = false;

  // Zeitleiste der Schritte (Ollama): Werkzeugaufrufe und Hinweise (Denktext steht in den 💭-Boxen).
  // live = mit Auszügen der Ergebnisse.
  function toolLine(s) {
    if (s.kind !== 'tool') return 'ℹ ' + (s.text || '');
    const state = s.ok === undefined ? '…' : (s.ok ? '✓' : '✗');
    return `${state} ${s.name}${s.args_short ? ' ' + s.args_short : ''}${s.ms != null ? ` (${s.ms} ms)` : ''}`;
  }
  function renderSteps(steps, { live = false } = {}) {
    const ul = document.createElement('div');
    ul.className = 'cv-steps';
    (steps || []).forEach(s => {
      if (s.kind === 'thinking') return;
      const row = document.createElement('div');
      row.className = 'cv-step cv-step-' + s.kind + (s.ok === false ? ' failed' : '');
      row.textContent = toolLine(s);
      if (live && s.kind === 'tool' && s.excerpt) {
        const ex = document.createElement('div');
        ex.className = 'cv-step-excerpt';
        ex.textContent = s.excerpt;
        row.appendChild(ex);
      }
      ul.appendChild(row);
    });
    return ul;
  }

  // Aufeinanderfolgende Schritte gleicher Art bilden eine Box: 💭 Denken bzw. 🔧 Werkzeuge (+ Hinweise).
  // key = Index des ersten Schritts + Art — stabil, weil der Dienst Schritte nur anhängt.
  function stepGroups(steps) {
    const groups = [];
    (steps || []).forEach((s, i) => {
      const kind = s.kind === 'thinking' ? 'think' : 'tools';
      let g = groups[groups.length - 1];
      if (!g || g.kind !== kind) { g = { kind, steps: [], key: i + ':' + kind }; groups.push(g); }
      g.steps.push(s);
    });
    return groups;
  }
  const groupText = g => g.steps.map(s => (s.text || '').trim()).filter(Boolean).join('\n\n');
  const oneLine = txt => String(txt || '').trim().replace(/\s+/g, ' ');
  function toolsLabel(steps) {
    const tools = steps.filter(s => s.kind === 'tool');
    const n = tools.length || steps.length;
    return { label: '🔧 ' + (n === 1 ? t('boxTool') : t('boxTools', { n })),
             count: n === 1 ? t('sumTool') : t('sumTools', { n }),
             summary: (tools.length ? tools : steps).map(s => s.kind === 'tool' ? (s.ok === false ? '✗ ' : '') + s.name : oneLine(s.text)).join(', ') };
  }

  // Laufende Box: Kopfzeile „💭 THINKING …“ / „🔧 WORKING …“, darunter die letzten Zeilen (9 bzw. 5), die
  // durchlaufen — der Inhalt sitzt unten (column-reverse), was oben herausläuft, wird abgeschnitten.
  // g.kind 'write' = die Antwort im Aufbau (g.text, Modus „Schritte“): „✍️ WRITING …“, letzte 9 Zeilen
  const LIVE_HEAD = { think: ['💭', 'boxThinking'], tools: ['🔧', 'boxWorking'], write: ['✍️', 'boxWriting'] };
  function liveBox(g) {
    const box = document.createElement('div');
    box.className = 'cv-sbox cv-sbox-live cv-sbox-' + g.kind;
    const head = document.createElement('div');
    head.className = 'cv-sbox-head';
    const [icon, label] = LIVE_HEAD[g.kind];
    head.innerHTML = `${icon} ${escapeHtml(t(label))} <span class="cv-sbox-dots">…</span>`;
    box.appendChild(head);
    const body = document.createElement('div');
    body.className = 'cv-sbox-body';
    const inner = document.createElement('div');
    if (g.kind === 'write') inner.textContent = g.text.slice(-2000);
    else if (g.kind === 'think') inner.textContent = groupText(g);
    else g.steps.forEach(s => {
      const row = document.createElement('div');
      row.className = 'cv-step cv-step-' + s.kind + (s.ok === false ? ' failed' : '');
      row.textContent = toolLine(s);
      inner.appendChild(row);
    });
    body.appendChild(inner);
    box.appendChild(body);
    return box;
  }

  // Abgeschlossene Box: eine Zeile „💭 THOUGHTS – …“ / „🔧 3 TOOLS – a, b, c“, aufklappbar.
  // openSet merkt sich aufgeklappte Boxen über das häufige Neuzeichnen hinweg.
  // flat (under the answer): the summary line stands outside, the expanded content is the box; `sub` = a nested
  // box inside it (the tools inside the thoughts)
  function doneBox(kind, { text = '', steps = [], key = null, openSet = null, live = false, flat = false, sub = null } = {}) {
    const d = document.createElement('details');
    d.className = (flat ? 'cv-sbox-flat' : 'cv-sbox') + ' cv-sbox-done cv-sbox-' + kind;
    // flat (unter der Antwort): nur „Thoughts“ / „3 Tools“, ohne Emoji und ohne Zusammenfassung
    const { label, summary } = flat
      ? { label: kind === 'think' ? t('sumThoughts') : toolsLabel(steps).count, summary: '' }
      : kind === 'think' ? { label: '💭 ' + t('boxThoughts'), summary: oneLine(text) } : toolsLabel(steps);
    const sum = document.createElement('summary');
    sum.innerHTML = `<span class="cv-sbox-label">${escapeHtml(label)}</span>` +
      (summary ? `<span class="cv-sbox-sum">– ${escapeHtml(summary)}</span>` : '');
    d.appendChild(sum);
    const content = flat ? document.createElement('div') : d;
    if (flat) { content.className = 'cv-sbox cv-sbox-content'; d.appendChild(content); }
    if (kind === 'think') {
      const full = document.createElement('div');
      full.className = 'cv-sbox-full';
      full.textContent = text;
      content.appendChild(full);
    } else {
      content.appendChild(renderSteps(steps, { live }));
    }
    if (sub) content.appendChild(sub);
    if (openSet && key) {
      d.open = openSet.has(key);
      d.addEventListener('toggle', () => { d.open ? openSet.add(key) : openSet.delete(key); });
    }
    return d;
  }

  // Live-Ansicht: die aktuelle Gruppe läuft offen mit, abgeschlossene stehen eingeklappt darüber.
  const liveOpen = new Set();

  function renderLiveSteps(steps, mode, answering) {
    // "thinking only": all thinking steps form one box (the tool calls between them are not shown);
    // key = index of the first thinking step — stable, the service only appends steps
    const think = (steps || []).filter(s => s.kind === 'thinking');
    const first = (steps || []).findIndex(s => s.kind === 'thinking');
    const groups = mode !== 'thinking' ? stepGroups(steps)
      : think.length ? [{ kind: 'think', steps: think, key: first + ':think' }] : [];
    const wrap = document.createElement('div');
    wrap.className = 'cv-sboxes';
    // die Antwort wird schon geschrieben → alle Gruppen sind abgeschlossen; sonst läuft die letzte noch
    const current = answering ? null : groups[groups.length - 1];
    groups.forEach(g => {
      if (g === current) { wrap.appendChild(liveBox(g)); return; }
      wrap.appendChild(g.kind === 'think'
        ? doneBox('think', { text: groupText(g), key: g.key, openSet: liveOpen })
        : doneBox('tools', { steps: g.steps, key: g.key, openSet: liveOpen, live: true }));
    });
    return wrap;
  }

  // Unter einer fertigen Ollama-Antwort: Zeile „💭 THOUGHTS – …“ (aufklappbar, darin die Werkzeuge), Hinweis „unvollständig“
  function appendAnswerExtras(div, extra) {
    if (!extra) return;
    const steps = (extra.steps || []).filter(s => s.kind !== 'thinking');
    if (extra.thinking || steps.length) {
      const wrap = document.createElement('div');
      wrap.className = 'cv-sboxes cv-sboxes-final';
      const tools = steps.length ? doneBox('tools', { steps, flat: true }) : null;
      wrap.appendChild(extra.thinking ? doneBox('think', { text: extra.thinking, flat: true, sub: tools }) : tools);
      div.appendChild(wrap);
    }
    if (extra.generated && extra.generated.length) {   // erzeugte Bilder, die die Antwort nicht selbst verlinkt
      const g = document.createElement('div');
      g.className = 'cv-generated';
      extra.generated.forEach(p => {
        const a = document.createElement('a');
        a.href = '#';
        a.className = 'cv-ws-link';
        a.dataset.wsPath = encodeURIComponent(p).replace(/%2F/g, '/');
        a.textContent = p.split('/').pop();
        g.appendChild(a);
      });
      wireWorkspaceContent(g);
      div.appendChild(g);
    }
    if (extra.unfinished) {
      const box = document.createElement('div');
      box.className = 'cv-unfinished';
      box.innerHTML = `<span>⚠ ${escapeHtml(t('unfinished'))}</span>`;
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'cv-model-hint-btn';
      b.textContent = t('finishOpen');
      b.addEventListener('click', () => { b.disabled = true; if (chatHooks.send) chatHooks.send(t('finishPrompt')); });
      box.appendChild(b);
      div.appendChild(box);
    }
  }

  // Ollama-Host einschalten (Webhook-Schalter im Dienst), danach bis zu ~3 min warten, bis der Proxy antwortet
  async function powerOnOllama(btn) {
    const label = btn.textContent;
    btn.disabled = true;
    btn.textContent = t('powerStarting');
    // The banner shows "start requested, please wait" from the accepted request until Ollama answers / gives up
    const starting = on => { if (chatHooks.ollamaStarting) chatHooks.ollamaStarting(on); };
    const fail = msg => { starting(false); btn.disabled = false; btn.textContent = label; if (msg) btn.title = msg; };
    try {
      const r = await fetch(API + 'chat/ollama/power', { method: 'POST' });
      if (!r.ok) {
        let d = ''; try { d = (await r.json()).detail || ''; } catch (e) { /* kein JSON */ }
        return fail(t('powerFailed', { error: d || r.status }));
      }
      starting(true);
      for (let i = 0; i < 36; i++) {
        await new Promise(res => setTimeout(res, 5000));
        const m = await fetch(API + 'chat/models?fresh=1').then(x => x.ok ? x.json() : null).catch(() => null);
        if (m && !m.ollama_error) { starting(false); if (chatHooks.reloadModels) chatHooks.reloadModels(true); btn.textContent = '✓'; return; }
      }
      fail(t('powerTimeout'));
    } catch (e) { fail(t('powerFailed', { error: String(e && e.message || e) })); }
  }

  function powerButton() {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'cv-model-hint-btn';
    b.textContent = t('powerOn');
    b.addEventListener('click', () => powerOnOllama(b));
    return b;
  }

  // Unter einem Fehler: erneut senden bzw. fortsetzen
  function appendErrorActions(div, extra) {
    const bar = document.createElement('div');
    bar.className = 'cv-error-actions';
    if (extra && extra.powerOff) bar.appendChild(powerButton());
    [['retry', () => chatHooks.lastUser && chatHooks.lastUser()], ['proceed', () => t('proceedPrompt')]].forEach(([key, text]) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'cv-model-hint-btn';
      b.textContent = t(key);
      b.addEventListener('click', () => { const v = text(); if (v && chatHooks.send) chatHooks.send(v); });
      bar.appendChild(b);
    });
    div.appendChild(bar);
  }

  // Chat folgt dem Ende (auch beim Denken), bis der Nutzer selbst nach oben scrollt; Absenden / Ende erreichen = wieder folgen
  function stick(el) { if (el._follow !== false) el.scrollTop = el.scrollHeight; }
  function trackFollow(el) {
    let lastTop = 0;
    el.addEventListener('scroll', () => {
      const top = el.scrollTop;
      if (el.scrollHeight - top - el.clientHeight < 40) el._follow = true;       // am Ende: wieder automatisch folgen
      else if (top < lastTop) el._follow = false;                                 // Nutzer scrollt nach oben
      lastTop = top;
    }, { passive: true });
    // Inhalt wächst auch zwischen zwei Renderings (Bilder laden, Details klappen auf): beim Folgen am Ende bleiben
    const follow = () => stick(el);
    new MutationObserver(follow).observe(el, { childList: true, subtree: true, characterData: true });
    el.addEventListener('load', follow, true);
  }

  function appendMessage(container, role, text, meta, extra) {
    const div = document.createElement('div');
    div.className = `cv-msg ${role}`;
    let hintModel = null;
    if (role === 'assistant') ({ text, model: hintModel } = extractModelHint(text));
    const finish = () => {
      if (hintModel) appendModelHint(container, hintModel);
      stick(container);
    };
    if (role === 'assistant') {
      div.innerHTML = renderMarkdown(text);
      linkRecordIds(div);
      wireWorkspaceContent(div);
      div.appendChild(makeCopyBtn(text));
      appendAnswerExtras(div, extra);
      if (meta) {
        const secs = (meta.elapsedMs / 1000).toFixed(1);
        const tokStr = meta.totalTokens != null ? `<br>${t('tipTokens')}: ${(meta.totalTokens / 1000).toFixed(1)}k` : '';
        const infoWrap = document.createElement('span');
        infoWrap.className = 'cv-msg-info-wrap';
        infoWrap.innerHTML = `<span class="cv-msg-info-icon">${INFO_SVG}</span>` +
          `<div class="cv-msg-tooltip">Session: ${escapeHtml(meta.sessionId)}<br>${t('tipTime')}: ${secs}s${tokStr}</div>`;
        const outerWrap = document.createElement('div');
        outerWrap.className = 'cv-msg-assistant-wrap';
        outerWrap.appendChild(div);
        outerWrap.appendChild(infoWrap);
        container.appendChild(outerWrap);
        finish();
        return div;
      }
    } else {
      div.textContent = text;
      div.appendChild(makeCopyBtn(text));
      if (role === 'user' && extra && extra.attachments && extra.attachments.length) {
        // hochgeladene Dokumente als Links unten in der Frage (Download über chat/file)
        const bar = document.createElement('div');
        bar.className = 'cv-user-files';
        extra.attachments.forEach(a => {
          const l = document.createElement('a');
          l.href = '#';
          l.className = 'cv-ws-link';
          l.dataset.wsPath = encodeURIComponent(a.path).replace(/%2F/g, '/');
          l.textContent = a.name || a.path.split('/').pop();
          bar.appendChild(l);
        });
        wireWorkspaceContent(bar);
        div.appendChild(bar);
      }
      if (role === 'error' && extra && extra.powerOff) div.dataset.powerOff = '1';
      if (role === 'error' && extra && extra.actions) appendErrorActions(div, extra);
    }
    container.appendChild(div);
    finish();
    return div;
  }

  function appendTyping(container, startMs) {
    const div = document.createElement('div');
    div.className = 'cv-msg typing';
    div.innerHTML = `
      <div class="cv-typing-dots"><span></span><span></span><span></span></div>
      <span>${escapeHtml(t(modelCtl && modelCtl.backend() === 'ollama' ? 'thinkingOllama' : 'thinking'))} <span class="cv-typing-time">(0s)</span></span>
    `;
    container.appendChild(div);
    stick(container);
    const timeEl = div.querySelector('.cv-typing-time');
    const start = startMs || Date.now();
    div._timer = setInterval(() => {
      timeEl.textContent = `(${Math.floor((Date.now() - start) / 1000)}s)`;
    }, 1000);
    div.remove = () => {
      clearInterval(div._timer);
      if (div._slowHint && div._slowHint.parentNode) div._slowHint.parentNode.removeChild(div._slowHint);
      div.parentNode && div.parentNode.removeChild(div);
    };
    div.showSlowHint = (onCancel) => {
      const hint = document.createElement('div');
      hint.className = 'cv-msg cv-slow-hint';
      hint.innerHTML = `<span>⏳ ${escapeHtml(t('slow'))}</span><button type="button" class="cv-cancel-btn">${escapeHtml(t('cancel'))}</button>`;
      hint.querySelector('.cv-cancel-btn').addEventListener('click', onCancel);
      container.appendChild(hint);
      stick(container);
      div._slowHint = hint;
    };
    return div;
  }

  /**
   * Page state of the host app → classes on <body> (rules in chat-widget.css, app rules in its own theme):
   *   cv-chat-host-hidden   one of HOST.hideWhenVisible is shown (e.g. login dialog) — no chat at all
   *   cv-chat-host-modal    a HOST.modalSelector element (except HOST.modalExclude) or an open <dialog> is shown
   *                         — no chat on phones (compact query) meanwhile
   *   cv-chat-host-overlap  one of HOST.overlapWhenVisible is shown (e.g. a settings dialog that may cover the chat)
   * HOST.onLinkHash {pattern, handler}: a hashchange to a matching hash (chat link into the open page) runs handler.
   */
  function hostSync() {
    const sel = v => (Array.isArray(v) ? v : v ? [v] : []).join(', ');
    const hideSel = sel(HOST.hideWhenVisible), overlapSel = sel(HOST.overlapWhenVisible), modalSel = sel(HOST.modalSelector);
    // Visible: not display:none and laid out (getClientRects — offsetParent is null for fixed backdrops)
    const shown = el => !!el && el.style.display !== 'none' && el.getClientRects().length > 0;
    const anyShown = s => !!s && [...document.querySelectorAll(s)].some(shown);
    const excluded = el => !!HOST.modalExclude && el.matches(HOST.modalExclude);
    function sync() {
      const b = document.body;
      // hidden: inline style + computed display, not layout — the backdrops may not be laid out yet while the page starts
      b.classList.toggle('cv-chat-host-hidden', !!hideSel && [...document.querySelectorAll(hideSel)].some(el => el.style.display !== 'none' && getComputedStyle(el).display !== 'none'));
      b.classList.toggle('cv-chat-host-overlap', anyShown(overlapSel));
      b.classList.toggle('cv-chat-host-modal', (!!modalSel && [...document.querySelectorAll(modalSel)].some(el => !excluded(el) && shown(el)))
        || !!document.querySelector('dialog[open]'));
    }
    // Whole body: modals / dialogs added later and visibility changes of ancestors count too; one sync per frame
    let queued = false;
    const schedule = () => {
      if (queued) return;
      queued = true;
      requestAnimationFrame(() => { queued = false; sync(); });
    };
    new MutationObserver(schedule).observe(document.body,
      { subtree: true, childList: true, attributes: true, attributeFilter: ['style', 'class', 'open', 'hidden'] });
    sync();
    const lh = HOST.onLinkHash;
    if (lh && typeof lh.handler === 'function') {
      window.addEventListener('hashchange', () => {
        if (!lh.pattern || lh.pattern.test(location.hash)) { try { lh.handler(location.hash); } catch (_) { /* host hook */ } }
      });
    }
  }

  function init() {
    injectStyles();
    hostSync();
    const { bubble, panel, sideBtn } = buildHTML();
    const messagesEl = panel.querySelector('#cv-chat-messages');
    trackFollow(messagesEl);
    const inputEl = panel.querySelector('#cv-chat-input');
    const sendBtn = panel.querySelector('#cv-chat-send');
    const clearBtn  = panel.querySelector('#cv-chat-clear');
    const infoEl    = panel.querySelector('#cv-chat-info');
    const infoText  = panel.querySelector('#cv-chat-info-text');

    // Tokenverbrauch der Session (Summe aller Aufrufe, vom Chatbot-Dienst geliefert)
    let infoLines = '';
    function updateInfoTitle() {
      const lines = [`Session: ${sessionId || t('infoNew')}`];
      const u = usage;
      if (u) {
        const n = v => (v || 0).toLocaleString(LOCALE);
        lines.push(
          '',
          t('usageHead', { calls: u.calls, api: u.api_calls }),
          `  ${t('usageIn')}${n(u.input)}`,
          `  ${t('usageCw')}${n(u.cache_write)}`,
          `  ${t('usageCr')}${n(u.cache_read)}`,
          `  ${t('usageOut')}${n(u.output)}`,
          `  ${t('usageTotal')}${n(u.total)}`,
          `${t('usageCost')}: $${(u.cost_usd || 0).toFixed(2)}`,
        );
      } else {
        lines.push('', t('usageNone'));
      }
      // The view context that goes with the next message (the service turns it into the [View: …] line)
      try {
        const c = currentViewContext();
        const flat = v => String(v == null ? '' : v).replace(/\s+/g, ' ').trim();
        const ctxl = [];
        if (c && typeof c === 'object') {
          if (c.area || c.view) ctxl.push(t('ctxArea') + flat(c.area || c.view) + (c.area && c.view ? ' (' + flat(c.view) + ')' : ''));
          if (c.board) ctxl.push(t('ctxBoard') + flat(c.board));
          if (c.record && c.record.id) ctxl.push(t('ctxRecord') + [c.record.type, c.record.id, c.record.title && '„' + flat(c.record.title) + '“'].filter(Boolean).map(flat).join(' '));
          if (Array.isArray(c.tabs) && c.tabs.length) ctxl.push(t('ctxTabs') + c.tabs.slice(0, 3).map(flat).join(' › '));
          if (c.note) ctxl.push(t('ctxNote') + flat(c.note).slice(0, 200));
          if (Array.isArray(c.details)) c.details.slice(0, 6).forEach(d => { if (flat(d)) ctxl.push(flat(d).slice(0, 400)); });
          if (c.url) ctxl.push(t('ctxUrl') + flat(c.url));
        }
        lines.push('', t('ctxHead'), ...(ctxl.length ? ctxl.map(l => '  ' + l) : ['  ' + t('ctxNone')]));
      } catch (_) { /* no context available */ }
      infoLines = lines.join('\n');
      infoText.textContent = infoLines;
          }

    function updateBubbleState() {
      const open = panel.classList.contains('open');
      bubble.classList.toggle('pending', busy && !open);
      bubble.classList.toggle('done',    !busy && responseReady && !open);
      // Session läuft bald ab (Warnung im Fenster steht schon): gelb pulsieren, solange zu
      bubble.classList.toggle('expiring', warnShown && !sessionDead && !busy && !responseReady && !open
        && history.length > 0);
    }


    // Settings → Zugangsdaten can switch the chatbot off: hide bubble and panel.
    // If the config can't be fetched (service down), the widget stays visible as before.
    window.cvChatSetEnabled = enabled => {
      document.body.classList.toggle('cv-chat-disabled', !enabled);
      if (!enabled) { panel.classList.remove('open'); updateBubbleState(); updateSide(); }
      else { checkReachable(); updateSide(); }
    };
    fetch(API + 'chat/config')
      .then(r => r.ok ? r.json() : null)
      .then(cfg => { if (cfg) window.cvChatSetEnabled(cfg.enabled !== false); })
      .catch(() => {});

    // Reachability of the Claude proxy: at start and every 5 min while the chatbot is on.
    // Unreachable → grey, faded bubble with a hint on hover/tap.
    const offlineTip = document.createElement('div');
    offlineTip.id = 'cv-chat-offline-tip';
    document.body.appendChild(offlineTip);
    let offline = false, tipTimer = null, checking = null;
    const TIP_DEFAULT = t('offlineDefault');
    // status = diagnosis from /api/chat/status ({ok, message, hint, checks: [{key, label, ok, detail, hint}]})
    function setStatus(status) {
      const v = !!status && status.ok === false;
      offline = v;
      window.cvChatOffline = v;
      window.cvChatStatus = status;
      // Version of the chat bot (service + widget, file VERSION) as tooltip of the header title
      if (status && status.version) {
        panel.querySelector('.cv-chat-brand')?.setAttribute('title', 'Chatbot v' + status.version);
        // …and in gray after the burger menu's last entry (data-ver, shown via ::before — chat-widget.css)
        panel.querySelector('#cv-chat-settings')?.setAttribute('data-ver', status.version);
      }
      bubble.classList.toggle('offline', v);
      const msg = v ? (status.message || TIP_DEFAULT) : '';
      offlineTip.innerHTML = '';
      if (v) {
        const head = document.createElement('div');
        head.style.fontWeight = '600';
        head.textContent = t('offlineHead') + msg.replace(/\.$/, '') + '.';
        offlineTip.appendChild(head);
        if (status.hint) offlineTip.insertAdjacentHTML('beforeend', window.cvChatHintHtml(status.hint));
        const more = document.createElement('div');
        more.style.cssText = 'margin-top:6px;opacity:.75';
        more.textContent = t('details', { path: HOST.settingsPath || t('settingsPath') });
        offlineTip.appendChild(more);
      }
      bubble.title = v ? '' : t('open');
      bubble.setAttribute('aria-label', v ? t('offlineHead') + msg : t('open'));
      if (!v) hideOfflineTip();
      window.dispatchEvent(new CustomEvent('cv-chat-status', { detail: { offline: v, status } }));
    }
    function showOfflineTip(autoHideMs) {
      if (!offline) return;
      offlineTip.classList.add('show');
      clearTimeout(tipTimer);
      if (autoHideMs) tipTimer = setTimeout(hideOfflineTip, autoHideMs);
    }
    function hideOfflineTip() { clearTimeout(tipTimer); offlineTip.classList.remove('show'); }
    const CONTAINER_HINT = t('containerHint', { dir: HOST.composeDir || 'CV-App' });
    const containerDown = detail => ({
      ok: false,
      message: t('containerDown'),
      hint: CONTAINER_HINT,
      checks: [
        { key: 'container', label: t('cContainer'), ok: false, detail,
          hint: CONTAINER_HINT },
        { key: 'proxy',  label: t('cProxy'),  ok: null, detail: t('notChecked') },
        { key: 'claude', label: t('cClaude'), ok: null, detail: t('notChecked') },
      ],
    });
    // Returns a promise resolving to the diagnosis (null = unknown / chatbot disabled).
    // Concurrent calls share the request in flight; fresh = proxy re-checks Claude without cache.
    function checkReachable(fresh = false) {
      if (document.body.classList.contains('cv-chat-disabled')) return Promise.resolve(null);
      if (checking) return checking;
      checking = (async () => {
        try {
          const r = await fetch(API + 'chat/status' + (fresh ? '?fresh=1' : ''), { cache: 'no-store' });
          if (r.status === 401 || r.status === 403) return null;  // not logged in: leave as is
          if (!r.ok) {
            // the app's proxy (nginx / Express) answers 502/503/504 when the chatbot container is down
            const st = [502, 503, 504].includes(r.status)
              ? containerDown(t('noAnswer', { status: r.status }))
              : { ok: false, message: t('statusFailed', { status: r.status }), hint: t('statusFailedHint'), checks: [] };
            setStatus(st);
            return st;
          }
          const s = await r.json();
          if (s.enabled === false) { window.cvChatSetEnabled(false); return null; }
          setStatus(s);
          return s;
        } catch (_) {
          const st = { ok: false, message: t('serverDown'), hint: t('serverDownHint'), checks: [] };
          setStatus(st);
          return st;
        } finally {
          checking = null;
        }
      })();
      return checking;
    }
    window.cvChatCheckReachable = checkReachable;
    checkReachable();
    setInterval(() => { if (!document.hidden) checkReachable(); }, 5 * 60 * 1000);
    let tipLeaveTimer = null;
    const leaveSoon = () => { clearTimeout(tipLeaveTimer); tipLeaveTimer = setTimeout(hideOfflineTip, 350); };
    const stay = () => clearTimeout(tipLeaveTimer);
    bubble.addEventListener('mouseenter', () => { stay(); showOfflineTip(); });
    bubble.addEventListener('mouseleave', leaveSoon);
    offlineTip.addEventListener('mouseenter', () => { stay(); clearTimeout(tipTimer); });
    offlineTip.addEventListener('mouseleave', leaveSoon);
    // Tap/click while offline: show the hint and check again instead of opening the panel
    bubble.addEventListener('click', e => {
      if (!offline) return;
      e.stopImmediatePropagation();
      showOfflineTip(6000);
      checkReachable();
    }, true);

    const modelEl = panel.querySelector('#cv-chat-model');
    let currentModel = 'sonnet';

    const backendOf = m => String(m).startsWith('ollama:') ? 'ollama' : 'claude';

    // Label im Header: gekürzter Name, Tooltip = volle Bezeichnung (bei Ollama)
    function refreshModelLabel() {
      modelEl.textContent = formatModelLabel(currentModel);
      modelEl.title = backendOf(currentModel) === 'ollama'
        ? currentModel.slice(7) + ' – ' + t('modelClick') : t('modelClick');
    }

    // Modellliste: nur wenn Ollama aktiv ist, wird aus dem Klick-Toggle sonnet/opus ein Menü (Claude + Ollama)
    function loadModels(fresh) {
      return fetch(API + 'chat/models' + (fresh ? '?fresh=1' : ''))
        .then(r => r.ok ? r.json() : null)
        .then(data => {
          if (!data) return;
          modelList = data.ollama ? data.models : null;
          modelOllamaError = data.ollama_error || '';
          ollamaReachable = !!data.ollama && !modelOllamaError;
          if (ollamaReachable) messagesEl.querySelectorAll('.cv-msg.error[data-power-off]').forEach(el => el.remove());
          modelPowerOff = !!(data.ollama_power && data.ollama_power.on === false);
          modelClaudeError = data.claude_error || '';
          modelDefaults = data.defaults || {};
          if (data.current) { currentModel = data.current; refreshModelLabel(); }
          updateModelHints();
          updateBackendWarn();
        })
        .catch(() => {});
    }
    let modelOllamaError = '', modelClaudeError = '', modelDefaults = {}, modelPowerOff = false;
    let ollamaStarting = false;   // start of the Ollama host requested (powerOnOllama), proxy not answering yet
    chatHooks.ollamaStarting = on => { ollamaStarting = !!on; updateBackendWarn(); };
    // nach dem Start von Ollama: Liste neu laden und ein offenes Menü neu zeichnen (Fehlertext → Modelle)
    chatHooks.reloadModels = fresh => loadModels(fresh).then(() => {
      if (panel.querySelector('#cv-chat-model-menu')) { closeModelMenu(); buildModelMenu(); }
    });

    // Banner: das aktive Modell gehört zu einem ausgefallenen Backend → Hinweis + Wechsel auf das Standardmodell des anderen
    const warnEl = document.createElement('div');
    warnEl.id = 'cv-chat-backend-warn';
    warnEl.hidden = true;
    messagesEl.parentNode.insertBefore(warnEl, messagesEl);
    function updateBackendWarn() {
      const cur = backendOf(currentModel);
      const err = !modelList ? '' : (cur === 'ollama' ? modelOllamaError : modelClaudeError);
      warnEl.hidden = !err;
      warnEl.textContent = '';
      // Start requested: a "please wait" hint instead of the error (and no second start button)
      const waiting = cur === 'ollama' && ollamaStarting;
      warnEl.classList.toggle('starting', !!err && waiting);
      if (!err) return;
      // ⚠ groß links neben dem Text; Zeilenumbruch nach dem ersten „: “ (Titel / Ursache), Buttons darunter
      const body = document.createElement('div');
      body.className = 'cv-warn-body';
      const icon = document.createElement('span');
      icon.className = 'cv-warn-icon';
      icon.textContent = waiting ? '⏳' : '⚠';
      const msg = document.createElement('div');
      msg.className = 'cv-warn-text';
      const full = waiting ? t('powerRequested') : t(cur === 'ollama' ? 'backendDownOllama' : 'backendDownClaude', { error: err });
      const cut = waiting ? -1 : full.indexOf(': ');
      let lines = cut < 0 ? [full] : [full.slice(0, cut + 1), full.slice(cut + 2)];
      // Cause = title ("Ollama proxy not reachable: Ollama proxy not reachable.") → only once
      const norm = x => x.replace(/[\s.:…]+$/, '').trim().toLowerCase();
      if (lines.length === 2 && norm(lines[0]) === norm(lines[1])) lines = [lines[1]];
      lines.forEach(line => {
        const l = document.createElement('div');
        l.textContent = line;
        msg.appendChild(l);
      });
      body.append(icon, msg);
      warnEl.appendChild(body);
      const actions = document.createElement('div');
      actions.className = 'cv-warn-actions';
      if (cur === 'ollama' && modelPowerOff && !waiting) { const pb = powerButton(); pb.textContent = t('powerStart'); actions.appendChild(pb); }
      const other = cur === 'ollama' ? 'claude' : 'ollama';
      const target = modelList.find(m => m.id === modelDefaults[other] && m.available !== false);
      if (target) {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'cv-model-hint-btn';
        b.textContent = t('backendSwitchTo', { label: formatModelLabel(target.id) });
        b.addEventListener('click', () => { b.disabled = true; chooseModel(target.id).then(loadModels); });
        actions.appendChild(b);
      }
      if (actions.childElementCount) warnEl.appendChild(actions);
    }
    // regelmäßig prüfen (der Dienst cacht ≤ 30 s), nur bei sichtbarem Tab
    setInterval(() => { if (!document.hidden && modelList) loadModels(); }, 30000);
    let prefsRestored = false;
    loadModels();

    // Anderer Browser hat das Modell gewechselt: Label nachziehen (applyState)
    syncModelFromState = d => {
      if (d.model && d.model !== currentModel) {
        currentModel = d.model;
        refreshModelLabel();
        updateModelHints();
        updateBackendWarn();
      }
      if (d.features) {
        setAttachEnabled(!!d.features.attach);
      }
      if (!prefsRestored && d.features) { prefsRestored = true; loadModels().then(() => restorePrefs(d)); }
      if (d.features && !!d.features.ollama !== !!modelList) loadModels();
    };

    modelCtl = {
      current: () => currentModel,
      backend: () => backendOf(currentModel),
      allowed: m => (m === 'sonnet' || m === 'opus') && backendOf(currentModel) === 'claude',
      switchTo: m => setModel(m, { quiet: true }),   // Hinweisbox zeigt den Wechsel selbst (✓)
    };

    refreshModelLabel();
    modelEl.addEventListener('click', e => {
      if (!modelList) { setModel(currentModel === 'sonnet' ? 'opus' : 'sonnet'); return; }
      e.stopPropagation();
      toggleModelMenu();
    });

    function closeModelMenu() {
      const old = panel.querySelector('#cv-chat-model-menu');
      if (old) old.remove();
    }
    document.addEventListener('click', closeModelMenu);

    function toggleModelMenu() {
      if (panel.querySelector('#cv-chat-model-menu')) { closeModelMenu(); return; }
      loadModels().then(() => {   // refresh availability (service caches ≤ 30 s); redraw if the menu is still wanted
        if (panel.querySelector('#cv-chat-model-menu')) { closeModelMenu(); buildModelMenu(); }
      });
      buildModelMenu();
    }
    function buildModelMenu() {
      const menu = document.createElement('div');
      menu.id = 'cv-chat-model-menu';
      menu.setAttribute('role', 'listbox');
      const add = (backend, title) => {
        const items = modelList.filter(m => m.backend === backend);
        const err = backend === 'ollama' ? modelOllamaError : modelClaudeError;
        if (!items.length && !err) return;
        const h = document.createElement('div');
        h.className = 'cv-model-group';
        h.textContent = title;
        menu.appendChild(h);
        items.forEach(m => {
          const b = document.createElement('button');
          b.type = 'button';
          b.className = 'cv-model-item' + (m.id === currentModel ? ' active' : '') + (m.available === false ? ' unavailable' : '');
          b.disabled = m.available === false;
          b.setAttribute('role', 'option');
          const name = document.createElement('span');
          name.textContent = m.backend === 'ollama' ? shortModel(m.id) : m.label;
          b.appendChild(name);
          // Tooltips getrennt: Button = voller Modellname, Symbole = je ihre Erklärung; Symbole rechtsbündig
          b.title = m.backend === 'ollama' ? m.id.slice(7) + (m.label && m.label !== m.id.slice(7) ? ' (' + m.label + ')' : '') : m.label;
          const badges = [[m.vision, '👁', 'modelVisionTools'], [m.image, '🖼', 'modelImageTools']].filter(x => x[0]);
          if (badges.length) {
            const box = document.createElement('span');
            box.className = 'cv-model-badges';
            badges.forEach(([, icon, key]) => {
              const sp = document.createElement('span');
              sp.textContent = icon;
              sp.title = t(key);
              box.appendChild(sp);
            });
            b.appendChild(box);
          }
          b.addEventListener('click', ev => { ev.stopPropagation(); closeModelMenu(); chooseModel(m.id); });
          menu.appendChild(b);
        });
        if (err) {
          const er = document.createElement('div');
          er.className = 'cv-model-error';
          er.textContent = t(backend === 'ollama' ? 'modelOllamaError' : 'modelClaudeError', { error: err });
          if (backend === 'ollama' && modelPowerOff) {
            // Meldung links, Button „Starten“ rechts daneben in derselben Zeile
            const row = document.createElement('div');
            row.className = 'cv-model-error-row';
            const pb = powerButton();
            pb.textContent = t('powerStartShort');
            pb.addEventListener('click', ev => ev.stopPropagation());
            row.append(er, pb);
            menu.appendChild(row);
          } else menu.appendChild(er);
        }
      };
      add('claude', t('modelGroupClaude'));
      add('ollama', t('modelGroupOllama'));
      if (backendOf(currentModel) === 'ollama') {
        if (window.isSecureContext && navigator.geolocation) {   // Standort: nur im sicheren Kontext, pro Browser, Standard aus
          const lb = document.createElement('button');
          lb.type = 'button';
          lb.className = 'cv-model-item cv-model-think';
          lb.textContent = (loadUi().loc ? '☑ ' : '☐ ') + t('locToggle');
          lb.addEventListener('click', ev => { ev.stopPropagation(); closeModelMenu(); saveUi({ loc: !loadUi().loc }); });
          menu.appendChild(lb);
        }
      }
      const pr = panel.getBoundingClientRect(), mr = modelEl.getBoundingClientRect();
      menu.style.left = Math.max(4, mr.left - pr.left) + 'px';
      menu.style.top = (mr.bottom - pr.top + 4) + 'px';
      panel.appendChild(menu);
    }

    // Gemerktes Modell dieses Browsers beim Start wieder anwenden, nur wenn dafür kein Backendwechsel mitten im
    // Gespräch nötig ist. Der Denkmodus ist eine Einstellung des Dienstes (chat-settings.js › Ollama).
    async function restorePrefs(d) {
      const u = loadUi();
      const wanted = u.model;
      if (wanted && wanted !== currentModel) {
        const known = backendOf(wanted) === 'claude' ? (wanted === 'sonnet' || wanted === 'opus')
                                                     : !!modelList && modelList.some(m => m.id === wanted);
        if (known && (backendOf(wanted) === backendOf(currentModel) || !(d.history || []).length)) {
          await setModel(wanted, { quiet: true, silent: true, remember: false });
        }
      }
    }

    // Backendwechsel bei nicht leerem Verlauf: nachfragen, dann neues Gespräch (reset) und erst danach das Modell
    async function chooseModel(id) {
      if (id === currentModel) return;
      if (backendOf(id) !== backendOf(currentModel) && history.length) {
                if (!await askConfirm(t('backendSwitchConfirm'))) return;
        try {
          const res = await fetch(API + 'chat/reset', { method: 'POST' });
          if (res.ok) applyState(await res.json(), true);
        } catch (_) { return; }
      }
      setModel(id);
    }

    // quiet: keine Info-Zeile „Modell gewechselt …“ (Wechsel über die CMD_HINT_MODEL_CHANGE-Box)
    async function setModel(nextModel, { quiet = false, silent = false, remember = true } = {}) {
      try {
        const res = await fetch(API + 'chat/model', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ model: nextModel }),
        });
        if (!res.ok) {
          let msg = '';
          try { msg = (await res.json()).detail || ''; } catch (_) {}
          if (msg && !silent) appendMessage(messagesEl, 'error', msg);
          return;
        }
        const data = await res.json();
        currentModel = data.model;
        if (remember) saveUi({ model: currentModel });
        refreshModelLabel();
        if (!quiet) {
          const info = document.createElement('div');
          info.className = 'cv-msg cv-info-msg';
          info.textContent = t('modelSwitched', { label: formatModelLabel(currentModel) });
          messagesEl.appendChild(info);
          stick(messagesEl);
        }
      } catch (_) {}
      updateModelHints();
      updateBackendWarn();
    }

    attachResize(panel);

    // Tooltip-Position dynamisch: links wenn genug Platz rechts, sonst rechts
    messagesEl.addEventListener('mouseover', (e) => {
      const wrap = e.target.closest('.cv-msg-info-wrap');
      if (!wrap) return;
      const tooltip = wrap.querySelector('.cv-msg-tooltip');
      if (!tooltip) return;
      const tooltipW = tooltip.offsetWidth;
      const wrapRight = wrap.getBoundingClientRect().right;
      const panelRight = panel.getBoundingClientRect().right;
      if (panelRight - wrapRight >= tooltipW) {
        tooltip.style.left = '0';
        tooltip.style.right = 'auto';
      } else {
        tooltip.style.right = '0';
        tooltip.style.left = 'auto';
      }
    });

    // Zustand des gemeinsamen Gesprächs (Spiegel von GET /api/chat/history)
    let sessionId = null;
    let usage = null;
    let history = [];
    let rev = null;          // null = noch nie geladen
    let pending = null;      // {job_id, started (lokale ms)} — Anfrage läuft (aus irgendeinem Browser)
    let sending = false;     // eigene Nachricht unterwegs, bis der Dienst sie bestätigt
    let busy = false;        // sending || pending
    let responseReady = false;
    updateInfoTitle();

    // Session-Timeout-Counter (lastActivity = 0: noch keine Nachricht in dieser Session)
    const timeoutEl = panel.querySelector('#cv-chat-timeout');
    let lastActivity = 0;
    let powerEnd     = 0;   // Ollama: Zeitpunkt, zu dem der Schalter den Host abschaltet (0 = unbekannt)
    let warnShown    = false;
    let warnMsgEl    = null;
    let sessionDead  = false;

    function mmss(ms) {
      const m = Math.floor(ms / 60000);
      const s = Math.floor((ms % 60000) / 1000);
      return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    }

    function tickTimeout() {
      if (powerEnd && !SESSION_TIMEOUT_MS) {   // Ollama: Keepalive-Countdown des Hosts statt Session-Timer
        const left = Math.max(0, powerEnd - Date.now());
        timeoutEl.textContent = ` (${mmss(left)})`;
        timeoutEl.className = left <= WARN_BEFORE_MS ? 'expiring' : '';
        timeoutEl.title = t('powerCountdown', { t: mmss(left) });
        if (warnMsgEl) { warnMsgEl.remove(); warnMsgEl = null; }
        warnShown = false; sessionDead = false;
        return;
      }
      timeoutEl.title = '';
      if (!lastActivity || !SESSION_TIMEOUT_MS) {   // kein Ablauf (Ollama)
        timeoutEl.textContent = ''; timeoutEl.className = '';
        if (warnMsgEl) { warnMsgEl.remove(); warnMsgEl = null; }
        warnShown = false; sessionDead = false;
        return;
      }
      const remaining = SESSION_TIMEOUT_MS - (Date.now() - lastActivity);
      if (remaining <= 0) {
        timeoutEl.textContent = t('sessionEnded');
        timeoutEl.className = 'expired';
        if (!sessionDead) {
          sessionDead = true;
          if (warnMsgEl) {
            warnMsgEl.textContent = t('sessionEndedMsg');
            warnMsgEl.className = 'cv-msg cv-session-warn expired';
          } else {
            warnMsgEl = document.createElement('div');
            warnMsgEl.className = 'cv-msg cv-session-warn expired';
            warnMsgEl.textContent = t('sessionEndedMsg');
            messagesEl.appendChild(warnMsgEl);
            stick(messagesEl);
          }
        }
        return;
      }
      timeoutEl.textContent = ` (${mmss(remaining)})`;
      timeoutEl.className = remaining <= WARN_BEFORE_MS ? 'expiring' : '';
      if (remaining <= WARN_BEFORE_MS && !warnShown) {
        warnShown = true;
        warnMsgEl = document.createElement('div');
        warnMsgEl.className = 'cv-msg cv-session-warn';
        warnMsgEl.textContent = t('sessionClosing', { t: mmss(remaining) });
        messagesEl.appendChild(warnMsgEl);
        stick(messagesEl);
      } else if (warnMsgEl && !sessionDead) {
        warnMsgEl.textContent = t('sessionClosing', { t: mmss(remaining) });
      }
    }

    function resetActivity(ts) {
      lastActivity = ts;
      warnShown   = false;
      sessionDead = false;
      if (warnMsgEl && warnMsgEl.parentNode) warnMsgEl.parentNode.removeChild(warnMsgEl);
      warnMsgEl = null;
      timeoutEl.className = '';
    }

    tickTimeout();
    setInterval(() => { tickTimeout(); updateBubbleState(); }, 1000);

    // UI-Zustand wiederherstellen (Größe + open/closed)
    const ui = loadUi();
    if (ui.w) panel.style.width  = Math.max(ui.w, MIN_W) + 'px';
    if (ui.h) panel.style.height = Math.max(ui.h, MIN_H) + 'px';

    // Smartphone-Layout: Vollbild im sichtbaren Bereich (visualViewport) — bei eingeblendeter
    // Tastatur endet das Fenster über ihr. Header: alles außer der Modellauswahl im Burger-Menü.
    const compactMq = window.matchMedia('(max-width: 600px), (pointer: coarse) and (max-height: 640px)');

    // Seite (links/rechts) gilt nur auf dem Desktop; auf dem Smartphone immer rechts
    function updateSide() {
      const compact = compactMq.matches;
      const left = !compact && loadUi().side === 'left';
      document.body.classList.toggle('cv-chat-left', left);
      sideBtn.classList.toggle('show', !compact && panel.classList.contains('open'));
      sideBtn.title = left ? t('sideRight') : t('sideLeft');
      sideBtn.setAttribute('aria-label', sideBtn.title);
      hSideBtn.title = sideBtn.title;
      hSideBtn.setAttribute('aria-label', sideBtn.title);
      applyDock();
    }

    function toggleSide() {
      saveUi({ side: loadUi().side === 'left' ? 'right' : 'left' });
      updateSide();
    }
    sideBtn.addEventListener('click', toggleSide);

    // --- Einklinken als Spalte (ab 1800px Fensterbreite) ---
    // Der Inhalt behält mindestens DOCK_RESERVE px (Mindestbreite des 3-Spalten-Layouts);
    // die Spalte ist MIN_W … (Fensterbreite − Notizen-Leiste − DOCK_RESERVE) breit, ohne feste
    // Obergrenze. Ändert sich die Notizen-Leiste, meldet notes.js das per Event „notes-push“.
    // Präferenz (cv_chat_ui.dock, Default aus) bleibt beim Verkleinern erhalten: unter 1800px
    // gilt das Overlay, wird das Fenster wieder breit genug, klinkt sich der Chat wieder ein.
    const DOCK = HOST.dock || {};
    const DOCK_MIN_VW  = DOCK.minViewport || 1800;
    const DOCK_RESERVE = DOCK.reserve || 1400;
    const DOCK_DEF_W   = 480;
    const hSideBtn = panel.querySelector('#cv-chat-hside');
    const dockBtn  = panel.querySelector('#cv-chat-dock');
    let dockedNow = false;

    function dockable() {
      return window.innerWidth >= DOCK_MIN_VW && !compactMq.matches
        && !document.body.classList.contains('cv-chat-disabled');
    }
    // Platz, den die App neben dem Chat außerdem braucht (CV-App: Notizen-Leiste)
    function notesPushW() {
      try { return Number(DOCK.extraReserve ? DOCK.extraReserve() : 0) || 0; } catch (_) { return 0; }
    }
    // Höchstens so breit, dass der App DOCK_RESERVE (+ Notizen-Leiste o.ä.) bleibt, und höchstens maxFraction des Fensters
    function dockMaxW() {
      const byReserve = window.innerWidth - notesPushW() - DOCK_RESERVE;
      return DOCK.maxFraction ? Math.min(byReserve, Math.floor(window.innerWidth * DOCK.maxFraction)) : byReserve;
    }
    function dockWidth(w) { return Math.round(Math.max(MIN_W, Math.min(w || DOCK_DEF_W, dockMaxW()))); }

    function setDockPush(side, w) {
      const s = document.body.style;
      s.setProperty('--chat-dock-' + (side === 'left' ? 'l' : 'r'), w + 'px');
      s.removeProperty('--chat-dock-' + (side === 'left' ? 'r' : 'l'));
    }

    function applyDock() {
      const b = document.body;
      const ui = loadUi();
      const can = dockable();
      b.classList.toggle('cv-chat-dockable', can);
      const wantDock = can && !!ui.dock;
      dockBtn.title = wantDock ? t('undock') : t('dock');
      dockBtn.setAttribute('aria-label', dockBtn.title);
      dockBtn.querySelector('.cv-dock-fill').style.opacity = wantDock ? '.55' : '0';
      const docked = wantDock && panel.classList.contains('open');
      const side = ui.side === 'left' ? 'left' : 'right';
      const width = docked ? dockWidth(ui.dockW) : 0;
      const prev = window.cvChatDock || {};
      const changed = docked !== dockedNow || (docked && (prev.width !== width || prev.side !== side));
      b.classList.toggle('cv-chat-docked', docked);
      panel.classList.toggle('cv-docked', docked);
      if (docked) {
        panel.style.width = width + 'px';
        setDockPush(side, width);
        // Höhe des Chat-Kopfs: notes.css gleicht den Kopf der Notizen-Leiste daran an
        const headH = panel.querySelector('#cv-chat-header').offsetHeight;
        if (headH) b.style.setProperty('--chat-dock-head-h', headH + 'px');
      } else {
        b.style.removeProperty('--chat-dock-r');
        b.style.removeProperty('--chat-dock-l');
        b.style.removeProperty('--chat-dock-head-h');
        if (dockedNow && !compactMq.matches) {     // Overlay-Größe wiederherstellen
          panel.style.width  = ui.w ? Math.max(ui.w, MIN_W) + 'px' : '';
          panel.style.height = ui.h ? Math.max(ui.h, MIN_H) + 'px' : '';
        }
      }
      dockedNow = docked;
      window.cvChatDock = { side, width };
      if (changed) {
        window.dispatchEvent(new CustomEvent('cv-chat-dock', { detail: { side, width } }));
        // Spaltenbreiten/Vorschau-Skalierung der Ansichten reagieren auf resize
        requestAnimationFrame(() => window.dispatchEvent(new Event('resize')));
      }
    }

    hSideBtn.addEventListener('click', toggleSide);
    if (DOCK.changeEvent) window.addEventListener(DOCK.changeEvent, applyDock);

    // ── Schriftgröße der Nachrichten: Bedienung wie die Markdown-Felder (md-editor.js), Stufen 100/125/150 %;
    // Klick = nächste Stufe, Rechtsklick = Auswahl, Strg+Mausrad über den Nachrichten = stufenweise.
    // Eigene Einstellung (cv_chat_ui.fs), gilt in allen Tabs dieses Browsers.
    const FS_STEPS = [100, 125, 150];
    const fsBtn = panel.querySelector('#cv-chat-fs');
    let fsStep = 1, fsMenu = null;
    function parseFs(v) { const n = parseInt(v, 10); return n >= 1 ? Math.min(n, FS_STEPS.length) : 1; }
    function applyFs(step) {
      fsStep = step;
      if (step > 1) messagesEl.dataset.fs = panel.dataset.fs = String(step);
      else { delete messagesEl.dataset.fs; delete panel.dataset.fs; }
      fsBtn.classList.toggle('active', step > 1);
      fsBtn.title = t('fsTitle', { cur: FS_STEPS[step - 1], next: FS_STEPS[step % FS_STEPS.length] });
      fsBtn.setAttribute('aria-label', fsBtn.title);
    }
    function setFs(step) {
      if (step === fsStep) return;
      const atEnd = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 40;
      try { saveUi({ fs: step > 1 ? step : undefined }); } catch (_) {}
      applyFs(step);
      autoSizeInput();   // Höhe des Eingabefelds an die neue Zeilenhöhe anpassen
      if (atEnd) messagesEl.scrollTop = messagesEl.scrollHeight;
    }
    function closeFsMenu() {
      if (!fsMenu) return;
      fsMenu.el.remove();
      document.removeEventListener('pointerdown', fsMenu.onDown, true);
      document.removeEventListener('keydown', fsMenu.onKey, true);
      window.removeEventListener('resize', closeFsMenu);
      fsMenu = null;
    }
    function openFsMenu() {
      if (fsMenu) { closeFsMenu(); return; }
      const el = document.createElement('div');
      el.className = 'cv-chat-fs-menu';
      el.setAttribute('role', 'menu');
      FS_STEPS.forEach((pct, i) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = i + 1 === fsStep ? 'active' : '';
        b.setAttribute('role', 'menuitemradio');
        b.setAttribute('aria-checked', String(i + 1 === fsStep));
        b.textContent = `${pct} %`;
        b.addEventListener('click', () => { closeFsMenu(); setFs(i + 1); });
        el.appendChild(b);
      });
      el.addEventListener('contextmenu', e => e.preventDefault());
      document.body.appendChild(el);
      const r = fsBtn.getBoundingClientRect();
      const w = el.offsetWidth, h = el.offsetHeight;
      el.style.left = Math.max(4, Math.min(r.right - w, window.innerWidth - w - 4)) + 'px';
      el.style.top = (r.bottom + 4 + h > window.innerHeight ? Math.max(4, r.top - 4 - h) : r.bottom + 4) + 'px';
      const onDown = e => { if (!el.contains(e.target) && !fsBtn.contains(e.target)) closeFsMenu(); };
      const onKey = e => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeFsMenu(); } };
      fsMenu = { el, onDown, onKey };
      document.addEventListener('pointerdown', onDown, true);
      document.addEventListener('keydown', onKey, true);
      window.addEventListener('resize', closeFsMenu);
    }
    fsBtn.addEventListener('click', () => { closeFsMenu(); setFs(fsStep % FS_STEPS.length + 1); });
    fsBtn.addEventListener('contextmenu', e => { e.preventDefault(); openFsMenu(); });
    // Strg+Mausrad: Deltas summieren, damit ein Trackpad-Pinch nicht durch alle Stufen rast
    let fsWheelSum = 0, fsWheelTimer = 0;
    messagesEl.addEventListener('wheel', e => {
      if (!e.ctrlKey) return;
      e.preventDefault();
      fsWheelSum += e.deltaMode === 1 ? e.deltaY * 40 : e.deltaY;
      clearTimeout(fsWheelTimer);
      fsWheelTimer = setTimeout(() => { fsWheelSum = 0; }, 250);
      if (Math.abs(fsWheelSum) < 40) return;
      const step = Math.max(1, Math.min(FS_STEPS.length, fsStep + (fsWheelSum < 0 ? 1 : -1)));
      fsWheelSum = 0;
      closeFsMenu();
      setFs(step);
    }, { passive: false });
    window.addEventListener('storage', e => {
      if (e.key === KEY_UI || e.key === null) { applyFs(parseFs(loadUi().fs)); autoSizeInput(); }
    });
    applyFs(parseFs(loadUi().fs));
    dockBtn.addEventListener('click', () => {
      saveUi({ dock: !loadUi().dock });
      applyDock();
      stick(messagesEl);
    });

    // Breite der eingeklinkten Spalte ziehen (Innenkante)
    const dockResizer = panel.querySelector('#cv-chat-dock-resizer');
    dockResizer.addEventListener('pointerdown', e => {
      if (!dockedNow) return;
      e.preventDefault();
      dockResizer.setPointerCapture(e.pointerId);
      const left = loadUi().side === 'left';
      const startX = e.clientX, startW = panel.offsetWidth;
      let pending = startW, raf = null;
      document.body.classList.add('col-resizing');
      dockResizer.classList.add('active');
      const apply = () => {
        raf = null;
        panel.style.width = pending + 'px';
        setDockPush(left ? 'left' : 'right', pending);
      };
      const onMove = ev => {
        const dx = left ? ev.clientX - startX : startX - ev.clientX;
        pending = dockWidth(startW + dx);
        if (!raf) raf = requestAnimationFrame(apply);
      };
      const onUp = () => {
        if (raf) { cancelAnimationFrame(raf); apply(); }
        dockResizer.removeEventListener('pointermove', onMove);
        dockResizer.removeEventListener('pointerup', onUp);
        dockResizer.removeEventListener('pointercancel', onUp);
        document.body.classList.remove('col-resizing');
        dockResizer.classList.remove('active');
        saveUi({ dockW: pending });
        window.cvChatDock = { side: left ? 'left' : 'right', width: pending };
        window.dispatchEvent(new CustomEvent('cv-chat-dock', { detail: window.cvChatDock }));
        window.dispatchEvent(new Event('resize'));
      };
      dockResizer.addEventListener('pointermove', onMove);
      dockResizer.addEventListener('pointerup', onUp);
      dockResizer.addEventListener('pointercancel', onUp);
    });

    function layoutPanel() {
      const compact = compactMq.matches;
      const wasCompact = panel.classList.contains('cv-compact');
      panel.classList.toggle('cv-compact', compact);
      updateSide();
      if (!compact) {
        if (wasCompact) {
          const stored = loadUi();
          panel.style.top    = '';
          panel.style.width  = stored.w ? Math.max(stored.w, MIN_W) + 'px' : '';
          panel.style.height = stored.h ? Math.max(stored.h, MIN_H) + 'px' : '';
        }
        return;
      }
      if (!panel.classList.contains('open')) return;
      const vv = window.visualViewport;
      const visibleH = vv ? vv.height : window.innerHeight;
      const offsetTop = vv ? vv.offsetTop : 0;
            const atBottom = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 40;
      // Fullscreen: exactly the visible area (visualViewport) — with the keyboard open it ends above the keyboard.
      // viewport-fit=cover (iPhone): stay below the status bar (safe area; 0 elsewhere)
      panel.style.top    = `calc(${offsetTop}px + env(safe-area-inset-top, 0px))`;
      panel.style.height = `calc(${Math.max(160, Math.round(visibleH))}px - env(safe-area-inset-top, 0px))`;
      if (atBottom) messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    if (window.visualViewport) {
      window.visualViewport.addEventListener('resize', layoutPanel);
      window.visualViewport.addEventListener('scroll', layoutPanel);
    }
    window.addEventListener('resize', layoutPanel);
    compactMq.addEventListener('change', layoutPanel);
    inputEl.addEventListener('focus', () => setTimeout(layoutPanel, 50));
    inputEl.addEventListener('blur',  () => setTimeout(layoutPanel, 50));

    panel.querySelector('#cv-chat-close').addEventListener('click', () => {
      inputEl.blur();
      if (panel.classList.contains('open')) bubble.click();
    });
    // Floating window: New / Delete / font size / dock are icons in the header, the burger holds the rest (incl. export).
    // Docked column: New / Delete / font size / dock. Phone: font size / dock, everything else in the burger menu.
    // Narrow panel: Delete (below 500 px), then New (below 455 px) move into the burger menu too
    // (ChatbotHost.headerIconMin overrides the widths per icon id).
    const hIcons = panel.querySelector('.cv-chat-hicons'), hMenu = panel.querySelector('.cv-chat-hactions');
    const byId = id => panel.querySelector('#' + id);
    const ORDER = ['cv-chat-clear', 'cv-chat-delete', 'cv-chat-info', 'cv-chat-info-text', 'cv-chat-fs', 'cv-chat-dock', 'cv-chat-hside', 'cv-chat-export', 'cv-chat-sessions-menu', 'cv-chat-log-menu'];
    // panel width (px) from which these icons stay in the header; narrower: in the burger menu
    const ICON_MIN = { 'cv-chat-clear': 455, 'cv-chat-delete': 500, ...(HOST.headerIconMin || {}) };
    function placeActions() {
      const compact = panel.classList.contains('cv-compact');
      const icons = !panel.classList.contains('cv-docked') && !compact;
      const docked = panel.classList.contains('cv-docked') && !compact;
      // (cv-icons keeps its meaning: floating window with the full icon set)
      const base = icons ? ['cv-chat-clear', 'cv-chat-delete', 'cv-chat-fs', 'cv-chat-dock']
        : docked ? ['cv-chat-clear', 'cv-chat-delete', 'cv-chat-fs', 'cv-chat-dock'] : ['cv-chat-fs', 'cv-chat-dock'];
      const sep = panel.querySelector('.cv-mi-sep');
      // moves only what is out of place (runs on every resize: no focus loss in an open menu)
      const apply = set => [[hIcons, null, ORDER.filter(id => set.has(id))], [hMenu, sep, ORDER.filter(id => !set.has(id))]]
        .forEach(([box, end, ids]) => {
          let ref = end;
          ids.slice().reverse().forEach(id => {
            const el = byId(id);
            if (el.parentNode !== box || el.nextElementSibling !== ref) box.insertBefore(el, ref);
            ref = el;
          });
        });
      const w = panel.offsetWidth;   // 0 while closed: decided again when it opens (class change)
      apply(new Set(base.filter(id => !w || !(w < (ICON_MIN[id] || 0)))));
      panel.classList.toggle('cv-icons', icons);
    }
    let placeQueued = false;
    const queuePlace = () => {
      if (placeQueued) return;
      placeQueued = true;
      requestAnimationFrame(() => { placeQueued = false; placeActions(); });
    };
    new MutationObserver(queuePlace).observe(panel, { attributes: true, attributeFilter: ['class'] });
    // the panel width changes (resize handle, dock width, window): place again
    if (window.ResizeObserver) new ResizeObserver(queuePlace).observe(panel);
    else window.addEventListener('resize', queuePlace);
    placeActions();
    byId('cv-chat-log-menu').addEventListener('click', () => byId('cv-chat-log-btn').click());
    // Burger menu: the header actions open as a dropdown
    const burgerBtn = panel.querySelector('#cv-chat-burger');
    function setBurger(open) {
      panel.classList.toggle('cv-burger-open', open);
      if (open) updateInfoTitle();   // the context shown there follows the app's current view
      burgerBtn.setAttribute('aria-expanded', String(open));
    }
    burgerBtn.addEventListener('click', e => { e.stopPropagation(); setBurger(!panel.classList.contains('cv-burger-open')); });
    // an action closes the menu (the info entry only shows its text); a tap elsewhere as well
    panel.querySelector('.cv-chat-hactions').addEventListener('click', e => {
      if (e.target.closest('#cv-chat-info')) { updateInfoTitle(); infoText.hidden = !infoText.hidden; return; }   // only shows its text
      if (e.target.closest('button, a')) setBurger(false);
    });
    // Chatbot settings: link of the host (settingsUrl, string or function), else the app's start page
    const settingsLink = panel.querySelector('#cv-chat-settings');
    settingsLink.addEventListener('click', e => {
      e.preventDefault();
      // Host hook openSettings(): opens the settings in place (returns true when handled)
      try { if (typeof HOST.openSettings === 'function' && HOST.openSettings() !== false) return; } catch (_) { /* fall back to the link */ }
      let u = '';
      try { u = typeof HOST.settingsUrl === 'function' ? HOST.settingsUrl() : (HOST.settingsUrl || ''); } catch (_) { /* ignore */ }
      location.href = u || appUrl();
    });
    settingsLink.tabIndex = 0;
    settingsLink.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); settingsLink.click(); } });
    document.addEventListener('pointerdown', e => {
      if (panel.classList.contains('cv-burger-open') && !e.target.closest('#cv-chat-burger, .cv-chat-hactions')) setBurger(false);
    });
    panel.addEventListener('keydown', e => { if (e.key === 'Escape') setBurger(false); });
    compactMq.addEventListener('change', () => setBurger(false));
    if (ui.open) panel.classList.add('open');
    layoutPanel();

    // --- Gemeinsamer Verlauf: Synchronisation mit dem Chatbot-Dienst ---
    // Der Dienst ist die einzige Quelle (Verlauf, Session, laufende Anfrage, Tokenverbrauch); das Widget
    // fragt GET /api/chat/history?rev=N ab (alle 2 s bei laufender Anfrage, sonst alle 10 s bzw. 60 s
    // im Hintergrund-Tab) und zeichnet den Verlauf neu, sobald sich rev ändert.
    let typingEl = null;
    let slowTimer = null;

    let liveEl = null;
    let liveAnswerEl = null;   // Modus „nur Denken“: die Antwort im Aufbau als eigene Blase
    // Modus „nur Denken“: die fertige Antwort löst die wachsende Blase ab → grüner Haken unten rechts für ~3 s
    // (until = Ende, len = Verlaufslänge; übersteht das Neuzeichnen, die Animation läuft mit negativem Delay weiter)
    const DONE_CHECK_MS = 3000;
    let doneCheck = null;
    function addDoneCheck() {
      if (!doneCheck || Date.now() >= doneCheck.until || history.length !== doneCheck.len) return;
      const bubbles = messagesEl.querySelectorAll('.cv-msg.assistant:not(.cv-live-answer)');
      const last = bubbles[bubbles.length - 1];
      if (!last) return;
      const mark = document.createElement('span');
      mark.className = 'cv-done-check';
      mark.setAttribute('aria-hidden', 'true');
      mark.textContent = '✓';
      mark.style.animationDelay = (Date.now() - doneCheck.until + DONE_CHECK_MS) * -1 + 'ms';
      last.appendChild(mark);
    }
    let pendingFiles = [];   // gewählte Dateien, werden mit der nächsten Nachricht hochgeladen
    const attachList = panel.querySelector('#cv-chat-attach-list');
    const attachBtn  = panel.querySelector('#cv-chat-attach');
    const fileInput  = panel.querySelector('#cv-chat-file');

    function clearTyping() {
      if (!pending) liveOpen.clear();
      clearTimeout(slowTimer);
      if (typingEl) typingEl.remove();
      typingEl = null;
      if (liveEl) liveEl.remove();
      if (liveAnswerEl) liveAnswerEl.remove();
      liveEl = liveAnswerEl = null;
    }

    // Live-Ansicht der laufenden Ollama-Anfrage (Schritte / nur Denken / aus): Einstellung des Dienstes
    // (config.ollama.live → features.live, chat-settings.js), gilt für alle Browser
    const LIVE_MODES = ['steps', 'thinking', 'off'];
    let liveSetting = 'steps';
    const liveMode = () => LIVE_MODES.includes(liveSetting) ? liveSetting : 'steps';
    function renderLive() {
      const steps = (pending && pending.steps) || [];
      const partial = (pending && pending.partial) || '';
      if (!typingEl || (!steps.length && !partial)) return;
      const mode = liveMode();
      const box = document.createElement('div');
      box.className = 'cv-msg cv-live';
      const head = document.createElement('span');
      head.className = 'cv-live-mode';
      const modeLabel = t({ steps: 'liveSteps', thinking: 'liveThinking', off: 'liveOff' }[mode]);
      head.textContent = '⏱ ' + modeLabel;
      head.title = t('liveMode', { mode: modeLabel });
      box.appendChild(head);
      // Antwort im Aufbau: „Schritte“ → Box ✍️ WRITING, „nur Denken“ → wachsende Antwort-Blase (Markdown), „aus“ → nichts
      if (mode !== 'off') {
        const groups = renderLiveSteps(steps, mode, !!partial);
        if (partial && mode === 'steps') groups.appendChild(liveBox({ kind: 'write', text: partial }));
        box.appendChild(groups);
      }
      typingEl.after(box);
      liveEl = box;
      if (partial && mode === 'thinking') {
        const ans = document.createElement('div');
        ans.className = 'cv-msg assistant cv-live-answer';
        ans.innerHTML = renderMarkdown(partial);
        box.after(ans);
        liveAnswerEl = ans;
      }
    }

    function showTyping(startMs) {
      clearTyping();
      typingEl = appendTyping(messagesEl, startMs);
      const el = typingEl;
      slowTimer = setTimeout(() => { if (typingEl === el) el.showSlowHint(cancelRequest); },
                             Math.max(0, 120000 - (Date.now() - startMs)));
    }

    // Liste früherer Sessions (statt des Verlaufs im Chatbereich); null = normaler Chat
    let sessionList = null;
    let sessionQuery = '';
    let sessionHits = null;      // Ergebnis der Volltextsuche (Server) für sessionHitsQuery; null = noch keins
    let sessionHitsQuery = '';
    let sessionSearchTimer = null;
    let sessionSearching = '';   // Suchbegriff, dessen Serversuche läuft / ansteht
    function sessionSearchReset() { clearTimeout(sessionSearchTimer); sessionHits = null; sessionHitsQuery = ''; sessionSearching = ''; }
    // Volltextsuche im Session-Archiv (Titel + Gespräch) über den Dienst; bei Fehler bleibt der Titelfilter
    async function runSessionSearch(q) {
      sessionSearching = q;
      const refill = () => { const r = document.querySelector('#cv-chat-panel .cv-sess-rows'); if (r && r._fill) r._fill(); };
      try {
        const res = await fetch(API + 'chat/sessions?q=' + encodeURIComponent(q), { cache: 'no-store' });
        if (!res.ok || sessionQuery.trim() !== q || !sessionList) return;   // finally räumt auf
        const d = await res.json();
        const cur = new Map(sessionList.map(x => [x.id, x.current]));
        sessionHits = (Array.isArray(d.sessions) ? d.sessions : []).filter(x => x && x.id)
          .map(x => ({ ...x, current: !!cur.get(x.id) }));
        sessionHitsQuery = q;
      } catch (_) { /* Titelfilter bleibt */ }
      finally { if (sessionSearching === q) { sessionSearching = ''; refill(); } }
    }
    function markText(el, text, words) {
      const re = new RegExp('(' + words.map(w => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|') + ')', 'gi');
      text.split(re).forEach((part, i) => {
        if (!part) return;
        if (i % 2) { const m = document.createElement('mark'); m.textContent = part; el.appendChild(m); }
        else el.appendChild(document.createTextNode(part));
      });
    }
    function renderSessions() {
      const hadFocus = document.activeElement && document.activeElement.id === 'cv-sess-search';
      messagesEl.innerHTML = '';
      const back = document.createElement('button');
      back.type = 'button';
      back.className = 'cv-sess-back';
      back.textContent = t('sessionsBack');
      back.addEventListener('click', () => { sessionList = null; sessionQuery = ''; sessionSearchReset(); renderChat(); });
      // back link, title and search stay pinned at the top while the list scrolls
      const top = document.createElement('div');
      top.className = 'cv-sess-top';
      top.appendChild(back);
      const head = document.createElement('div');
      head.className = 'cv-sess-head';
      head.textContent = t('sessionsTitle');
      top.appendChild(head);
      messagesEl.appendChild(top);
      if (!sessionList.length) {
        const e = document.createElement('div');
        e.className = 'cv-sess-empty';
        e.textContent = t('sessionsEmpty');
        messagesEl.appendChild(e);
        messagesEl.scrollTop = 0;
        return;
      }
      const search = document.createElement('input');
      search.type = 'search';
      search.id = 'cv-sess-search';
      search.className = 'cv-sess-search';
      search.placeholder = t('sessionsSearch');
      search.setAttribute('aria-label', t('sessionsSearch'));
      search.autocomplete = 'off';
      search.value = sessionQuery;
      top.appendChild(search);
      const rows = document.createElement('div');
      rows.className = 'cv-sess-rows';
      messagesEl.appendChild(rows);
      rows._fill = fillRows;
      search.addEventListener('input', () => {
        sessionQuery = search.value;
        clearTimeout(sessionSearchTimer);
        const q = sessionQuery.trim();
        if (!q) sessionSearchReset();
        else { sessionSearching = q; sessionSearchTimer = setTimeout(() => runSessionSearch(q), 350); }
        fillRows();
      });
      search.addEventListener('keydown', e => {
        if (e.key === 'Enter' && sessionQuery.trim()) { clearTimeout(sessionSearchTimer); runSessionSearch(sessionQuery.trim()); }
      });
      fillRows();
      if (hadFocus) { search.focus(); search.setSelectionRange(search.value.length, search.value.length); }
      messagesEl.scrollTop = 0;

      function fillRows() {
      rows.innerHTML = '';
      const words = sessionQuery.toLowerCase().split(/\s+/).filter(Boolean);
      const serverHits = words.length && sessionHits && sessionHitsQuery === sessionQuery.trim();
      const shown = serverHits ? sessionHits : sessionList.filter(s => {
        if (!words.length) return true;
        const when = s.last_used_at || s.created_at;
        const hay = [s.title, s.id, when ? new Date(when * 1000).toLocaleString(LOCALE, { dateStyle: 'short', timeStyle: 'short' }) : ''].join(' ').toLowerCase();
        return words.every(w => hay.includes(w));
      });
      if (!shown.length) {
        const e = document.createElement('div');
        e.className = 'cv-sess-empty';
        if (words.length && sessionSearching === sessionQuery.trim()) {
          e.append(t('sessionsSearching'));
          const dots = document.createElement('span');
          dots.className = 'cv-sess-dots';
          dots.textContent = ' …';
          e.appendChild(dots);
        } else e.textContent = t('sessionsNoMatch');
        rows.appendChild(e);
      }
      shown.forEach(s => {
        // Titel „<App>: <Frage>“: der Zusatz (App) wandert in die zweite Zeile
        const full = String(s.title || '').trim();
        const m = /^([^:\n]{1,40}):\s+(\S[\s\S]*)$/.exec(full);
        const prefix = m ? m[1] : '';
        const title = (m ? m[2] : full) || t('sessionsNoTitle');
        const row = document.createElement('div');
        row.className = 'cv-sess-row' + (s.current ? ' current' : '');
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'cv-sess-item';
        b.title = full || title;
        const ti = document.createElement('span');
        ti.className = 'cv-sess-title';
        ti.textContent = title.charAt(0).toUpperCase() + title.slice(1);
        const me = document.createElement('span');
        me.className = 'cv-sess-meta';
        const when = s.last_used_at || s.created_at;
        me.textContent = [prefix, when ? new Date(when * 1000).toLocaleString(LOCALE, { dateStyle: 'short', timeStyle: 'short' }) : '',
          s.turns != null ? t('sessionsTurns', { n: s.turns }) : '',
          s.expires_at ? (days => days > 0 ? t('sessionsExpires', { n: days }) : t('sessionsExpiresToday'))(Math.ceil((s.expires_at * 1000 - Date.now()) / 86400000)) : ''].filter(Boolean).join(' · ');
        {
          // Tooltip: „<App>: TT.MM.JJ, HH:MM - 5 Nachrichten - gelöscht in x Tagen“
          const p2 = n => String(n).padStart(2, '0');
          const d = when ? new Date(when * 1000) : null;
          const ds = d ? `${p2(d.getDate())}.${p2(d.getMonth() + 1)}.${p2(d.getFullYear() % 100)}, ${p2(d.getHours())}:${p2(d.getMinutes())}` : '';
          const days = s.expires_at ? Math.ceil((s.expires_at * 1000 - Date.now()) / 86400000) : null;
          me.title = [(prefix ? prefix + ': ' : '') + ds,
            s.turns != null ? t('sessionsFull', { n: s.turns }) : '',
            days == null ? '' : days > 0 ? t('sessionsFullDel', { n: days }) : t('sessionsFullDelToday')]
            .filter(Boolean).join(' - ');
        }
        b.append(ti, me);
        // Trefferstellen im Gespräch (nur bei Titel-/ID-Treffern steht der Treffer schon in der Zeile)
        (Array.isArray(s.matches) ? s.matches : []).filter(x => x && x.where !== 'title' && x.snippet).slice(0, 2).forEach(x => {
          const sn = document.createElement('span');
          sn.className = 'cv-sess-snippet';
          const lab = (t('sessionsWhere') || {})[x.where];
          if (lab) { const l = document.createElement('b'); l.textContent = lab + ': '; sn.appendChild(l); }
          markText(sn, String(x.snippet).slice(0, 300), words);
          b.appendChild(sn);
        });
        b.addEventListener('click', () => loadSession(s.id));
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'cv-sess-del';
        del.title = t('sessionDelete');
        del.setAttribute('aria-label', t('sessionDelete'));
        del.innerHTML = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 4.5h11M6 4.5V3h4v1.5M4 4.5l.7 8.5h6.6l.7-8.5M6.5 7v4M9.5 7v4"/></svg>';
        del.addEventListener('click', () => deleteSession(s.id, title));
        row.append(b, del);
        rows.appendChild(row);
      });
      }
    }
    // Bestätigung im Panel selbst (die Dialoge der Host-App lägen im Vollbild / auf dem Smartphone hinter dem Chat)
    function panelConfirm(msg, okLabel, cancelLabel) {
      return new Promise(resolve => {
        const ov = document.createElement('div');
        ov.className = 'cv-confirm-overlay';
        ov.setAttribute('role', 'alertdialog');
        const box = document.createElement('div');
        box.className = 'cv-confirm-box';
        const p = document.createElement('p');
        p.textContent = msg;
        const btns = document.createElement('div');
        btns.className = 'cv-confirm-btns';
        const no = document.createElement('button');
        no.type = 'button'; no.textContent = cancelLabel; no.className = 'cv-confirm-no';
        const yes = document.createElement('button');
        yes.type = 'button'; yes.textContent = okLabel; yes.className = 'cv-confirm-yes';
        const done = v => { ov.remove(); resolve(v); };
        no.addEventListener('click', () => done(false));
        yes.addEventListener('click', () => done(true));
        ov.addEventListener('click', e => { if (e.target === ov) done(false); });
        ov.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); done(false); } });
        btns.append(no, yes);
        box.append(p, btns);
        ov.appendChild(box);
        panel.appendChild(ov);
        no.focus();
      });
    }
    // Every confirmation (docked, floating, compact) is a dialog inside the panel, over the chat itself —
    // the host's dialog would sit behind the floating panel too.
    function askConfirm(msg, okLabel) {
      return panelConfirm(msg, okLabel || t('ok'), t('cancel'));
    }
    async function deleteSession(id, title) {
      if (!await askConfirm(t('sessionDeleteConfirm', { title }), t('sessionDeleteOk'))) return;
      try {
        const res = await fetch(API + 'chat/sessions/' + encodeURIComponent(id), { method: 'DELETE' });
        if (!res.ok) { appendMessage(messagesEl, 'error', t('sessionDeleteFailed', { status: res.status })); return; }
        sessionList = sessionList.filter(x => x.id !== id);
        if (sessionHits) sessionHits = sessionHits.filter(x => x.id !== id);
        renderSessions();
        sync();   // war es die aktuelle Session, löst der Dienst den Ordner (Verlauf bleibt)
      } catch (_) {
        appendMessage(messagesEl, 'error', t('connError'));
      }
    }
    async function loadSession(id) {
      try {
        const res = await fetch(API + 'chat/sessions/' + encodeURIComponent(id) + '/load', { method: 'POST' });
        if (res.ok) { sessionList = null; applyState(await res.json(), true); return; }
        let msg = t('sessionsFailed', { status: res.status });
        try { const j = await res.json(); if (j && typeof j.detail === 'string') msg = j.detail; } catch (_) {}
        appendMessage(messagesEl, 'error', msg);
      } catch (_) {
        appendMessage(messagesEl, 'error', t('connError'));
      }
    }
    byId('cv-chat-sessions-menu').addEventListener('click', async () => {
      sessionQuery = '';
      sessionSearchReset();
      try {
        const res = await fetch(API + 'chat/sessions', { cache: 'no-store' });
        if (!res.ok) { sessionList = []; renderSessions(); appendMessage(messagesEl, 'error', t('sessionsFailed', { status: res.status })); return; }
        const d = await res.json();
        const list = (Array.isArray(d.sessions) ? d.sessions : []).filter(s => s && s.id);
        list.sort((a, b) => (b.last_used_at || b.created_at || 0) - (a.last_used_at || a.created_at || 0));
        sessionList = list.map(s => ({ ...s, current: s.id === d.current }));
        renderSessions();
      } catch (_) {
        appendMessage(messagesEl, 'error', t('connError'));
      }
    });

    function renderChat() {
      if (sessionList) { renderSessions(); return; }
      const keepTop = messagesEl._follow === false ? messagesEl.scrollTop : null;
      clearTyping();
      messagesEl.innerHTML = '';
      history.forEach((m, i) => (m.role === 'error' && m.meta && m.meta.power_off && ollamaReachable) ? null : appendMessage(messagesEl, m.role, m.text, m.role === 'assistant' && m.meta
        ? { sessionId: m.meta.session_id, elapsedMs: m.meta.elapsed_ms || 0, totalTokens: m.meta.total_tokens ?? null }
        : undefined,
        m.role === 'assistant' && m.meta
          ? { steps: m.meta.steps, thinking: m.meta.thinking, unfinished: !!m.meta.request_not_finished && i === history.length - 1,
              generated: ((m.meta.images && m.meta.images.generated) || [])
                .map(g => typeof g === 'string' ? g : (g && g.path) || '')
                .filter(p => p && !m.text.includes(p)) }
          : m.role === 'error' ? { actions: i === history.length - 1 && !pending, powerOff: !!(m.meta && m.meta.power_off) }
          : m.role === 'user' && m.attachments ? { attachments: m.attachments } : undefined));
      if (pending) { showTyping(pending.started); renderLive(); }
      addDoneCheck();
      if (warnMsgEl) messagesEl.appendChild(warnMsgEl);
      if (keepTop != null) messagesEl.scrollTop = keepTop; else stick(messagesEl);
    }

    function refreshBusy() {
      busy = sending || !!pending;
      sendBtn.disabled = busy;
      updateBubbleState();
    }

    // Offenes Protokoll folgt dem Verlauf (neue Einträge, geleert bei neuem Gespräch); gesetzt beim Protokoll-Button
    let refreshOpenLog = () => {};
    function applyState(d, first) {
      if (!first && d.rev !== rev) refreshOpenLog();
      if (syncModelFromState) syncModelFromState(d);
      const prevSession = sessionId;
      const prevAnswers = history.filter(m => m.role === 'assistant').length;
      rev       = d.rev;
      sessionId = d.session_id || null;
      usage     = d.usage || null;
      history   = d.history || [];
      if (d.timeout_s != null) SESSION_TIMEOUT_MS = d.timeout_s * 1000;
      powerEnd = d.power_ms != null ? Date.now() + d.power_ms : 0;
      pending = d.pending ? { job_id: d.pending.job_id, started: Date.now() - (d.pending.elapsed_ms || 0),
                              steps: d.pending.steps || [], partial: d.pending.partial || '' } : null;
      const act = d.idle_ms == null ? 0 : Date.now() - d.idle_ms;
      if (Math.abs(act - lastActivity) > 3000) resetActivity(act);   // nur bei echter Änderung (Netzlaufzeit)
      const answers = history.filter(m => m.role === 'assistant').length;
      const answered = !first && sessionId === prevSession && answers > prevAnswers;
      if (answered && !panel.classList.contains('open')) responseReady = true;
      // The AI may change data (also while it is still running): the app refreshes / polls its records
      if (!first && (pending || answers > prevAnswers) && typeof HOST.onAiActivity === 'function') {
        try { HOST.onAiActivity({ pending: !!pending, answered }); } catch (_) {}
      }
      if (d.features && d.features.live) liveSetting = d.features.live;
      if (answered && liveAnswerEl) doneCheck = { until: Date.now() + DONE_CHECK_MS, len: history.length };
      renderChat();
      exportBtn.hidden = !history.length;
      byId('cv-chat-delete').hidden = !history.length && !pending;
      byId('cv-chat-sessions-menu').hidden = !(d.features && (d.features.ollama || d.features.backend === 'ollama'));
      updateInfoTitle();
      refreshBusy();
      tickTimeout();
    }

    let syncTimer = null;
    let syncing = null;
    function scheduleSync() {
      clearTimeout(syncTimer);
      syncTimer = setTimeout(sync, (pending || sending) ? 2000 : (document.hidden ? 60000 : 10000));
    }
    function sync() {
      if (syncing) return syncing;
      syncing = (async () => {
        try {
          const res = await fetch(API + 'chat/history' + (rev == null ? '' : `?rev=${rev}`), { cache: 'no-store' });
          if (!res.ok) return;
          const d = await res.json();
          if (!d.unchanged) applyState(d, rev == null);
          else if ('power_ms' in d) powerEnd = d.power_ms != null ? Date.now() + d.power_ms : 0;   // Keepalive wurde verlängert
        } catch (_) { /* Dienst nicht erreichbar: beim nächsten Mal */ }
      })().finally(() => { syncing = null; scheduleSync(); });
      return syncing;
    }
    document.addEventListener('visibilitychange', () => { if (!document.hidden) sync(); });
    sync();

    // Laufende Anfrage abbrechen (egal aus welchem Browser gestartet); der Dienst trägt den Abbruch in den Verlauf ein
    async function cancelRequest() {
      const jobId = pending && pending.job_id;
      if (!jobId) return;
      try { await fetch(API + `chat/job/${jobId}`, { method: 'DELETE' }); } catch (_) {}
      setTimeout(sync, 300);
    }

    bubble.addEventListener('click', () => {
      const opening = !panel.classList.contains('open');
      panel.classList.toggle('open');
      saveUi({ open: opening });
      if (opening) responseReady = false;
      updateBubbleState();
      updateSide();
      if (opening) {
        sync();
        layoutPanel();
        // Auf dem Smartphone nicht automatisch fokussieren, sonst verdeckt die Tastatur sofort den Verlauf
        if (!compactMq.matches) inputEl.focus();
        stick(messagesEl);
      }
    });

    // „Neu“: Gespräch für alle Browser zurücksetzen (bricht eine laufende Anfrage ab)
    clearBtn.addEventListener('click', async () => {
      sessionList = null;
      try {
        const res = await fetch(API + 'chat/reset', { method: 'POST' });
        if (res.ok) { applyState(await res.json(), true); return; }
        appendMessage(messagesEl, 'error', t('resetFailed', { status: res.status }));
      } catch (_) {
        appendMessage(messagesEl, 'error', t('connError'));
      }
    });

    // „Session löschen“: das aktuelle Gespräch für alle Browser löschen (Ollama: auch der Ordner im Archiv)
    const deleteBtn = panel.querySelector('#cv-chat-delete');
    deleteBtn.addEventListener('click', async () => {
      if (!await askConfirm(t('deleteCurrentConfirm'), t('sessionDeleteOk'))) return;
      sessionList = null;
      try {
        const res = await fetch(API + 'chat/session', { method: 'DELETE' });
        if (res.ok) { applyState(await res.json(), true); return; }
        let msg = t('sessionDeleteFailed', { status: res.status });
        try { const j = await res.json(); if (j && typeof j.detail === 'string') msg = j.detail; } catch (_) {}
        appendMessage(messagesEl, 'error', msg);
      } catch (_) {
        appendMessage(messagesEl, 'error', t('connError'));
      }
    });

    // Protokoll-Button
    const logBtn     = panel.querySelector('#cv-chat-log-btn');
    const logOverlay = panel.querySelector('#cv-chat-log-overlay');
    const logBody    = panel.querySelector('#cv-chat-log-body');
    const logClose   = panel.querySelector('#cv-chat-log-close');

    function renderLog(entries) {
      if (!entries.length) {
        logBody.innerHTML = `<div id="cv-chat-log-empty">${escapeHtml(t('logEmpty'))}</div>`;
        return;
      }
      logBody.innerHTML = '';
      entries.forEach(e => {
        const ts     = new Date(e.ts * 1000);
        const time   = ts.toLocaleTimeString(LOCALE, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
        const date   = ts.toLocaleDateString(LOCALE);
        const isErr  = !!e.error;
        const div    = document.createElement('div');
        div.className = 'cv-log-entry' + (isErr ? ' error' : '');

        const rawJson = e.raw ? JSON.stringify(e.raw, null, 2) : t('noData');
        const toolCalls = Array.isArray(e.raw?.tool_calls) ? e.raw.tool_calls : [];
        // Leistung (Ollama): Tokens pro Sekunde der reinen Generierung, vom Proxy gemeldet; sonst aus Ausgabe-Tokens / eval_ms
        let tps = e.raw?.tokens_per_second;
        if (tps == null && e.raw?.tokens?.output && e.raw?.eval_ms) tps = e.raw.tokens.output / (e.raw.eval_ms / 1000);
        const claudeSessionOut = e.raw?.claude_session_id || e.raw?.session_id || '—';

        div.innerHTML = `
          <div class="cv-log-meta">
            <span><strong>${t('lTime')}</strong> ${date} ${time}</span>
            <span><strong>${t('lModel')}</strong> ${escapeHtml(e.model || '—')}</span>
            ${e.elapsed_ms != null ? `<span><strong>${t('lDuration')}</strong> ${(e.elapsed_ms / 1000).toFixed(1)}s</span>` : ''}
            ${e.total_tokens != null ? `<span><strong>${t('lTokens')}</strong> ${(e.total_tokens / 1000).toFixed(1)}k</span>` : ''}
            ${tps != null && isFinite(tps) ? `<span><strong>${t('lTps')}</strong> ${Number(tps).toFixed(1)} ${t('tokPerSec')}</span>` : ''}
            ${e.has_system_prompt ? `<span><strong>${t('lSysPrompt')}</strong> ${t('yes')}</span>` : ''}
            <span><strong>${t('lSessionIn')}</strong> ${escapeHtml(e.session_id || '—')}</span>
            <span><strong>${t('lSessionClaude')}</strong> ${escapeHtml(e.claude_session_id_in || t('lNew'))}</span>
            ${isErr ? `<span class="cv-log-err"><strong>${t('lError')}</strong> ${escapeHtml(e.error)}</span>` : ''}
          </div>
          ${e.cli_command ? `<div class="cv-log-section">
            <div class="cv-log-section-label">${t('lCli')}</div>
            <pre class="cli">${escapeHtml(e.cli_command)}</pre>
          </div>` : ''}
          <div class="cv-log-section">
            <div class="cv-log-section-label">${t('lRequest')}</div>
            <pre>${escapeHtml(e.request_message || '')}</pre>
          </div>
          ${e.request_context ? `<div class="cv-log-section">
            <div class="cv-log-section-label">${t('lContext')}</div>
            <pre>${escapeHtml(e.request_context)}</pre>
          </div>` : ''}
          ${e.response != null ? `<div class="cv-log-section">
            <div class="cv-log-section-label">${t('lResponse')}</div>
            <pre>${escapeHtml(e.response)}</pre>
          </div>` : ''}
          ${toolCalls.length ? `<details class="cv-log-section cv-log-raw cv-log-tools">
            <summary class="cv-log-section-label">${t('lTools', { n: toolCalls.length })}</summary>
            <pre>${escapeHtml(JSON.stringify(toolCalls, null, 2))}</pre>
          </details>` : ''}
          <details class="cv-log-section cv-log-raw">
            <summary class="cv-log-section-label">${t(e.backend === 'ollama' ? 'lRawOllama' : 'lRaw')}</summary>
            <pre>${escapeHtml(rawJson)}</pre>
          </details>
        `;
        logBody.appendChild(div);
      });
    }

    async function loadLog() {
      try {
        const res = await fetch(API + 'chat/log');
        const data = res.ok ? await res.json() : { entries: [] };
        renderLog(data.entries || []);
      } catch (_) {
        renderLog([]);
      }
    }
    refreshOpenLog = () => { if (logOverlay.classList.contains('open')) loadLog(); };

    logBtn.addEventListener('click', async () => {
      await loadLog();
      logOverlay.classList.add('open');
    });

    logClose.addEventListener('click', () => {
      logOverlay.classList.remove('open');
    });

    // ESC → laufende Anfrage abbrechen (mit Bestätigung)
    async function askCancel() {
      if (!panel.classList.contains('open') || !pending) return;
            if (!await askConfirm(t('confirmCancel'))) return;
      cancelRequest();
    }
    document.addEventListener('keydown', e => { if (e.key === 'Escape') askCancel(); });

    // Tasten im Chatfenster gehören dem Chat: die Tastenkürzel der App (Kanban: Enter = Karte speichern und
    // schließen, Esc = Dialog schließen, Strg+S …) sehen sie nicht, ein offener Dialog der App bleibt offen
    const ownKeys = e => {
      if (e.type === 'keydown' && e.key === 'Escape') askCancel();
      e.stopPropagation();
    };
    ['keydown', 'keyup', 'keypress'].forEach(type => panel.addEventListener(type, ownKeys));

    // Mouse over the chat + ↑ / ↓ (no modifier): scroll the scrollable area under the mouse (messages, session list,
    // info …) — wherever the focus is; window capture, so the app's own arrow-key shortcuts don't see the key.
    // Left alone while typing: a text field of the app, or the chat input once it has several lines (caret moves).
    const ARROW_STEP = 48;
    function scrollTargetAt(el) {
      for (; el && el !== panel; el = el.parentElement) {
        const oy = getComputedStyle(el).overflowY;
        if ((oy === 'auto' || oy === 'scroll') && el.scrollHeight > el.clientHeight + 1) return el;
      }
      return messagesEl;
    }
    window.addEventListener('keydown', e => {
      if ((e.key !== 'ArrowUp' && e.key !== 'ArrowDown') || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
      if (!panel.classList.contains('open') || !panel.matches(':hover')) return;
      const a = document.activeElement;
      const typing = a && (a.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName));
      if (typing && (a === inputEl ? inputEl.value.includes('\n') : true)) return;
      const hovered = Array.from(panel.querySelectorAll(':hover')).pop();
      e.preventDefault();
      e.stopPropagation();
      scrollTargetAt(hovered).scrollBy({ top: e.key === 'ArrowUp' ? -ARROW_STEP : ARROW_STEP });
    }, true);

    // Draft-Text aus localStorage wiederherstellen
    const savedDraft = loadDraft();
    if (savedDraft) {
      inputEl.value = savedDraft;
    }

    // Höhe des Eingabefelds: wächst mit dem Text (autoSizeInput), von Hand per Griff an der Oberkante
    // der Eingabezeile einstellbar (cv_chat_ui.inputH = Mindesthöhe). Beides höchstens die halbe
    // Höhe des Chat-Panels.
    const inputGrip = panel.querySelector('#cv-chat-input-grip');
    const inputRow  = panel.querySelector('#cv-chat-input-row');
    let manualInputH = Number(loadUi().inputH) || 0;
    const minInputH = () => {
      inputEl.style.height = 'auto';
      return inputEl.offsetHeight;   // Mindesthöhe: zwei Zeilen (rows="2"; oneLine unten = diese Höhe)
    };
    const maxInputH = () => {
      const rowPad = inputRow.offsetHeight - inputEl.offsetHeight;   // Innenabstand der Eingabezeile
      return Math.max(0, Math.floor(panel.clientHeight / 2) - rowPad);
    };
    function autoSizeInput() {
      if (!panel.classList.contains('open')) return;   // geschlossen: keine Maße
      const oneLine = minInputH();
      const max = maxInputH();
      const need = inputEl.scrollHeight + (inputEl.offsetHeight - inputEl.clientHeight);   // + Rahmen
      const h = Math.max(oneLine, Math.min(Math.max(need, manualInputH), max));
      inputEl.style.height = h + 'px';
      inputEl.style.overflowY = need > h ? 'auto' : 'hidden';
    }
    window.addEventListener('resize', autoSizeInput);
    if (window.ResizeObserver) {
      let lastPanelH = 0;
      new ResizeObserver(() => {
        if (panel.clientHeight !== lastPanelH) { lastPanelH = panel.clientHeight; autoSizeInput(); }
      }).observe(panel);
    }

    inputGrip.addEventListener('pointerdown', (e) => {
      e.preventDefault();
      inputGrip.setPointerCapture(e.pointerId);
      inputGrip.classList.add('dragging');
      panel.classList.add('cv-input-resizing');
      const startY = e.clientY, startH = inputEl.offsetHeight;
      const oneLine = minInputH(); inputEl.style.height = startH + 'px';
      const max = maxInputH();
      const move = (ev) => {
        manualInputH = Math.max(oneLine, Math.min(startH + (startY - ev.clientY), max));
        autoSizeInput();
      };
      const up = () => {
        inputGrip.removeEventListener('pointermove', move);
        inputGrip.removeEventListener('pointerup', up);
        inputGrip.removeEventListener('pointercancel', up);
        inputGrip.classList.remove('dragging');
        panel.classList.remove('cv-input-resizing');
        if (manualInputH <= oneLine) manualInputH = 0;
        saveUi({ inputH: manualInputH });
      };
      inputGrip.addEventListener('pointermove', move);
      inputGrip.addEventListener('pointerup', up);
      inputGrip.addEventListener('pointercancel', up);
    });
    inputGrip.addEventListener('dblclick', () => {
      manualInputH = 0;
      saveUi({ inputH: 0 });
      autoSizeInput();
    });

    autoSizeInput();

    inputEl.addEventListener('input', () => {
      autoSizeInput();
      saveDraft(inputEl.value);
    });

    inputEl.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        if (!busy) sendBtn.click();
      }
    });

    // Was der Nutzer gerade in der App geöffnet hat (Bereich, Datensatz, Reiter, Notiz) — liefert die App
    // (HOST.viewContext); geht mit jeder Nachricht an den Chatbot, der es als Kopfzeile vor die Nachricht setzt.
    function currentViewContext() {
      const ctx = typeof HOST.viewContext === 'function' ? HOST.viewContext() : null;
      if (!ctx || typeof ctx !== 'object' || ctx.url) return ctx;
      // Page URL unless the app gives a better one — hash routes carry the open record's id; without the query
      // string (it may hold tokens). A copy: the host's object stays untouched.
      return { ...ctx, url: location.origin + location.pathname + location.hash };
    }

    sendBtn.addEventListener('click', async () => {
      const text = inputEl.value.trim();
      if (!text || busy) return;
      if (sessionList) { sessionList = null; renderChat(); }

      sending = true;
      messagesEl._follow = true;
      refreshBusy();
      inputEl.value = '';
      autoSizeInput();
      saveDraft('');

      // Sofort anzeigen; den gültigen Stand (inkl. Antwort) liefert danach der Dienst. Nach Ablauf
      // beginnt diese Nachricht ein neues Gespräch (der Dienst leert den Verlauf). Der Timer läuft
      // erst ab der ersten Nachricht einer Session.
      if (sessionDead) { clearTyping(); messagesEl.innerHTML = ''; }
      resetActivity(Date.now());
      appendMessage(messagesEl, 'user', text);
      showTyping(Date.now());

      let errText = null;
      const attachments = [];
      try {
        // Angehängte Dateien zuerst in den Workspace des Gesprächs laden (Dienst → Ollama-Proxy /upload)
        for (const f of pendingFiles.slice()) {
          const up = await fetch(API + 'chat/upload?name=' + encodeURIComponent(f.name), { method: 'POST', body: f });
          const d = await up.json().catch(() => ({}));
          if (!up.ok) { errText = t('uploadFailed', { error: d.detail || ('HTTP ' + up.status) }); break; }
          attachments.push({ path: d.path, name: d.name, size: d.size });
          pendingFiles.splice(pendingFiles.indexOf(f), 1);
        }
        renderAttach();
        const geo = await currentLocation();
        // Job starten — kehrt sofort zurück; Nachricht und laufende Anfrage stehen dann im gemeinsamen Verlauf
        const res = errText ? null : await fetch(API + 'chat/message', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ message: text, app_url: appUrl(), ...(attachments.length ? { attachments } : {}),
                                 ...(geo ? { location: geo } : {}),
                                 context: (() => { try { return currentViewContext(); } catch (_) { return null; } })() }),
        });
        if (res && !res.ok) {
          errText = t('errStatus', { status: res.status });
          try { const b = await res.json(); errText = b.detail || b.error || errText; } catch (_) {}
        }
      } catch (_) {
        errText = t('connError');
      }
      sending = false;
      await sync();
      if (errText) {
        // nicht angenommen: Verlauf wie auf dem Server, Fehler nur hier, Text zurück ins Eingabefeld
        renderChat();
        appendMessage(messagesEl, 'error', errText);
        if (!inputEl.value) { inputEl.value = text; saveDraft(text); autoSizeInput(); }
      }
      refreshBusy();
      inputEl.focus();
    });

    // Standort des Browsers (nur Ollama, nur mit eingeschaltetem Schalter und Zustimmung des Browsers)
    function currentLocation() {
      if (!loadUi().loc || backendOf(currentModel) !== 'ollama' || !window.isSecureContext || !navigator.geolocation) {
        return Promise.resolve(null);
      }
      return new Promise(resolve => {
        navigator.geolocation.getCurrentPosition(
          p => resolve({ latitude: p.coords.latitude, longitude: p.coords.longitude,
                         accuracy: p.coords.accuracy, timestamp: p.timestamp }),
          () => resolve(null), { timeout: 5000, maximumAge: 300000 });
      });
    }

    // Export: Gespräch als Markdown-Datei
    const exportBtn = panel.querySelector('#cv-chat-export');
    exportBtn.addEventListener('click', async () => {
      try {
        const res = await fetch(API + 'chat/export', { cache: 'no-store' });
        if (!res.ok) return;
        const a = document.createElement('a');
        a.href = URL.createObjectURL(await res.blob());
        a.download = (/filename="([^"]+)"/.exec(res.headers.get('content-disposition') || '') || [])[1] || 'chat.md';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(a.href), 5000);
      } catch (_) {}
    });

    // Anhänge: 📎 (nur wenn der Dienst features.attach meldet), Drag & Drop auf das Eingabefeld
    function renderAttach() {
      attachList.hidden = !pendingFiles.length;
      attachList.innerHTML = '';
      pendingFiles.forEach((f, i) => {
        const chip = document.createElement('span');
        chip.className = 'cv-attach-chip';
        chip.textContent = f.name + ' ';
        const x = document.createElement('button');
        x.type = 'button';
        x.textContent = '×';
        x.addEventListener('click', () => { pendingFiles.splice(i, 1); renderAttach(); });
        chip.appendChild(x);
        attachList.appendChild(chip);
      });
    }
    function setAttachEnabled(on) {
      attachBtn.hidden = !on;
      if (!on && pendingFiles.length) { pendingFiles = []; renderAttach(); }
    }
    const addFiles = files => { if (attachBtn.hidden) return; files.forEach(f => pendingFiles.push(f)); renderAttach(); };
    attachBtn.addEventListener('click', () => fileInput.click());
    fileInput.addEventListener('change', () => { addFiles([...fileInput.files]); fileInput.value = ''; });
    // Drag & drop of files onto the whole input row (field, 📎, Send, the gaps); text dragged into the field stays text
    const dropRow = panel.querySelector('#cv-chat-input-row');
    const hasFiles = e => !attachBtn.hidden && !!e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files');
    const dropMark = on => dropRow.classList.toggle('cv-drop', on);
    dropRow.addEventListener('dragenter', e => { if (hasFiles(e)) { e.preventDefault(); dropMark(true); } });
    dropRow.addEventListener('dragover', e => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
      dropMark(true);
    });
    dropRow.addEventListener('dragleave', e => { if (!dropRow.contains(e.relatedTarget)) dropMark(false); });
    dropRow.addEventListener('drop', e => {
      dropMark(false);
      if (!hasFiles(e) || !e.dataTransfer.files.length) return;
      e.preventDefault();
      addFiles([...e.dataTransfer.files]);
    });

    // Text wie eine eigene Eingabe senden (Fertigstellen, Erneut, Fortsetzen); ein Entwurf im Feld bleibt erhalten
    chatHooks.send = text => {
      if (busy || !text) return;
      const draft = inputEl.value;
      inputEl.value = text;
      sendBtn.click();
      inputEl.value = draft;
      autoSizeInput();
    };
    chatHooks.lastUser = () => {
      const u = [...history].reverse().find(m => m.role === 'user');
      return u ? u.text : '';
    };
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
