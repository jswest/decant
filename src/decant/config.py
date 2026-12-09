from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator

CONFIG_DIR = Path.home() / ".decant"
CONFIG_PATH = CONFIG_DIR / "config.yaml"
CACHE_DIR = CONFIG_DIR / "cache"

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ConfigMissingError(Exception):
    """Raised when ~/.decant/config.yaml does not exist."""


LLMProvider = Literal["ollama", "openai"]

DEFAULT_HOSTS: dict[str, str] = {
    "ollama": "http://localhost:11434",
    "openai": "http://localhost:8000/v1",
}


class OllamaConfig(BaseModel):
    """Settings for the summary-mode LLM.

    The section keeps its historical `ollama:` name for backward compatibility,
    but `provider` selects the wire protocol:

    - `ollama` (default): Ollama's native `/api/chat` + `/api/tags`.
    - `openai`: any OpenAI-compatible server (`/v1/chat/completions` +
      `/v1/models`), e.g. oMLX, LM Studio, llama.cpp's llama-server, vLLM.
    """

    provider: LLMProvider = "ollama"
    host: str = "http://localhost:11434"
    api_key: str | None = None
    model: str = "qwen3:32b"
    fast_model: str | None = None
    request_timeout_s: int = 300


class CacheConfig(BaseModel):
    ttl_hours: int = 24


class FetchConfig(BaseModel):
    request_timeout_s: int = 60
    navigation_wait: str = "networkidle"
    block_resources: list[str] = Field(
        default_factory=lambda: ["image", "font", "media"]
    )


class SearchConfig(BaseModel):
    brave_api_key: str | None = None
    ttl_hours: int = 1
    default_top: int = 10
    default_token_budget: int = 4096
    default_country: str = "us"
    default_lang: str = "en"


class Config(BaseModel):
    contact_email: str
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    cache: CacheConfig = Field(default_factory=CacheConfig)
    fetch: FetchConfig = Field(default_factory=FetchConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)

    @field_validator("contact_email")
    @classmethod
    def _validate_email(cls, v: str) -> str:
        if not EMAIL_RE.match(v):
            raise ValueError(f"not a plausible email: {v!r}")
        return v


def load_config(path: Path | None = None) -> Config:
    path = path or CONFIG_PATH
    if not path.exists():
        raise ConfigMissingError(str(path))
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    if env_key := os.environ.get("BRAVE_SEARCH_API_KEY"):
        data.setdefault("search", {})["brave_api_key"] = env_key
    if env_key := os.environ.get("DECANT_LLM_API_KEY"):
        data.setdefault("ollama", {})["api_key"] = env_key
    return Config.model_validate(data)


def save_config(cfg: Config, path: Path | None = None) -> None:
    path = path or CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        yaml.safe_dump(cfg.model_dump(), f, sort_keys=False)
