# Proxy (n8n → Ollama with MCP tools)

Re-implementation of the n8n Claude proxy (`proxy-claude/http_proxy.py`) (same API, so an n8n workflow can switch by changing URL and key) that can let
the model use the MCP tools. Without `tools` it behaves like the original: one `/api/chat` call, no `tools`.

## API

`POST /run`, header `X-API-Key: <OLLAMA_PROXY_API_KEY>` (or `Authorization: Bearer`).

| Field | Required | Meaning |
|---|---|---|
| `prompt` | yes | User prompt |
| `systemprompt` | no | Workflow system prompt (subordinate to the guard prompt) |
| `model` | no | Ollama model, else `OLLAMA_MODEL`; restricted by `OLLAMA_ALLOWED_MODELS` and the MCP key's `models` right (see "Model rights" below) |
| `think` | no | Thinking mode; text in `information.thinking` (of all model calls, separated by `---`) |
| `json` | no | Force JSON output |
| `temperature` | no | 0–2 |
| `timeout` | no | Seconds, clamped 30–900; covers the **whole** request incl. all tool rounds |
| `tools` | no | `true` = all tools the MCP key allows, a list of tool names, or `false` (default `OLLAMA_TOOLS_DEFAULT`) |
| `mcp_key` | no | MCP access key for this request (else `MCP_ACCESS_KEY`) – lets workflows use keys with different rights |
| `max_tool_rounds` | no | Lower the round limit (`OLLAMA_MAX_TOOL_ROUNDS` is the maximum) |
| `mark_unfinished` | no | Ask the model to report an unfinished request (default `OLLAMA_MARK_UNFINISHED`, `true`) |
| `stream` | no | `true` = report the steps while running (NDJSON, see below); default `false` |
| `skills` | no | Only with tools: `true` (default) = all skills the MCP key permits, `false` = no skills, or a list of skill names (see "Skills" below) |
| `rich_output` | no | `true` = the client can show SVG images and download workspace files: the system prompt gets `rich_output_prompt.md` (SVGs in ```` ```svg ```` blocks, files and images as `[name](workspace:path)` links; the user sees only the answer, so lists, trees and images belong in it) – the model is asked to link relevant images and files actively. Default `false` (n8n output unchanged) |
| `attachments` | no | Only with tools: files uploaded before with `POST /upload`, `[{"path": "uploads/…", "name", "size"}]` (max 10, paths must be in `uploads/`). The proxy appends a line per file to the prompt so the model reads them with the file tools; `information.attachments` lists the paths. Images (`.png`, `.jpg`/`.jpeg`, `.webp`) are also sent to the model itself, see "Images" below |
| `location` | no | Only used with tools: the user's position, e.g. from the browser's geolocation: `{"latitude", "longitude", "accuracy"?, "timestamp"?}` (degrees; accuracy in metres; timestamp in ms since the epoch). Not put into the prompt: the model gets it only by calling the proxy tool `get_location` (see "Location" below). Invalid values: 400 `invalid_location` |
| `file_mode` | no | Where the file tools work: `"directory"` (alias `"workspace"`: the MCP key's workspace) or `"session"` (an own folder per session on the MCP server, see "Sessions" below). An MCP key works in exactly one of them; the default is the key's mode (asked from the MCP server with tools, a `file_mode` or a `session_id`; otherwise nothing is asked), the other one is refused (403 `file_mode_not_allowed`) |
| `context` | no | `false` = leave out the MCP key's context files (default `true`, see "Context" below) |
| `session_id` | no | Continue a session (in either file mode: in workspace mode the session only keeps the conversation). Without it a request with tools (or a `file_mode`) creates a new session |
| `session_ttl_days` | no | Lifetime of a new session, 1–30 days (default: the MCP key's `session_ttl_days`, else `MCP_SESSION_TTL_DAYS` of the MCP server, 7) |
| `session_title` | no | Title of a new session in the archive (default: the first 80 characters of the prompt) |
| `history` | no | Earlier turns of a conversation: `[{"role": "user"\|"assistant", "content": "..."}]`, oldest first (max 100 messages, 200 000 characters) |

Context: on every request with an MCP key (with or without tools) the proxy asks the MCP server for the key's context
files (`GET /context`: `.shared/CLAUDE.md`, then `CLAUDE.md` and `WORKSPACE.md` of the key folder, see
[dir-structure.md](dir-structure.md)) and puts them into the system prompt after the guard prompt and the date, each
as `<context_file name="…">` block (closing tags inside are defused); `information.context` lists the file names and
whether they were cut (`MCP_CONTEXT_MAX_BYTES`). Best effort: an older MCP server without `/context` or an error
leaves the context out without failing the run. With tools, the key's temporary tools (`list_temp_tools`, if the key
has them) are listed by name and description after the skill index.

Response (always JSON), as in the n8n Claude proxy: a JSON object from the model (repaired if needed), `{"data": [...]}` for
arrays, otherwise `{"answer": "..."}`; errors `{"error", "code"}`. `information` (or `_information`) contains
timings and tokens **summed over all Ollama calls**, plus `ollama_calls` and, with tools,
`tool_rounds` and `tool_calls: [{name, args, ok, duration_ms, error?}]`.

Sessions: every request with tools (or a `file_mode` or `session_id`) belongs to a session, in both file modes. The
proxy creates the session through the MCP server's session API (`POST /sessions` on the MCP port, `MCP_URL` without
`/mcp`, same MCP key) or checks the given `session_id`, and opens the MCP connection with the header
`X-MCP-Session`. In session mode every file tool then works in the session's folder, and a line in the tool rules
tells the model so; in workspace mode the file tools stay in the key's workspace and the session only keeps the
conversation (no `files/` folder). An n8n workflow that sends no `session_id` gets a new session per request. After the run – also after a failed or cancelled one – it appends the
turn to the session's transcript (prompt as typed, answer without `information`, model, duration, attachments,
names and `path` arguments of the tool calls, unfinished-request note, or the error). `information.session` is
`{id, created, expires_at, file_mode}` (plus `transcript_error` if the turn could not be stored, e.g. over
`MCP_SESSION_TRANSCRIPT_MAX_BYTES`); the stream's `start` event carries `session` as well. The proxy stays stateless:
`history` is still sent by the client. In session mode the model only sees the session folder; earlier sessions are not visible.

Unfinished requests: with `mark_unfinished` (default on) the system prompt contains `unfinished_prompt.md`: if the
model could not complete everything, it ends its answer with a line `REQUEST_NOT_FINISHED: <what is still open>`.
The proxy removes that line (also with JSON output) and reports `information.request_not_finished` (`true`/`false`)
and `information.unfinished_reason`. When the tool budget is used up, the final nudge reminds the model of it.

Sessions: the proxy is stateless. To continue a conversation, the client sends the previous questions and answers
in `history`; they are placed between the system prompt and `prompt`. Only `user`/`assistant` roles are accepted
(no `system` or `tool` messages), and tool results of earlier turns are not part of it – the model calls the tools
again if it needs the data. With history, `information.history_messages` is the number of messages sent. The test
client appends a line `[Tools used in this turn: generate_image (images/a.png); …]` to each assistant answer in
`history` (tool names, `path` arguments, failures): without it the model only sees earlier answers with file links
and tends to imitate them without calling the tools. The tool rules tell the model that the system adds these
lines, and that every new or changed file needs a tool call in the current turn; such a line written by the model
itself is removed from the answer.

Link check (with tools, if the MCP key may use `file_info`): before an answer is returned, the proxy checks every
`[name](workspace:path)` link in it (up to 10) with `file_info`; files generated in this request count as existing (paths compared without leading `/` or `./`). Only a "not found" answer counts as missing; other `file_info` failures (timeout, MCP error) leave the link unchecked.
If a linked file does not exist and tool rounds are left, the model is asked once to create it (e.g. with
`generate_image`) or to answer again without the link and say why (`note` event; `information.link_check.retried_for`).
Files still missing afterwards are listed in `information.link_check.missing` (and in a `note`). The `file_info`
calls are logged by the MCP server but not listed in `tool_calls`.

Streaming (`"stream": true`): the response is `application/x-ndjson`, one JSON event per line, so a client can show
what the model does while it runs. Validation errors (400/401/413) still come back as a normal JSON error before the
stream starts. Events:

| `type` | Fields | Meaning |
|---|---|---|
| `start` | `model`, `timeout`, `tools`, `history_messages`, with active skills also `skills` (names) and `skill_warnings`, in session mode `session` (`{id, created, expires_at}`) | Request accepted (with tools: after the MCP session is open) |
| `call` | `call`, `tools_offered`, `json` | An Ollama call starts (one per tool round, plus nudges) |
| `thinking` / `content` | `call`, `text` | Next piece of thinking / answer text of that call |
| `tool_call` | `call`, `name`, `args` | The model calls a tool (long arguments shortened) |
| `tool_result` | `call`, `name`, `ok`, `duration_ms`, `chars`, `excerpt` | Result; `excerpt` = first 600 characters (only sent to the client, never logged) |
| `note` | `text` | Tool budget used up / JSON retry |
| `ping` | – | Keep-alive after 15 s without other events (e.g. while the model writes a long tool call) |
| `final` | `data` | Last line on success: exactly the normal `/run` answer |
| `error` | `status`, `error`, `code` | Last line on failure (HTTP status is already 200) |

If the client disconnects, the run is cancelled and its Ollama slot freed. Ollama is called with streaming in this
mode only; without `stream` nothing changes.

New error codes: `invalid_file_mode`, `invalid_session` (400), `file_mode_not_allowed` (403, the MCP key lacks the
file mode `session`), `session_not_found` (404, unknown, expired or another key's session), `invalid_location`, `invalid_attachments`, `attachments_need_tools`, `model_no_vision`, `too_many_images`, `not_an_image` (400), `invalid_stream`, `invalid_history`, `history_too_long`, `invalid_skills`, `skills_need_tools` (a skill list
with `tools: false`), `skill_not_available` (a requested skill is not permitted for the MCP key, or the key has no skills) (400), `tool_not_available` (400, a requested tool is not allowed for the MCP key),
`mcp_key_missing` (400), `mcp_unauthorized` / `mcp_unreachable` / `mcp_error` (502).

File endpoints for the test client (proxy key as for `/run`; MCP key in the header `X-MCP-Key`, else
`MCP_ACCESS_KEY`; `/file`, `/upload` and `/mcp/tools` take `session_id` as query parameter to work in a session's
folder). They reach the workspace only through the MCP tools, so the key's rights apply and every call is
in the MCP access log:

| Endpoint | Meaning |
|---|---|
| `GET /mcp/tools` | `{"tools": [...], "file_modes", "session_ttl_days", "session_ttl_range", "key_name", "server", "mcp_servers"}` – the tools and file modes of the MCP key (the client offers uploads only with `write_file`); `key_name` / `server` / `mcp_servers` from the MCP server's `GET /sessions/info` (missing with an older MCP server; the chat bot's settings show them) |
| `GET /file?path=<workspace path>` | The file as download (`Content-Disposition: attachment`, type from the extension, `nosniff`), read with `read_file` (base64) in chunks up to `OLLAMA_PROXY_FILE_MAX_BYTES`. Errors: `invalid_path` (400), `file_denied` (403), `file_not_found` (404), `file_too_large` (413), `file_error` (400). With `&info=1` only whether it exists, without reading it: `file_info` → `{"path", "type", "size", "modified"}`, `file_not_found` (404) if missing, `file_denied` (403) without `file_info` (the chat bot marks links to missing files) |
| `GET\|POST /sessions` (`GET ?q=text` searches titles and conversations), `GET\|PATCH\|DELETE /sessions/{id}` | The MCP key's sessions, forwarded to the MCP server's session API (see [mcp-tools.md](mcp-tools.md#file-modes-workspace-and-session)): list, create (`{ttl_days?, title?}`, e.g. to upload attachments into a new session before the run), details with transcript and files, change expiry/title, delete |
| `POST /upload?name=<file name>` | Raw body (≤ `OLLAMA_PROXY_UPLOAD_MAX_BYTES`) → `write_file` to `uploads/<YYYYMMDD-HHMMSS>-<name>` (name reduced to `A-Za-z0-9._-`, never overwrites) → `{"path", "name", "size"}`. Errors: `upload_not_permitted` (403, no `write_file` for the key), `empty_file` (400), `file_too_large` (413) |

`POST /system-prompt` (proxy key or test session, like `/run`): the same body as `/run`, `prompt` optional →
`{"system_prompt", "tools", "skills"?, "skill_warnings"?}` – the system prompt `/run` would send with these settings
(guard, tool/skill/output rules, skill index from the MCP server, the request's `systemprompt`). Nothing is sent to
the model; with `tools` the MCP server is asked for the key's skills. Same validation errors as `/run`.

`GET /status` (proxy key only, not test sessions): both Ollama servers in detail for the admin overview –
`ollama` and `image_ollama` (`{"configured": false}` without `OLLAMA_IMAGE_URL`) each with `url`, `ok`, `version`,
`models` (name, size, family, parameter size, quantization, capabilities, `loaded` with `size_vram`/`expires_at`)
or `error`/`message`; plus `default_model_installed` / `model_installed` and `proxy` (default model, busy, MCP URL).

`PUT /image-model` (proxy key only; `{"model"}` – must be installed on the image Ollama; used by the admin frontend, answer `{"model", "persisted"}`) switches the image model. Other endpoints as in the n8n Claude proxy: `GET /health` (with key: config incl. `default_timeout`, `timeout_range`, `file_max_bytes`, `upload_max_bytes`, `image_max_bytes`, `max_images` and `skills_prompt` (file present); `?deep=1` also checks Ollama **and** the MCP
connection), `GET /models` (now with `tools: true/false` = model supports tool calling and `vision: true/false` = model reads images; with a MCP key known – test session, `X-MCP-Key` or `MCP_ACCESS_KEY` – each model also carries `allowed: true/false` = the model may run with that key, from `OLLAMA_ALLOWED_MODELS` and the key's `models` right, see "Model rights"; the marking is best effort: without a reachable MCP server it stays out), `GET /models/check?model=`,
`GET /` test client (`proxy/static/client.html`): "Live view" (in Tools & limits) is "Steps" (default), "Thinking
only" or "Off" (no `stream`). "Thinking only" streams like "Steps" but shows only the thinking sections (and the
answer while it is written), without call details: the section is titled "Thinking", each thinking "Step n" (n = its model call, so steps without
thinking leave gaps), no "model call n · tools offered", no call counts in the status line; interim texts, tool calls and notes are left out of the view, not out of the Markdown
export. With "Steps" it uses `stream` and shows a
timeline per answer (model calls, thinking, interim text, tool calls with result excerpts; thinking and tool calls
are collapsed (the title of a model call's first section names the call, e.g. "model call 2 · tools offered"),
consecutive tool calls form one group "Tool calls (n)", parts still being written show animated dots; the thinking
being written is expanded and follows its newest text, and collapses when the next step starts; live updates patch the page in place, so sections can be opened
while text streams in; the timeline stays open for the
latest answer, and the last call's text is only left out when it is identical to the answer shown below); while the model writes text in its newest step (most likely the answer), that text is shown below the steps section and the section collapses automatically – unless the user has clicked a section title (steps, thinking, tool calls) of the running request; if tool calls follow, the text moves back as interim text and an automatically collapsed section opens again; a finished answer keeps the section's last state; "Stop" aborts the
request (in stream mode this also cancels it on the server). Three columns – request form, the answer rendered as Markdown
(built-in renderer that escapes all HTML and only links http(s) URLs; JSON answers are shown pretty-printed,
`information.thinking` as a collapsible block), and the raw JSON response with tool trace table (long arguments
and errors shortened to one line, full text on click). A request that breaks off (browser error such as "TypeError: Load failed", or a stream without result) shows a
yellow hint with "Retry" (same prompt) and "Proceed" (same prompt plus a note to check what is already done and
continue); while the stream is quiet for over 20 s the status line says so. An unfinished answer shows a yellow warning with the reason; on the latest answer it has a "Finish the open
parts" button that sends a follow-up prompt asking the model to complete what is open (in the session, or – without
session – with the unfinished exchange as `history`). Below the Send button a summary of the last request shows
duration, the model it ran with, tokens (in/out/total) and tokens/s. Times are shown as `S.mmm s`, `MM:SS.mmm` or `HH:MM:SS.mmm`
(hours and minutes only when not 0); the running timer and the timeout use whole seconds. With "Keep session"
(default on) the page stores the exchanges in the browser's `sessionStorage`, sends them as `history`, and shows the
whole conversation; "New session" clears it. The "Temperature" dropdown offers values from 0 to 2, each labelled with the
kind of task it suits (e.g. 0.1 for code and tool use, 0.7 for general writing, 1.1 for creative writing); "model
default" sends no `temperature`. The form is split into sections (Connection, Model, Tools & limits, Prompt)
that collapse and expand on a click on their header (Connection, Model and Tools & limits start collapsed); below them are the buttons Send, Stop (red) and New session,
then – each separated by a line – "Keep session" with the session information, and the status and summary of the
current request; a collapsed section shows a one-line summary of its
values (Model: model, temperature, "think on"/"think off", JSON), and the open/closed state is kept across reloads. Images and files: the client sends `rich_output: true`. A ```` ```svg ```` block (or a fenced/unfenced block that starts
with `<svg`) is shown as image (`<img>` with a data URL – no scripts, no external loads) with "Open" (the image alone
in a new tab), "Download .svg" and a collapsible "Source"; a block that is still being written stays code. If the answer links an `.svg` in the workspace (shown as
preview below the link), its SVG blocks are left out, so the image is not shown twice. A
`[label](workspace:path)` link becomes a download chip that fetches the file with `GET /file` (both keys) and saves
it under its name; a linked image (`.png`, `.jpg`, `.jpeg`, `.webp`, `.svg`) is also shown as a preview below the
link (previews are reloaded after every request, as the model may have changed the file). Only linked files are offered for
download (file names in the text or in code blocks are not turned into links). Images the model looked at with `view_image` or generated with `generate_image` but did not link are listed
once below the answer with previews ("Images generated in this request", "Images the model looked at", or
"Images generated and looked at by the model" for an image that is both); linked images are not repeated there.
"Images the model looked at (n)" is collapsed by default, with an (i) icon in front (click to show the previews). A click on an image in the answer column (workspace previews, thumbnails, attached images, SVGs from the answer)
opens it in an overlay on a dark backdrop: large images fit the window, smaller ones are shown in their original
size; the bar shows the name and pixel size, with "New tab", "Download" and ✕ (also Esc or a click next to the
image). The overlay shows the image as `<img>` too. "Attach files" in the Prompt section (or dropping files on the
prompt) adds files, shown as removable chips with their size; on Send they are uploaded with `POST /upload` first
(nothing is sent if an upload fails) and passed as `attachments`. The button is disabled, with the reason as tooltip
and hint, unless `GET /mcp/tools` lists `write_file` for the MCP key (checked on page load and when a key changes),
"MCP tools" is on and "Only these tools" (if set) contains `write_file`. The question in the chat shows the attached
files as download chips; Retry/Proceed send the same uploaded files again, `history` names their paths, and the
Markdown export lists them. Attached files that are not sent yet are not kept across reloads.
File mode and session archive: in "Tools & limits" the client offers "Files" – "Directory" or "Session" (only the
modes the MCP key permits, from `GET /mcp/tools`) – and "Session kept for" ("key default" = no `session_ttl_days` is sent, so the MCP key's lifetime applies; or 1–30
days); a
hint below names the current session (folder) and its expiry. With tools the client sends `file_mode`, the
current `session_id` (in "Directory" mode the session only keeps the conversation) (kept in `sessionStorage` with the conversation) or, for a new session, `session_ttl_days`,
and stores the id from `information.session` (while a run streams, already from the `start` event); file links,
previews and downloads use the session of the answer they belong to (each turn keeps its id), uploads the current one (`session_id` on
`/file` and `/upload`; when files are attached to the first question, the session is created with
`POST /sessions` before the upload). "New session" also starts a new session folder; switching the file mode
while a conversation is shown asks first and starts a new conversation. Without "Keep session" every request gets
its own session (Retry/Proceed reuse the one of the answer). The section "Session archive" (collapsed at first;
loaded when opened, with a reload icon) lists the key's sessions – title, created, turns, time left – with
"Open" (the successful turns become the conversation and its history; the session is continued), "Keep n days"
(sets the expiry to the chosen "Session kept for", or the key's default, from now) and "Delete". The search box above the list (debounced, Enter searches at once) filters by title and conversation via `GET /sessions?q=`; hits in the conversation show a marked snippet. A request to an expired session shows the
error and forgets the session id.
Test sessions: opened from the admin frontend ("Test client" of a key, see
[admin-frontend.md](admin-frontend.md)), the page takes the token from the URL fragment and uses it as proxy key; the
key fields (proxy API key, MCP access key) are hidden and a box names the key and the expiry ("End test session"
clears the tab's stored state and shows the fields again).
The proxy accepts a valid test session token (signature with `MCP_TEST_SESSION_SECRET`, not expired) instead of
`OLLAMA_PROXY_API_KEY` on all endpoints and then always uses the token itself as MCP key – `mcp_key`, `X-MCP-Key` and
`MCP_ACCESS_KEY` are ignored; the MCP server checks the token again and applies the rights of its key. `GET /health`
reports `test_session: true/false`.
A pulse icon at the right of the "Connection" header runs the deep health check (`GET /health?deep=1`, without
toggling the section): it pulses while checking, then turns green (proxy, Ollama and MCP fine) or red (see the raw
response). A document icon at the right of the "Prompt" header opens a dialog with the assembled system prompt
(`POST /system-prompt` with the form's current settings; character count, tools on/off, offered skills and skill
warnings below it; *Copy*, *Close*). An (i) icon next to each key field explains on mouse-over where the key comes from
and what it is for. Below "Max tool rounds" and "Timeout" the server default and the allowed range are shown (taken
from `/health`; requests cannot exceed the proxy's `OLLAMA_MAX_TOOL_ROUNDS`). The raw response is shown as a JSON tree: objects and arrays collapse and expand
(levels below the second start collapsed); every line is cut to the column width with "…" (no horizontal
scrolling), and a click on a string shows it in full, wrapped. Its header shows "Last update: HH:MM:SS" (the time the
shown response arrived, kept across reloads).
The column headers "Answer (Markdown)" and "Raw response" look like the form's section headers. The answer column keeps the end of the answer in view – also while it streams and when images
load after it was rendered – until the user scrolls up; scrolling back to the end follows again. The download icon
in the "Answer (Markdown)" header ("Save as Markdown"; disabled while there is nothing to save) downloads the shown exchanges (the whole session, or
the last answer without one) as `chat-<date>-<time>.md`: each question with its thinking (as quotes), interim texts,
tool calls (name, arguments, ok/error – no results) and the answer, including the not-finished warning. Failed requests are not added; the oldest exchanges are left out when
the limits would be exceeded. All form fields (incl. the keys and the chosen model), the last raw response and the
conversation are kept in `sessionStorage` across reloads of the tab; closing the tab clears them. With a key
present, the model list is loaded automatically on page load. The same download icon in the "Raw response" header ("Download protocol", right of "Last update"; disabled while
there is nothing to save) saves a technical protocol of the same exchanges as `protocol-<date>-<time>.md`: per
question the time, the settings (model, temperature, think, JSON, tools, skills, own system prompt, location
shared), the question, the steps (model calls, tool calls with arguments and result excerpts as the live view
received them – as ```` ```json ```` block, indented when the result is complete JSON –, notes such as the link check, interim texts of tool rounds) and the complete JSON response incl.
`information` (tokens, timings, tool calls, thinking). Without live view only the response's `tool_calls` (name,
arguments, status, duration) are known. The client keeps the complete response with each exchange in
`sessionStorage`; if the storage is full, older exchanges are stored without it (until a reload they stay complete
in memory) and their protocol shows the answer and key figures instead.

## Model rights

The key's `models` right (see [access-keys-and-rights.md](access-keys-and-rights.md)) decides which Ollama models are
available to requests that run with this key. Before every `/run` – also in stream mode and without tools – the proxy
asks the MCP server with the request's MCP key (`GET /models` on the MCP port) and the requested model, or `OLLAMA_MODEL`
when the request names none, must be in its list; otherwise 400 `model_not_allowed`. The global `OLLAMA_ALLOWED_MODELS` applies
as well (the model has to satisfy both; a model outside it is refused as before, without asking the MCP server). Test
session tokens inherit the key's right.

The lookup runs on every request, so changes to the key take effect right away and the proxy keeps no state; when the
MCP server cannot be reached or rejects the key, the run is refused (502 `mcp_unreachable` / `mcp_unauthorized`) – the
restriction is not best-effort. An older MCP server without the endpoint leaves the keys unrestricted. The test client's
model list (`GET /models`) marks each model `allowed` when it can resolve the key's right; not-allowed models are
disabled in the dropdown.

## Tool loop

1. System prompt = guard (`guard_prompt.md`) + current date (weekday, ISO date, `OLLAMA_PROMPT_TIMEZONE`) + tool rules (`tools_prompt.md`, only with tools: check the
   available tools – and research on the web if a web tool is available – before answering; never invent results) + skill rules and
   index (`skills_prompt.md`, only with active skills) + chat output rules (`rich_output_prompt.md`, only with
   `rich_output`) + completion report
   rule (`unfinished_prompt.md`, only with `mark_unfinished`) + the workflow
   prompt in `<n8n_systemprompt>` (closing tag defused) + reminder.
2. Open an MCP session with the access key, list the permitted tools, convert them to Ollama function tools.
3. Call `/api/chat` with `tools`. If the reply contains `tool_calls`, run each via MCP and append
   `{"role": "tool", "tool_name", "content"}`; a result that is pure JSON is written compactly (no indentation),
   then cut to `OLLAMA_MAX_TOOL_RESULT_CHARS` with a note giving the full length (`information.tool_calls[]` and the
   `tool_result` event then have `truncated: true` and the full length; the test client marks such a step); repeat.
4. After `max_tool_rounds` rounds, one last call **without** tools and with a "budget used up" note.
5. With `json: true`: tool rounds run without Ollama's JSON mode; if the final text is not JSON, one more call in
   JSON mode (without tools) asks for the answer as JSON.

Tool failures (denied, not found, …) are passed to the model as tool results, so it can adapt. Every tool call is
logged by the MCP server under the proxy's key.

## Skills

If the MCP key has the `skills` right (see [mcp-tools.md](mcp-tools.md#skills)) and the request does not send
`skills: false`, the proxy calls `list_skills` once, keeps the requested skills (all, or the `skills` list) and adds
`skills_prompt.md` plus an index `<available_skills>` (`- name: description` per line) after the tool rules – like
Claude Code, the model sees only the descriptions and loads a skill with `load_skill` when the task matches.

- The model is offered `load_skill`, `read_skill_file` and (with `run_code`) `run_skill_script`, also when `tools` is
  a list; `list_skills` is not offered (the index is in the prompt). Without active skills no skill tool is offered.
  Calls for a skill outside the request's list are refused by the proxy.
- `allowed-tools`: after a successful `load_skill` whose `allowed_tools` names available MCP tools, the following
  rounds offer only those tools (union over all loaded skills) plus the skill tools; a `note` event reports it.
  Names that are no MCP tool (e.g. Claude Code's `Read` or `Bash(git:*)`) are ignored; if none is left, nothing is
  restricted and a warning is added.
- If the request sends `skills` explicitly (`true`) but the MCP key has no skills right, or no skill is found, the request runs without skills and `information.skills` / the `start` event carry a warning (shown in the test client); without the field (e.g. n8n) this stays silent.
- `information.skills = {offered, loaded, warnings}` when skills were active; warnings include skill names that
  exist in more than one folder (the most specific one is used). The test client shows the warnings in a yellow
  box and the offered skills in the timeline; a `load_skill` call is shown as its own highlighted step "LOAD SKILL <name>" (never grouped with other tool calls, counted in the steps summary; without live steps the answer starts with "Load skill: <names>" from `information.skills.loaded`), and the Markdown export has a "LOAD SKILL" heading per loaded skill plus the warnings. Its "Tools &
  limits" section has a "Skills" checkbox and an "Only these skills" field.

## Images (vision models)

Whether a model can read images comes from Ollama's model capabilities (`vision`, from `/api/tags`, else
`/api/show`; e.g. `qwen4`, `gemma4`). Images are always read through the MCP tool `read_file` (base64, in chunks),
must be PNG, JPEG or WebP by their content, at most `OLLAMA_PROXY_IMAGE_MAX_BYTES` each and `OLLAMA_PROXY_MAX_IMAGES` per request.
`information.images = {attached, viewed}` lists the paths.

- **Image attachments**: an attachment with an image extension is read and sent with the prompt as Ollama
  `images`. A model without vision gives 400 `model_no_vision` (unknown capability: sent anyway); more images than
  allowed give `too_many_images`, a file that is no such image `not_an_image`.
- **`view_image`** – a tool of the proxy (not of the MCP server): offered with tools when the model has vision and
  the MCP key may use `read_file`; with a `tools` list only if the list names `view_image` (otherwise a `note`
  event says why it is missing). The tool result tells the model that the image follows; after the round's tool
  results the proxy adds one user message with the round's images (Ollama takes images in messages, not in tool
  results). Errors (not found, no image, limit reached) are passed to the model as tool results.
- **`generate_image`** – a tool of the proxy: offered with tools when `OLLAMA_IMAGE_URL` is set and the MCP key may
  use `write_file` (with a `tools` list only if listed; otherwise a `note` says why). It asks the image Ollama
  (`OLLAMA_IMAGE_MODEL`, `POST /api/generate`) for a PNG and saves it with `write_file` (never overwrites), so the key's
  rights, write limit and access log apply; the path is reported in `information.images.generated`, and `information.image_generation` has `model`, `images`
  (saved), `failed`, `duration_ms` (all calls), `bytes` and `sizes` – the test client shows it as last line of the
  summary ("-> images: 1 × 768x512 (358 KB) in 13.9 s with x/z-image-turbo"). Details,
  setup and how to undo it: [image-generation.md](image-generation.md). `/health` reports `image_generation`
  (with `?deep=1` also whether the image Ollama is reachable and has the model).
- Images are not part of `history`; a later turn only knows the path and calls `view_image` again if needed.
  Images use a lot of context – raise `OLLAMA_NUM_CTX` if several large images are cut off.
- The `start` event has `vision` (with tools). The test client marks models with "· vision", shows image
  attachments as thumbnails in the question and the image of a successful `view_image` call in its tool step
  (click opens it), shows previews for `[name](workspace:…)` links to images, and warns when images are attached
  for a model without vision.

## Location

`get_location` – a tool of the proxy: offered with tools only when the request has a `location` (with a `tools` list
only if the list names `get_location`; otherwise a `note` says why). It returns
`{"latitude", "longitude", "accuracy_m"?, "age_seconds"?, "source", "note"}`; the note tells the model to pass the
coordinates explicitly to other tools, with example URLs for weather (wttr.in, Open-Meteo) and the place name
(Nominatim) – services called without a location locate the server by its IP address, not the user. The proxy
itself does no geocoding and sends the position nowhere. So "Where is it warmer right now, in Hamburg or here?" works with
`get_location` + web tools. The position is not logged and not part of `information` (the call appears in
`tool_calls`, without result).

Test client: "Share my location" in Tools & limits (off by default, only with MCP tools). Turning it on asks the
browser for permission; then each request gets the current position (cached by the browser for up to 5 minutes,
10 s timeout; if that fails, the request is sent without it and the reason is shown below the option). Browsers
offer geolocation only in a secure context – the client on `http://localhost:8098` works, on
`http://<LAN address>:8098` the option is disabled (use https, e.g. a reverse proxy).

## n8n

HTTP Request node: `POST http://host.docker.internal:8098/run`, Header Auth `X-API-Key`, JSON body, e.g.
`{"prompt": "Summarize docs/notes.txt", "tools": ["list_dir", "read_file"]}`. Set the node timeout ≥ `timeout`.
Use a model with tool support (`GET /models` → `tools: true`).
