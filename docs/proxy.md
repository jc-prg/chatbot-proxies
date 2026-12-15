# Proxy (n8n → Ollama with MCP tools)

Re-implementation of `../proxy` (same API, so an n8n workflow can switch by changing URL and key) that can let
the model use the MCP tools. Without `tools` it behaves like the original: one `/api/chat` call, no `tools`.

## API

`POST /run`, header `X-API-Key: <PROXY_API_KEY>` (or `Authorization: Bearer`).

| Field | Required | Meaning |
|---|---|---|
| `prompt` | yes | User prompt |
| `systemprompt` | no | Workflow system prompt (subordinate to the guard prompt) |
| `model` | no | Ollama model, else `OLLAMA_MODEL`; restricted by `ALLOWED_MODELS` |
| `think` | no | Thinking mode; text in `information.thinking` |
| `json` | no | Force JSON output |
| `temperature` | no | 0–2 |
| `timeout` | no | Seconds, clamped 30–900; covers the **whole** request incl. all tool rounds |
| `tools` | no | `true` = all tools the MCP key allows, a list of tool names, or `false` (default `TOOLS_DEFAULT`) |
| `mcp_key` | no | MCP access key for this request (else `MCP_ACCESS_KEY`) – lets workflows use keys with different rights |
| `max_tool_rounds` | no | Lower the round limit (`MAX_TOOL_ROUNDS` is the maximum) |

Response (always JSON), as in `../proxy`: a JSON object from the model (repaired if needed), `{"data": [...]}` for
arrays, otherwise `{"answer": "..."}`; errors `{"error", "code"}`. `information` (or `_information`) contains
timings and tokens **summed over all Ollama calls**, plus `ollama_calls` and, with tools,
`tool_rounds` and `tool_calls: [{name, args, ok, duration_ms, error?}]`.

New error codes: `invalid_tools`, `tool_not_available` (400, a requested tool is not allowed for the MCP key),
`mcp_key_missing` (400), `mcp_unauthorized` / `mcp_unreachable` / `mcp_error` (502).

Other endpoints as in `../proxy`: `GET /health` (with key: config; `?deep=1` also checks Ollama **and** the MCP
connection), `GET /models` (now with `tools: true/false` = model supports tool calling), `GET /models/check?model=`,
`GET /` test client (with tool trace table).

## Tool loop

1. System prompt = guard (`guard_prompt.md`) + tool rules (`tools_prompt.md`, only with tools) + the workflow
   prompt in `<n8n_systemprompt>` (closing tag defused) + reminder.
2. Open an MCP session with the access key, list the permitted tools, convert them to Ollama function tools.
3. Call `/api/chat` with `tools`. If the reply contains `tool_calls`, run each via MCP and append
   `{"role": "tool", "tool_name", "content"}` (truncated to `MAX_TOOL_RESULT_CHARS`); repeat.
4. After `max_tool_rounds` rounds, one last call **without** tools and with a "budget used up" note.
5. With `json: true`: tool rounds run without Ollama's JSON mode; if the final text is not JSON, one more call in
   JSON mode (without tools) asks for the answer as JSON.

Tool failures (denied, not found, …) are passed to the model as tool results, so it can adapt. Every tool call is
logged by the MCP server under the proxy's key.

## n8n

HTTP Request node: `POST http://host.docker.internal:8098/run`, Header Auth `X-API-Key`, JSON body, e.g.
`{"prompt": "Summarize docs/notes.txt", "tools": ["list_dir", "read_file"]}`. Set the node timeout ≥ `timeout`.
Use a model with tool support (`GET /models` → `tools: true`).
