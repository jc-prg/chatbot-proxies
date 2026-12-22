"""Proxy configuration from environment variables (see .env.example and docs/proxy.md)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
TIMEOUT_LIMIT = (30, 900)


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    return default if not raw else raw in ("1", "true", "yes", "on")


def _list(name: str) -> list[str]:
    return [p.strip() for p in os.environ.get(name, "").split(",") if p.strip()]


@dataclass
class Config:
    host: str = "0.0.0.0"
    port: int = 8098
    api_key: str = ""
    ollama_url: str = "http://host.docker.internal:11434"
    default_model: str = "qwen4:35b-a3b"
    allowed_models: list[str] = field(default_factory=list)
    keep_alive: str = "10m"
    num_ctx: int | None = None
    timeout: int = 300
    model_check_ttl: int = 24 * 3600
    models_list_ttl: int = 60
    max_concurrent: int = 1
    max_body_bytes: int = 1024 * 1024
    guard_prompt_file: Path = HERE / "guard_prompt.md"
    tools_prompt_file: Path = HERE / "tools_prompt.md"
    unfinished_prompt_file: Path = HERE / "unfinished_prompt.md"
    skills_prompt_file: Path = HERE / "skills_prompt.md"
    rich_output_prompt_file: Path = HERE / "rich_output_prompt.md"
    mark_unfinished: bool = True
    client_file: Path | None = HERE / "static" / "client.html"
    cors_origins: list[str] = field(default_factory=list)
    mcp_url: str = "http://mcp-server:8765/mcp"
    mcp_access_key: str = ""
    tools_default: bool = False
    max_tool_rounds: int = 8
    max_tool_result_chars: int = 100_000
    mcp_timeout: int = 120
    file_max_bytes: int = 20_000_000      # /file downloads
    upload_max_bytes: int = 5_000_000     # /upload (the MCP key's write limit applies too)
    image_max_bytes: int = 10_000_000     # one image sent to a vision model (attachment or view_image)
    max_images: int = 4                   # images per /run request (attachments + view_image calls)
    test_session_secret: str = ""         # shared with the MCP server: test sessions from its admin frontend
    image_ollama_url: str = ""            # a second Ollama with an image model: enables generate_image
    image_model: str = "x/z-image-turbo"
    image_timeout: int = 300              # seconds for one generated image
    image_model_file: Path = Path("/data/image_model")   # the image model chosen in the admin frontend (overrides IMAGE_MODEL)
    prompt_timezone: str = "UTC"          # time zone of the current date in the system prompt

    @classmethod
    def from_env(cls) -> "Config":
        client = os.environ.get("CLIENT_FILE")
        cfg = cls(
            port=_int("PROXY_PORT", 8098),
            api_key=os.environ.get("PROXY_API_KEY", "").strip(),
            ollama_url=os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434").rstrip("/"),
            default_model=os.environ.get("OLLAMA_MODEL", "qwen4:35b-a3b").strip(),
            allowed_models=_list("ALLOWED_MODELS"),
            keep_alive=os.environ.get("OLLAMA_KEEP_ALIVE", "10m").strip() or "10m",
            num_ctx=_int("OLLAMA_NUM_CTX", 0) or None,
            timeout=_int("OLLAMA_TIMEOUT", 300),
            model_check_ttl=_int("MODEL_CHECK_TTL", 24 * 3600),
            models_list_ttl=_int("MODELS_LIST_TTL", 60),
            max_concurrent=max(1, _int("MAX_CONCURRENT", 1)),
            max_body_bytes=_int("MAX_BODY_BYTES", 1024 * 1024),
            guard_prompt_file=Path(os.environ.get("GUARD_PROMPT_FILE") or HERE / "guard_prompt.md"),
            tools_prompt_file=Path(os.environ.get("TOOLS_PROMPT_FILE") or HERE / "tools_prompt.md"),
            unfinished_prompt_file=Path(os.environ.get("UNFINISHED_PROMPT_FILE") or HERE / "unfinished_prompt.md"),
            skills_prompt_file=Path(os.environ.get("SKILLS_PROMPT_FILE") or HERE / "skills_prompt.md"),
            rich_output_prompt_file=Path(os.environ.get("RICH_OUTPUT_PROMPT_FILE") or HERE / "rich_output_prompt.md"),
            mark_unfinished=_bool("MARK_UNFINISHED", True),
            client_file=(Path(client) if client else None) if client is not None else HERE / "static" / "client.html",
            cors_origins=_list("CORS_ORIGINS"),
            mcp_url=os.environ.get("MCP_URL", "http://mcp-server:8765/mcp").strip(),
            mcp_access_key=os.environ.get("MCP_ACCESS_KEY", "").strip(),
            tools_default=_bool("TOOLS_DEFAULT", False),
            max_tool_rounds=max(1, _int("MAX_TOOL_ROUNDS", 8)),
            max_tool_result_chars=_int("MAX_TOOL_RESULT_CHARS", 100_000),
            mcp_timeout=_int("MCP_TIMEOUT", 120),
            file_max_bytes=_int("PROXY_FILE_MAX_BYTES", 20_000_000),
            upload_max_bytes=_int("PROXY_UPLOAD_MAX_BYTES", 5_000_000),
            image_max_bytes=_int("PROXY_IMAGE_MAX_BYTES", 10_000_000),
            max_images=max(0, _int("PROXY_MAX_IMAGES", 4)),
            test_session_secret=os.environ.get("TEST_SESSION_SECRET", "").strip(),
            image_ollama_url=os.environ.get("IMAGE_OLLAMA_URL", "").strip().rstrip("/"),
            prompt_timezone=os.environ.get("PROMPT_TIMEZONE", "").strip() or "UTC",
            image_model=os.environ.get("IMAGE_MODEL", "").strip() or "x/z-image-turbo",
            image_timeout=max(10, _int("IMAGE_TIMEOUT", 300)),
            image_model_file=Path(os.environ.get("IMAGE_MODEL_FILE", "").strip() or "/data/image_model"),
        )
        try:
            chosen = cfg.image_model_file.read_text().strip()
        except OSError:
            chosen = ""
        if chosen:
            cfg.image_model = chosen
        return cfg

    def default_timeout(self) -> int:
        return max(TIMEOUT_LIMIT[0], min(TIMEOUT_LIMIT[1], self.timeout))
