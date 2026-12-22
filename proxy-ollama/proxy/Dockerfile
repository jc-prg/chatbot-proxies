FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY static ./static
COPY tests ./tests
COPY guard_prompt.md tools_prompt.md unfinished_prompt.md skills_prompt.md rich_output_prompt.md ./

USER 1000:1000
EXPOSE 8098
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8098/health', timeout=3)"
CMD ["python", "-m", "app.main"]
