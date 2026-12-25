# CLAUDE.md

Three parts that belong together, one subdirectory each. They may run on different hosts; every host has its own
checkout and its own `.env` (template `.env.example`, sections per part – fill only the parts of that host).

```
chatbot/        shared chat bot service (FastAPI) + widget for CV-App / Kanban; built by the apps   → chatbot/CLAUDE.md
proxy-claude/   host proxies for the claude CLI (systemd --user): socket_proxy.py (chatbot),
                http_proxy.py (n8n), shared claude_cli.py, workspace_mcp.py (chat uploads)         → proxy-claude/README.md
proxy-ollama/   MCP server + admin frontend + code runner + Ollama proxy (n8n, chatbot's Ollama backend)
                                                                                                    → proxy-ollama/CLAUDE.md
docker-compose-proxy-ollama.yml        proxy-ollama on one host (mcp-server, code-runner, proxy)
docker-compose-proxy-ollama-mcp.yml    host A: mcp-server + code-runner      (both extend the first file)
docker-compose-proxy-ollama-proxy.yml  host B: proxy alone
```
History: `chatbot/` and `proxy-claude/socket_proxy.py` come from this repo (chatbot), `proxy-ollama/` from mcp.sicher
(merged with history, `git log --follow`), `proxy-claude/http_proxy.py` from ../claude-proxy (no history), 2026-12-22.

How they connect: app → chatbot service → Unix socket → `socket_proxy.py` → `claude`; chatbot service (Ollama
backend) / n8n → Ollama proxy (`/run`) → Ollama + MCP server tools; n8n → `http_proxy.py` → `claude` without tools.
The Ollama proxy's `/run` API copies the n8n Claude proxy's (a workflow switches by URL and key).

## Commands (repo root)

```bash
# chatbot + proxy-claude tests, no local Python packages needed:
docker run --rm -v "$PWD":/repo -w /repo python:3.12-slim sh -c \
  "pip install -q -r chatbot/service/requirements.txt -r chatbot/service/requirements-dev.txt && python -m pytest -q -p no:cacheprovider"
proxy-claude/install.sh [socket|n8n|all]          # install / update the Claude proxies (after a change there or in .env)
proxy-ollama/scripts/init-env.sh [--from <old .env>] && docker compose up -d --build   # proxy-ollama (COMPOSE_FILE in .env)
# proxy-ollama tests: proxy-ollama/CLAUDE.md › Commands
```
The apps build the chatbot image from `chatbot/` (`CHATBOT_SRC=<repo>/chatbot`, dockerfile `service/Dockerfile`).

## .env

One file per host, plain `KEY=value` (systemd `EnvironmentFile` and docker compose both read it: no quotes, no
`${…}`, no `export`). Every name carries its part's prefix: `CLAUDE_SOCKET_*`, `CLAUDE_N8N_*` (+ shared `CLAUDE_BIN`),
`MCP_*` (MCP server, code runner), `OLLAMA_*` (Ollama proxy), `COMPOSE_FILE`. The compose files map them to the
names the containers read (unchanged since before the merge); the Claude proxies read the prefixed names with the
old names as fallback (`claude_cli.env()`). A new setting: `.env.example` (right section, comment), the compose file
or the proxy's `env()` call, and the part's docs. The chatbot's own settings stay in the apps' `.env`
(`.env.example` section Z lists them for reference).

## Rules

- Each part keeps its rules: `chatbot/CLAUDE.md`, `proxy-ollama/CLAUDE.md` (English everywhere, `paths.py`, catalog, …).
- No key of `.env` may reach Claude: both Claude proxies build its environment with `claude_cli.claude_env()`
  (passthrough list only); test `proxy-claude/tests/test_claude_cli.py`.
- The n8n proxy keeps Claude without tools (`--tools ""`, `--disallowedTools`, no `--dangerously-skip-permissions`);
  the socket proxy is only reachable through its socket (mode 600).
- Tests alongside changes in the part's tests (`chatbot/service/tests`, `proxy-claude/tests`, `proxy-ollama/*/tests`).

## Release

Per part: „release chatbot“, „release proxy-claude“, „release proxy-ollama“ (also „… minor/patch/major“).
1. Working tree must be clean (else ask whether to commit first). Commits since the part's last tag that touch it:
   `git log <last tag>..HEAD -- <part>/` (tags `chatbot-vX.Y.Z` – before the merge `vX.Y.Z` –, `proxy-claude-vX.Y.Z`,
   `proxy-ollama-vX.Y.Z`; find it with `git tag -l '<part>-v*' --sort=-v:refname | head -1`); none → no release.
2. Bump: any `feat` → minor, otherwise patch; major only when asked; „release minor/patch“ overrides.
3. Write the number to `<part>/VERSION` (proxy-ollama: `proxy-ollama/scripts/set-version.sh X.Y.Z`, copies it into the
   images), add `## vX.Y.Z — <date>` on top of `<part>/CHANGELOG.md` (user-facing summary), run the part's tests.
4. Commit `release: <part> vX.Y.Z`, annotated tag `git tag -a <part>-vX.Y.Z -m "<part> vX.Y.Z"`. Push only when asked.
5. Remind: chatbot → rebuild the apps' `chatbot` containers; proxy-claude → `proxy-claude/install.sh` on its hosts;
   proxy-ollama → `docker compose up -d --build` on its hosts.
