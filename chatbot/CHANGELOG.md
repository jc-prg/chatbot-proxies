# Changelog

Versions follow [SemVer](https://semver.org/) (`chatbot/VERSION`, tags `chatbot-vX.Y.Z`, up to v0.2.7 `vX.Y.Z`). Release process: root `CLAUDE.md` › Release.

## v0.4.3 — 2026-12-25

- Uploads with Claude: the system prompts name the MCP server `chat_workspace` (needs proxy-claude v0.1.3), so Claude
  finds the tools for uploaded files.

## v0.4.2 — 2026-12-25

- File uploads (📎 / drag & drop) now also work with Claude: the files go into a workspace of the conversation on
  the Claude proxy, Claude reads them (text, images; PDFs via Read in the CV-App) and can write result files that
  open from the chat. The workspace is deleted on every reset („Neu“, expiry, „Session löschen“).
  Needs proxy-claude v0.1.2; with an older proxy the 📎 stays hidden for Claude.

## v0.4.1 — 2026-12-23

- Live view „thinking only“: all thinking of a request now runs in one box instead of a new box after every tool call.

## v0.4.0 — 2026-12-23

- Ollama backend: links to workspace files that do not exist (e.g. a download the model only claimed to have
  written) are now shown red and struck through right away, like missing images (tooltip „Datei nicht vorhanden“).
  New route `GET /api/chat/file/info` (uses `/file?info=1` of proxy-ollama v0.4.0; an older proxy reads the whole file for the check).

## v0.3.9 — 2026-12-23

- Live view (Ollama) reworked: while the model thinks, a "💭 THINKING …" box shows the last lines of its thoughts
  running by; while it uses tools, a "🔧 WORKING …" box lists the latest tool calls. Finished boxes shrink to one line
  ("💭 THOUGHTS – …", "🔧 3 TOOLS – …") that can be expanded
- The answer being written: live view "steps" shows it in a "✍️ WRITING …" box, "thinking only" as a growing answer
  (formatted like the final one, with a green check mark for a few seconds when it is complete), "off" hides it
- Below the answer: a plain "Thoughts" line; expanded it shows the thoughts and, inside, the tools used

## v0.3.8 — 2026-12-23

- "Start Ollama": the banner now says the start was requested and asks to wait a moment, instead of repeating
  "Ollama proxy not reachable" twice
- Once Ollama is reachable again, the "Ollama server is switched off" message disappears from the chat
- Mouse over the chat: the arrow keys ↑ / ↓ scroll the chat (not while typing in a text field)
- Docked chat: the width grip has its own strip between header and input row, no longer over the scrollbar

## v0.3.7 — 2026-12-23

- View context: the app can add free `details` (up to 6 short texts) to the `[View: …]` line; Kanban uses them for the
  mail view (account, folder, marked mails) and for opened events / mails (`Record mail …`, `Record event …`)
- Chat notices look alike: hints in amber ("taking longer than usual" with Cancel, session closing, answer
  incomplete), errors in red, successes in green — tinted box with a coloured bar on the left

## v0.3.6 — 2026-12-23

- Ollama backend: only a 401 from the Ollama proxy counts as a rejected key. A 403 (the MCP key lacks a right,
  e.g. its file mode) now shows the proxy's own message instead of "rejects the key"

## v0.3.5 — 2026-12-23

- Settings › MCP check: when Kanban rejects the key (401/429 with a plain error text), the check now shows
  `HTTP <status>: <message>` instead of failing; JSON-RPC errors also carry the HTTP status

## v0.3.4 — 2026-12-23

- Confirmations (delete session, cancel request, backend switch) now always appear inside the chat panel, over the
  chat — also when it floats instead of being docked (the app's own dialog could be hidden behind it)

## v0.3.3 — 2026-12-23

- Settings › Claude proxy / Ollama proxy: an „(i)“ behind „MCP-Server“ explains where the MCP server and key are set up
  (the app's `.env` names from the profile's new `mcp.env`, sent as `mcp_env` / `mcp_key_env` in `GET /api/chat/config` —
  names only, never values); missing Ollama keys show below the key name
- The help box is easier to read: more padding, sans-serif, bullets at the paragraph edge with indented text

## v0.3.2 — 2026-12-22

- Settings › Claude proxy and › Ollama proxy: each group shows the MCP servers its model gets (with tool count) and the
  name of the connected access key — never the key itself (new `GET /api/chat/mcp-info`). Claude: the app's server,
  key name from Kanban's `GET /api/auth/key-info` (profile `mcp.key_info`); Ollama: the proxy's MCP server plus the
  other MCP servers the key may use (key name needs proxy-ollama v0.1.4)

## v0.3.1 — 2026-12-22

- „Gespräch als Markdown speichern“ is now always in the burger menu (no longer a header icon of the floating window); still only shown with a conversation
- Settings form: the export link is gone (option `exportHref` removed — hosts may drop it); the CV-App now uses the shared form too

## v0.3.0 — 2026-12-22

- Settings › Ollama proxy: **Thinking mode** and **Live view** (steps / thinking only / off) are saved settings of the service and apply to all browsers; the thinking entry is gone from the model menu, the live-view chip in the chat only shows the mode (`PUT /api/chat/think` removed, config `ollama.think` / `ollama.live`)
- **Delete current session** (trash icon, only with a conversation): clears the chat for everyone; with Ollama it also deletes the session's folder in the archive (`DELETE /api/chat/session`)
- Header: New (+) and Delete stay in the header from a panel width of 455 / 500 px, narrower they move into the burger menu (host option `headerIconMin`)
- File upload by drag & drop onto the whole input row (highlighted while a file is over it), not only the text field
- Input field at least two rows high; input row with less padding at the bottom (6 px, phones 25 px); field, 📎 and Send end flush at the bottom
- Long links wrap between words; bare URLs after `/ ? # = &` instead of in the middle of a word
- Page-state detection also sees dialogs added later; settings-form hint names the compose folder
- Skills description: "Offer skills available on the Ollama proxy host"
- Font-size icon (two A) spans the full icon height like the dock icon

## v0.2.9 — 2026-12-22

- Settings form of the service config in the chatbot: `widget/chat-settings.js` (`/api/chat/settings.js`, `window.cvChatSettings.mount`) with the Claude and Ollama groups, test per group, system prompt; the host app only passes its classes and texts (Kanban uses it)
- Widget: page state of the host as options `hideWhenVisible`, `modalSelector` / `modalExclude`, `overlapWhenVisible`, `onLinkHash` (body classes `cv-chat-host-*`); the hide rules (login, phones with an open modal, print) are in the widget CSS

## v0.2.8 — 2026-12-22

- The chatbot is now the part `chatbot/` of a combined repo with its backends (`proxy-claude/`, `proxy-ollama/`): the apps build it with `CHATBOT_SRC=<repo>/chatbot` (dockerfile `service/Dockerfile` as before)
- Diagnosis hints name the new setup: `proxy-claude/install.sh`, settings `CLAUDE_SOCKET_PATH` / `CLAUDE_SOCKET_WORKDIR` / `CLAUDE_BIN` in the repo's `.env` instead of `~/.config/claude-proxy/env`

## v0.2.7 — 2026-12-22

- “Proxy not reachable” banner redesigned: big ⚠ on the left, cause on its own line, text and buttons centered, framed with some margin
- Model menu: when Ollama is off, a short “Start” button sits next to the error message
- The keepalive countdown appears again after a reload or service restart, without sending a new message
- Kanban Ollama prompt: mail and calendar count as content; a greeting names every area the offered tools cover
- Burger menu version smaller and aligned with the settings label

## v0.2.6 — 2026-12-21

- Ollama power switch (webhooks): when Ollama is off, the chat error offers a “Switch on” button and the model menu “Start Ollama”; the switch is never turned on automatically
- Heartbeats keep the host on while an Ollama model is in use (also sent immediately with each message); with an Ollama model the header shows the keepalive countdown next to the model name
- The “New” icon is also in the header when the chat is docked
- After starting Ollama, the open model menu replaces the “unavailable” message with the models
- Kanban prompt: `{{available_tools}}` lists only the tools the access key really allows (mail, calendar included)
- Burger menu shows the chat bot version in gray after the settings entry; session list shows a loading animation

## v0.2.5 — 2026-12-21

- “Load earlier session”: the search field now also searches the conversations (questions, answers, errors) via the MCP server; hits show highlighted snippets
- Session list: sans-serif title with a capital first letter; the second row is smaller, single-line (`del: 14d` = days until deletion) with the full text (app, date, messages, deletion) as tooltip

## v0.2.4 — 2026-12-21

- The chat checks every 30 s whether the Claude and Ollama proxies are reachable; models of an unreachable backend are greyed out in the model menu
- If the active model's backend is down, a bar above the chat names the problem and offers a button to switch to the other backend's default model
- Model menu: 👁 (can view images) and 🖼 (can generate images, when the image generation of the Ollama proxy runs) right-aligned with their own tooltips; the model name's tooltip shows the full name; divider before the Ollama group; sans-serif font; “Thinking mode” and “Share location” tinted
- “Load earlier session”: search field above the list; loaded sessions keep their view context and the chat log

## v0.2.3 — 2026-12-21

- Confirmation dialogs (switch Claude/Ollama, cancel request, delete session) appear over the chat itself with a dark blur when the chat is docked or full screen; in the floating window the host app's dialog stays in the middle of the window
- “Load earlier session” is shown whenever Ollama is enabled, not only while an Ollama model is active
- Font size and dock / detach icons stay in the header in the docked column and on phones too
- If only one backend (Claude or Ollama) is reachable, the chat still opens: the model menu offers only the available models and shows a hint for the unavailable one
- Session infos show the view context that is sent with the next message

## v0.2.2 — 2026-12-20

- Burger menu “Load earlier session” (Ollama): list of earlier sessions in the chat area (one-line title, app prefix in the second line, full title on hover); a click continues that session
- Trash icon per session with a confirmation inside the chat panel (also above the chat in full screen / on phones)
- Ollama conversations no longer expire after 30 minutes (no countdown, no reset)
- (v0.2.1, not released separately) Header: burger menu on the left (New session, Session infos, Font size, Detach / dock, Move chat to the other side, Chat log, Chatbot settings), each entry with an icon; the close button stays on the right
- Floating window: New session, Font size and Dock stay as icons in the header; docked column and phone: everything in the burger menu
- New optional host setting `settingsUrl` for the “Chatbot settings” entry (default: the app's start page)
- Font size entry shortened to “Font size: 100 % → 125 %”

## v0.2.0 — 2026-12-20

Ollama as a second backend next to Claude.

- Ollama proxy as a backend: model menu (Claude / Ollama) in the widget, conversation switch with confirmation on a backend change, models without tool support hidden, short model names with the full name as tooltip
- Settings: `ollama` config block (URL, model filter, timeout, tool budget, tools / skills, file mode); keys, `OLLAMA_TIMEOUT` and `OLLAMA_MAX_TOOL_ROUNDS` from the `.env`; diagnosis stages Ollama proxy / Ollama + model / Ollama MCP server
- Live view of a running request (current step open, finished steps collapsed), thinking mode (default on), complete thinking process and steps under the answer, “unfinished” notice with a finish button, Retry / Continue after an error
- Files: SVG and workspace links with preview and download, one session folder per conversation, uploads (📎 / drag & drop) with links in the question, generated images
- Optional location sharing, session archive API, Markdown export of the conversation
- Protocol: tool calls, tokens/s; “Ollama is thinking…”
- Browser remembers model and thinking mode; mobile: full-screen chat with burger menu for the header actions
- System prompts for Ollama (`system_prompt.ollama.md`) per app; setup guide `docs/ollama-setup.md`

## v0.1.0 — 2026-12-18

First versioned state of the shared chat bot (moved out of the CV-App).

- FastAPI service with profiles (CV-App, Kanban), one container per app; shared conversation across browsers
- Chat widget for both apps (dock mode, font size, model switch, markdown, view context incl. page URL)
- Claude proxy on the host (Unix socket, `mcp_config` / `tools` / `isolated`)
- Kanban MCP for the Kanban app and — optional, static key `KANBAN_MCP_KEY` — for the CV-App
- System prompts: content-only answers, no information about the system or tool connections
- Version shown in `/health`, `/api/chat/config`, the diagnosis and as tooltip of the widget title
