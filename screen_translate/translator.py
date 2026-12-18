"""Ollama HTTP translation client."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Sequence

import requests

from .local_translator import translate_blocks_local
from .ocr import OcrBlock
from .online_translator import extract_json_object, strip_think_tags, translate_blocks_online

if TYPE_CHECKING:
    from .config import AppConfig


class TranslationError(RuntimeError):
    """Raised when Ollama is unreachable or fails to translate."""


def list_models(base_url: str = "http://localhost:11434", timeout: float = 5.0) -> list[str]:
    """Fetch installed Ollama model names from /api/tags."""
    url = base_url.rstrip("/") + "/api/tags"
    try:
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as exc:
        raise TranslationError(
            f"Cannot connect to Ollama at {base_url}. Is `ollama serve` running? ({exc})"
        ) from exc
    except ValueError as exc:
        raise TranslationError(f"Invalid response from Ollama /api/tags: {exc}") from exc

    models: list[str] = []
    for item in data.get("models", []):
        name = item.get("name")
        if isinstance(name, str) and name:
            models.append(name)
    return models


_LANGUAGE_CODES: dict[str, str] = {
    "english": "en",
    "vietnamese": "vi",
    "tiếng việt": "vi",
    "japanese": "ja",
    "chinese": "zh",
    "chinese (simplified)": "zh",
    "chinese (traditional)": "zh-Hant",
    "korean": "ko",
    "french": "fr",
    "german": "de",
    "spanish": "es",
}


def _detect_mt_family(model: str) -> str:
    lower = model.lower()
    if "hy-mt" in lower or "hunyuan" in lower:
        return "hy-mt"
    if "translategemma" in lower:
        return "translategemma"
    return ""


def _lang_code(language: str) -> str:
    return _LANGUAGE_CODES.get(language.strip().lower(), "")


def resolve_model(
    base_url: str = "http://localhost:11434",
    preferred_model: str = "",
    timeout: float = 5.0,
) -> str:
    """Return preferred_model or pick a suitable installed model from Ollama."""
    if preferred_model.strip():
        return preferred_model.strip()

    models = list_models(base_url=base_url, timeout=timeout)
    if not models:
        raise TranslationError(
            "No Ollama models installed. Run e.g. `ollama pull demonbyron/HY-MT1.5-1.8B` first."
        )

    chat_models = [m for m in models if "embed" not in m.lower()]
    pool = chat_models if chat_models else models
    # Prefer dedicated translation-only models when installed.
    mt_models = [m for m in pool if _detect_mt_family(m)]
    return mt_models[0] if mt_models else pool[0]


_HY_MT_STOP_TOKENS = (
    "<｜hy_place▁holder▁no▁2｜>",
    "<｜hy_end▁of▁sentence｜>",
    "<｜hy_User｜>",
)


def _post_ollama(url: str, payload: dict[str, object], timeout: float) -> dict:
    try:
        resp = requests.post(url, json=payload, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as exc:
        raise TranslationError(f"Ollama request failed: {exc}") from exc
    except ValueError as exc:
        raise TranslationError(f"Invalid JSON from Ollama: {exc}") from exc

    if isinstance(data, dict) and data.get("error"):
        raise TranslationError(f"Ollama error: {data['error']}")
    return data if isinstance(data, dict) else {}


def _chat_completion(
    base_url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    timeout: float = 60.0,
    json_mode: bool = False,
    options: dict[str, object] | None = None,
) -> str:
    url = base_url.rstrip("/") + "/api/chat"
    messages: list[dict[str, str]] = []
    if system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": user_prompt})

    payload: dict[str, object] = {
        "model": model,
        "stream": False,
        "messages": messages,
        "options": options if options is not None else {"temperature": 0.1},
    }
    if json_mode:
        payload["format"] = "json"

    data = _post_ollama(url, payload, timeout)
    message = data.get("message")
    content = message.get("content", "") if isinstance(message, dict) else ""
    if not isinstance(content, str) or not content.strip():
        raise TranslationError("Ollama returned an empty translation.")
    return strip_think_tags(content)


def _raw_generate(
    base_url: str,
    model: str,
    prompt: str,
    timeout: float = 60.0,
    options: dict[str, object] | None = None,
) -> str:
    """Invoke Ollama /api/generate with raw=True to bypass broken GGUF chat templates."""
    url = base_url.rstrip("/") + "/api/generate"
    payload: dict[str, object] = {
        "model": model,
        "prompt": prompt,
        "raw": True,
        "stream": False,
        "options": options if options is not None else {"temperature": 0.1},
    }
    data = _post_ollama(url, payload, timeout)
    content = data.get("response", "")
    if not isinstance(content, str) or not content.strip():
        raise TranslationError("Ollama returned an empty translation.")
    cleaned = strip_think_tags(content)
    for tok in (*_HY_MT_STOP_TOKENS, "<｜hy_begin▁of▁sentence｜>", "<｜hy_Assistant｜>"):
        if tok in cleaned:
            cleaned = cleaned.split(tok, 1)[0]
    cleaned = cleaned.strip()
    if not cleaned:
        raise TranslationError("Ollama returned an empty translation.")
    return cleaned


def _source_clause(source_language: str) -> str:
    src = source_language.strip()
    if src and src.lower() != "auto":
        return f"from {src} "
    return ""


def _needs_retry_untranslated(
    source_text: str,
    translated_text: str,
    source_language: str,
    target_language: str,
) -> bool:
    if source_language.strip().lower() == target_language.strip().lower():
        return False
    src_norm = " ".join(source_text.split()).strip().lower()
    out_norm = " ".join(translated_text.split()).strip().lower()
    if not src_norm or src_norm != out_norm:
        return False
    # Ignore pure numbers/symbols/URLs
    if not any(ch.isalpha() for ch in source_text):
        return False
    if src_norm.startswith(("http://", "https://", "www.")):
        return False
    return True


def _clean_single_output(out: str, source_text: str) -> str:
    cleaned = out.strip()
    if (
        len(cleaned) >= 2
        and cleaned[0] == cleaned[-1]
        and cleaned[0] in ('"', "'")
        and not source_text.startswith(cleaned[0])
    ):
        cleaned = cleaned[1:-1].strip()
    return cleaned


_ZH_TARGET_NAMES: dict[str, str] = {
    "vietnamese": "越南语",
    "tiếng việt": "越南语",
    "english": "英语",
    "chinese": "中文",
    "chinese (simplified)": "中文",
    "chinese (traditional)": "繁体中文",
    "japanese": "日语",
    "korean": "韩语",
    "french": "法语",
    "german": "德语",
    "spanish": "西班牙语",
    "russian": "俄语",
    "thai": "泰语",
    "indonesian": "印尼语",
    "portuguese": "葡萄牙语",
    "italian": "意大利语",
}


def _build_dedicated_mt_prompt(
    mt_family: str,
    text: str,
    source_language: str,
    target_language: str,
) -> tuple[str, dict[str, object]]:
    """Build native prompt & inference options for specialized MT-only models."""
    tgt = target_language.strip() or "Vietnamese"
    src = source_language.strip()

    if mt_family == "hy-mt":
        zh_tgt = _ZH_TARGET_NAMES.get(tgt.lower())
        if ("chinese" in src.lower() or "chinese" in tgt.lower()) and zh_tgt:
            prompt = (
                f"将以下文本翻译为{zh_tgt}，注意只需要输出翻译后的结果，不要额外解释：\n\n{text}"
            )
        else:
            prompt = (
                f"Translate the following segment into {tgt}, without additional explanation.\n\n{text}"
            )
        return prompt, {"temperature": 0.3, "top_p": 0.6, "top_k": 20, "repeat_penalty": 1.05}

    # TranslateGemma structured instruction template
    src_label = src if src and src.lower() != "auto" else "the source language"
    src_code = _lang_code(src)
    tgt_code = _lang_code(tgt)
    src_part = f"{src_label} ({src_code})" if src_code else src_label
    tgt_part = f"{tgt} ({tgt_code})" if tgt_code else tgt
    prompt = (
        f"You are a professional {src_part} to {tgt_part} translator. "
        "Your goal is to accurately convey the meaning of the source text while maintaining "
        "the original tone, style, and nuances.\n\n"
        f"Translate the following source text into {tgt}:\n\nSource Text:\n{text}"
    )
    return prompt, {"temperature": 0.1}


def _translate_single(
    text: str,
    target_language: str,
    base_url: str,
    model: str,
    source_language: str = "English",
    custom_prompt: str = "",
    timeout: float = 60.0,
) -> str:
    mt_family = _detect_mt_family(model)
    if mt_family:
        mt_prompt, mt_opts = _build_dedicated_mt_prompt(
            mt_family, text, source_language, target_language
        )
        if mt_family == "hy-mt":
            raw_prompt = f"<｜hy_begin▁of▁sentence｜><｜hy_User｜>{mt_prompt}<｜hy_Assistant｜>"
            merged_opts = dict(mt_opts)
            merged_opts["stop"] = list(_HY_MT_STOP_TOKENS)
            return _clean_single_output(
                _raw_generate(
                    base_url=base_url,
                    model=model,
                    prompt=raw_prompt,
                    timeout=timeout,
                    options=merged_opts,
                ),
                text,
            )
        return _clean_single_output(
            _chat_completion(
                base_url=base_url,
                model=model,
                system_prompt="",
                user_prompt=mt_prompt,
                timeout=timeout,
                json_mode=False,
                options=mt_opts,
            ),
            text,
        )

    extra = f" Additional instructions: {custom_prompt.strip()}" if custom_prompt.strip() else ""
    src_clause = _source_clause(source_language)
    src_prefix = f"{source_language.strip()} " if src_clause else ""
    system_prompt = (
        f"You are a precise screen-text translator. Always translate {src_clause}into {target_language}. "
        f"Every word of natural language MUST be translated into {target_language}. "
        "Do NOT repeat the original text. Output ONLY the translated text without quotes, notes, or markdown."
        + extra
    )
    user_prompt = (
        f"Translate the following {src_prefix}text into {target_language} "
        f"(return ONLY the {target_language} translation):\n\n{text}"
    )
    out = _clean_single_output(
        _chat_completion(
            base_url=base_url,
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout=timeout,
            json_mode=False,
        ),
        text,
    )

    if _needs_retry_untranslated(text, out, source_language, target_language):
        if target_language.strip().lower() in ("vietnamese", "tiếng việt"):
            retry_user = (
                "Hãy dịch chính xác đoạn văn sau sang tiếng Việt. "
                f"Chỉ trả về kết quả tiếng Việt, tuyệt đối không giữ nguyên tiếng Anh:\n\n{text}"
            )
        else:
            retry_user = (
                f"Translate this text into {target_language}. "
                f"Do not repeat the original {src_prefix}words:\n\n{text}"
            )
        retried = _clean_single_output(
            _chat_completion(
                base_url=base_url,
                model=model,
                system_prompt=system_prompt,
                user_prompt=retry_user,
                timeout=timeout,
                json_mode=False,
            ),
            text,
        )
        if retried:
            out = retried

    return out


def translate_blocks(
    blocks: Sequence[OcrBlock],
    target_language: str,
    base_url: str = "http://localhost:11434",
    model: str = "",
    source_language: str = "English",
    custom_prompt: str = "",
    timeout: float = 60.0,
) -> dict[int, str]:
    """Translate OCR text blocks via Ollama and return mapping {block.id: translated_text}."""
    if not blocks:
        return {}

    chosen_model = resolve_model(base_url=base_url, preferred_model=model, timeout=min(timeout, 10.0))

    # Dedicated MT models are trained on direct text segments rather than JSON wrappers.
    if len(blocks) == 1 or _detect_mt_family(chosen_model):
        return {
            b.id: _translate_single(
                b.text,
                target_language=target_language,
                base_url=base_url,
                model=chosen_model,
                source_language=source_language,
                custom_prompt=custom_prompt,
                timeout=timeout,
            )
            for b in blocks
        }

    payload_map = {str(b.id): b.text for b in blocks}
    extra = f" {custom_prompt.strip()}" if custom_prompt.strip() else ""
    src_clause = _source_clause(source_language)
    system_prompt = (
        f"You are a precise screen-text translator. Translate every value in the input JSON object "
        f"{src_clause}into {target_language}. Do NOT leave values in the original language. "
        f"Return ONLY a valid JSON object with the exact same keys and concise {target_language} translations."
        + extra
    )
    user_prompt = (
        f"Translate every JSON value {src_clause}into {target_language} and return ONLY the JSON object:\n\n"
        + json.dumps(payload_map, ensure_ascii=False)
    )

    translations: dict[int, str] = {}
    try:
        raw = _chat_completion(
            base_url=base_url,
            model=chosen_model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout=timeout,
            json_mode=True,
        )
        parsed = extract_json_object(raw)
        if parsed:
            for b in blocks:
                val = parsed.get(str(b.id))
                if val and not _needs_retry_untranslated(b.text, val, source_language, target_language):
                    translations[b.id] = val
    except TranslationError:
        if len(blocks) <= 1:
            raise

    # Fill in any missing or untranslated blocks via direct single-block translation.
    for b in blocks:
        if b.id not in translations:
            translations[b.id] = _translate_single(
                b.text,
                target_language=target_language,
                base_url=base_url,
                model=chosen_model,
                source_language=source_language,
                custom_prompt=custom_prompt,
                timeout=timeout,
            )

    return translations


def translate_blocks_for_config(
    blocks: Sequence[OcrBlock],
    config: "AppConfig",
) -> dict[int, str]:
    """Dispatch OCR block translation to the configured engine ('online', 'local', or 'ollama')."""
    if config.translation_engine == "online":
        return translate_blocks_online(
            blocks,
            provider=config.online_provider,
            source_language=config.source_language,
            target_language=config.target_language,
            api_url=config.online_api_url,
            api_key=config.online_api_key,
            model=config.online_model,
            custom_prompt=config.custom_prompt,
            timeout=float(config.timeout_seconds),
        )
    if config.translation_engine == "local":
        return translate_blocks_local(
            blocks,
            model_dir=config.local_model_dir,
            source_language=config.source_language,
            target_language=config.target_language,
            ocr_languages=config.ocr_languages,
        )
    return translate_blocks(
        blocks,
        target_language=config.target_language,
        base_url=config.ollama_url,
        model=config.ollama_model,
        source_language=config.source_language,
        custom_prompt=config.custom_prompt,
        timeout=float(config.timeout_seconds),
    )
