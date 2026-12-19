# Build context: root of the chatbot repo (docker-compose: context ${CHATBOT_SRC:-../chatbot}, dockerfile service/Dockerfile)
FROM python:3.12-slim

WORKDIR /app

COPY service/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

COPY VERSION service/main.py ./
COPY service/backends/ ./backends/
COPY service/profiles/ ./profiles/
COPY widget/ ./widget/

# CHATBOT_PROFILE (cvapp | kanban …) chooses profiles/<name>/ — set by the app's docker-compose.yml.
# api_client.py (profile cvapp only) comes in as a volume, API_CLIENT_SRC points to it.
EXPOSE ${CHATBOT_PORT:-3032}
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${CHATBOT_PORT:-3032}"]
