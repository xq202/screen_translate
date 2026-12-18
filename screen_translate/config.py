"""Configuration management for Screen Translate."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

APP_NAME = "screen-translate"
if sys.platform == "win32":
    DEFAULT_CONFIG_DIR = (
        Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_NAME
    )
    DEFAULT_SHORTCUT = "Alt+Shift+T"
else:
    DEFAULT_CONFIG_DIR = (
        Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_NAME
    )
    DEFAULT_SHORTCUT = "Meta+Shift+T"
DEFAULT_CONFIG_PATH = DEFAULT_CONFIG_DIR / "config.json"


@dataclass
class AppConfig:
    """Persistent user configuration."""

    ollama_url: str = "http://localhost:11434"
    ollama_model: str = ""
    translation_engine: str = "local"
    online_provider: str = "google"
    online_api_url: str = "https://api.openai.com/v1"
    online_api_key: str = ""
    online_model: str = "gpt-4o-mini"
    local_model_dir: str = ""
    source_language: str = "Auto"
    target_language: str = "Vietnamese"
    ocr_languages: str = "eng"
    capture_backend: str = "auto"
    upscale_factor: float = 2.0
    overlay_opacity: float = 0.94
    min_font_size: int = 9
    max_font_size: int = 32
    timeout_seconds: int = 60
    tessdata_dir: str = ""
    custom_prompt: str = ""
    shortcut: str = DEFAULT_SHORTCUT

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        """Load configuration from JSON file, falling back to defaults."""
        target = path or DEFAULT_CONFIG_PATH
        if not target.exists():
            return cls()
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        if not isinstance(raw, dict):
            return cls()

        defaults = asdict(cls())
        filtered: dict[str, object] = {}
        for key, default_val in defaults.items():
            if key in raw and isinstance(raw[key], type(default_val)):
                filtered[key] = raw[key]
            elif key in raw and isinstance(default_val, float) and isinstance(raw[key], (int, float)):
                filtered[key] = float(raw[key])
        return cls(**filtered)

    def save(self, path: Path | None = None) -> Path:
        """Persist configuration to JSON file."""
        target = path or DEFAULT_CONFIG_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(asdict(self), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return target
