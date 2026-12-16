FROM node:24-alpine

WORKDIR /app
COPY server.js ./

# runs as the user given by docker compose (UID/GID), default 1000 (the image's "node" user)
USER 1000:1000
EXPOSE 8790
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s \
  CMD node -e "fetch('http://127.0.0.1:8790/health').then(r => process.exit(r.ok ? 0 : 1), () => process.exit(1))"
CMD ["node", "server.js"]
