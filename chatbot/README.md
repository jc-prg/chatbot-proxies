# Chatbot

Shared Claude chat assistant for the CV-App and the Kanban app: a FastAPI service (one container per app, chosen by
`CHATBOT_PROFILE`), the chat widget both apps embed, and the Claude proxy that runs the `claude` CLI on the host.

- Setup of the proxy (once per host): `proxy/install.sh`, then check `curl --unix-socket /tmp/claude-sockets/proxy.sock http://proxy/health?deep=1`
- Each app builds the service from this checkout (`CHATBOT_SRC` in its `.env`) — see the app's docs
  (CV-App `CLAUDE.md` › Chatbot, Kanban `docs/configuration.md` › Chat bot).
- Developer notes: [CLAUDE.md](CLAUDE.md), architecture history: [docs/concept.md](docs/concept.md).
