# Chatbot

Shared Claude chat assistant for [jc://flow/](https://github.com/jc-prg/kanban) and other apps: a FastAPI service (one container per app, chosen
by `CHATBOT_PROFILE`) and the chat widget the apps embed. Its backends live next to it in this repo: the Claude socket
proxy (`../proxy-claude`, runs the `claude` CLI on the host) and the Ollama proxy (`../proxy-ollama`).

- Setup of the Claude proxy (once per host): `proxy-claude/install.sh` in the repo root (settings: section A of the
  repo's `.env`), then check `curl --unix-socket /tmp/claude-sockets/proxy.sock 'http://proxy/health?deep=1'`
- Each app builds the service from this folder (`CHATBOT_SRC=<repo>/chatbot` in its `.env`) — see the app's docs
  (e.g. jc://flow/ `docs/configuration.md` › Chat bot).
- Developer notes: [CLAUDE.md](CLAUDE.md), architecture history: [docs/concept.md](docs/concept.md).
