# Chatbot, Claude proxies, Ollama proxy

| Part | What | Runs as | Docs |
|---|---|---|---|
| [chatbot/](chatbot/) | Shared chat assistant (service + widget) for [jc://flow/](https://github.com/jc-prg/kanban) and other apps | a container per app, built by the app | [chatbot/README.md](chatbot/README.md) |
| [proxy-claude/](proxy-claude/) | `claude` CLI on the host: socket proxy for the chatbot, HTTP proxy for n8n | systemd `--user` services | [proxy-claude/README.md](proxy-claude/README.md) |
| [proxy-ollama/](proxy-ollama/) | MCP workspace server, admin frontend, code runner and an Ollama proxy that lets local models use its tools (tested on a Mac mini only) | docker compose (`docker-compose-proxy-ollama*.yml`) | [proxy-ollama/README.md](proxy-ollama/README.md) |

The parts can run on different hosts. On each host: clone this repo, copy `.env.example` to `.env` (or let
`proxy-claude/install.sh` / `proxy-ollama/scripts/init-env.sh` do it) and fill in the sections of the parts that run
there – the header of `.env.example` says which section belongs to which part.

```bash
proxy-claude/install.sh            # Claude socket proxy for the chatbot ("n8n" or "all" for the n8n proxy)
proxy-ollama/scripts/init-env.sh   # proxy-ollama: secrets, data folders; then (COMPOSE_FILE in .env):
docker compose up -d --build
```
