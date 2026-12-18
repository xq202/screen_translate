"""Online translation engines (free Google Translate & OpenAI-compatible APIs)."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Sequence

import requests

from .ocr import OcrBlock


class OnlineTranslationError(RuntimeError):
    """Raised when an online translation request fails or is misconfigured."""


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_ISO_CODE_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z]{2,4})?$")

GOOGLE_LANGUAGE_MAP: dict[str, str] = {
    "auto": "auto",
    "vietnamese": "vi",
    "tiếng việt": "vi",
    "vi": "vi",
    "vie": "vi",
    "english": "en",
    "en": "en",
    "eng": "en",
    "chinese": "zh-CN",
    "chinese (simplified)": "zh-CN",
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "zh-hans": "zh-CN",
    "chi_sim": "zh-CN",
    "chinese (traditional)": "zh-TW",
    "zh-tw": "zh-TW",
    "zh-hant": "zh-TW",
    "chi_tra": "zh-TW",
    "japanese": "ja",
    "ja": "ja",
    "jpn": "ja",
    "korean": "ko",
    "ko": "ko",
    "kor": "ko",
    "french": "fr",
    "fr": "fr",
    "fra": "fr",
    "german": "de",
    "de": "de",
    "deu": "de",
    "spanish": "es",
    "es": "es",
    "spa": "es",
    "russian": "ru",
    "ru": "ru",
    "rus": "ru",
    "thai": "th",
    "th": "th",
    "tha": "th",
    "indonesian": "id",
    "id": "id",
    "ind": "id",
    "portuguese": "pt",
    "pt": "pt",
    "por": "pt",
    "italian": "it",
    "it": "it",
    "ita": "it",
}


def strip_think_tags(text: str) -> str:
    """Remove model reasoning blocks such as <think>...</think>."""
    return _THINK_RE.sub("", text).strip()


def extract_json_object(text: str) -> dict[str, str] | None:
    """Best-effort extraction of a JSON dictionary from LLM output."""
    cleaned = strip_think_tags(text)
    fence_match = _CODE_FENCE_RE.search(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None

    candidate = cleaned[start : end + 1]
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None

    result: dict[str, str] = {}
    for k, v in parsed.items():
        if v is not None:
            result[str(k)] = str(v).strip()
    return result


def language_to_google_code(language: str, is_source: bool = False) -> str:
    """Convert UI language name or OCR/ISO code into a Google Translate language code."""
    cleaned = (language or "").strip()
    if not cleaned:
        return "auto" if is_source else "vi"
    mapped = GOOGLE_LANGUAGE_MAP.get(cleaned.lower())
    if mapped:
        if not is_source and mapped == "auto":
            return "vi"
        return mapped
    if _ISO_CODE_RE.match(cleaned):
        return cleaned
    return "auto" if is_source else "vi"


def _translate_google_single(
    text: str,
    source_code: str,
    target_code: str,
    session: requests.Session,
    timeout: float = 20.0,
) -> str:
    if not text.strip():
        return ""
    try:
        resp = session.post(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": source_code, "tl": target_code, "dt": "t"},
            data={"q": text},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=min(float(timeout), 20.0),
        )
    except requests.RequestException as exc:
        raise OnlineTranslationError(
            f"Không kết nối được Google Translate ({exc})."
        ) from exc

    if resp.status_code == 429:
        raise OnlineTranslationError(
            "Google Translate đang giới hạn tần suất (HTTP 429). Vui lòng thử lại sau ít giây."
        )
    if resp.status_code != 200:
        raise OnlineTranslationError(
            f"Google Translate trả lỗi HTTP {resp.status_code}: {resp.text[:160]}"
        )

    try:
        payload = resp.json()
    except ValueError as exc:
        raise OnlineTranslationError("Phản hồi Google Translate không đúng định dạng JSON.") from exc

    if not isinstance(payload, list) or not payload or not isinstance(payload[0], list):
        raise OnlineTranslationError("Phản hồi Google Translate thiếu nội dung dịch.")

    parts = [
        str(seg[0])
        for seg in payload[0]
        if isinstance(seg, list) and seg and seg[0]
    ]
    return "".join(parts).strip()


def translate_blocks_google(
    blocks: Sequence[OcrBlock],
    source_language: str = "Auto",
    target_language: str = "Vietnamese",
    timeout: float = 30.0,
) -> dict[int, str]:
    """Translate OCR blocks via Google Translate while preserving per-block positions."""
    if not blocks:
        return {}

    sl = language_to_google_code(source_language, is_source=True)
    tl = language_to_google_code(target_language, is_source=False)

    with requests.Session() as session:
        if len(blocks) == 1:
            blk = blocks[0]
            return {blk.id: _translate_google_single(blk.text, sl, tl, session, timeout)}

        workers = min(4, len(blocks))
        results: dict[int, str] = {}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                blk.id: pool.submit(_translate_google_single, blk.text, sl, tl, session, timeout)
                for blk in blocks
            }
            for blk in blocks:
                results[blk.id] = futures[blk.id].result()
        return results


def _normalize_openai_endpoint(api_url: str) -> str:
    base = (api_url or "").strip().rstrip("/") or "https://api.openai.com/v1"
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def _openai_chat_completion(
    endpoint: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    timeout: float,
    json_mode: bool = False,
) -> str:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload: dict[str, object] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.1,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    try:
        resp = requests.post(endpoint, headers=headers, json=payload, timeout=timeout)
    except requests.RequestException as exc:
        raise OnlineTranslationError(f"Lỗi kết nối API dịch Online: {exc}") from exc

    if resp.status_code == 400 and json_mode:
        # Some OpenAI-compatible proxies do not support response_format=json_object.
        payload.pop("response_format", None)
        try:
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=timeout)
        except requests.RequestException as exc:
            raise OnlineTranslationError(f"Lỗi kết nối API dịch Online: {exc}") from exc

    if resp.status_code == 401:
        raise OnlineTranslationError("API Key không hợp lệ hoặc đã hết hạn (HTTP 401).")
    if resp.status_code == 429:
        raise OnlineTranslationError("API dịch Online đã vượt giới hạn tốc độ/quota (HTTP 429).")
    if resp.status_code >= 400:
        raise OnlineTranslationError(
            f"API dịch Online trả lỗi HTTP {resp.status_code}: {resp.text[:200]}"
        )

    try:
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise OnlineTranslationError("Phản hồi từ API dịch Online không hợp lệ.") from exc
    return strip_think_tags(str(content or ""))


def _translate_openai_single(
    text: str,
    target_language: str,
    endpoint: str,
    api_key: str,
    model: str,
    source_language: str,
    custom_prompt: str,
    timeout: float,
) -> str:
    if not text.strip():
        return ""
    src = source_language.strip()
    src_clause = (
        f"from {src} "
        if src and src.lower() != "auto"
        else ""
    )
    extra = f" {custom_prompt.strip()}" if custom_prompt.strip() else ""
    system_prompt = (
        f"You are an accurate UI and document translator. "
        f"Translate every natural-language segment {src_clause}into {target_language}. "
        f"Output ONLY the translated text without quotes, notes, or markdown."
        + extra
    )
    user_prompt = (
        f"Translate the following text {src_clause}into {target_language} "
        f"(return ONLY the {target_language} translation):\n\n{text}"
    )
    out = _openai_chat_completion(
        endpoint=endpoint,
        api_key=api_key,
        model=model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        timeout=timeout,
        json_mode=False,
    )
    return out.strip()


def translate_blocks_openai_compat(
    blocks: Sequence[OcrBlock],
    target_language: str,
    api_url: str,
    api_key: str,
    model: str,
    source_language: str = "Auto",
    custom_prompt: str = "",
    timeout: float = 60.0,
) -> dict[int, str]:
    """Translate OCR blocks using an OpenAI-compatible /chat/completions API."""
    if not blocks:
        return {}
    clean_key = (api_key or "").strip()
    clean_model = (model or "").strip()
    if not clean_key:
        raise OnlineTranslationError(
            "Chưa nhập API Key cho chế độ OpenAI-compatible API trong Cài đặt."
        )
    if not clean_model:
        raise OnlineTranslationError(
            "Chưa nhập tên model cho chế độ OpenAI-compatible API trong Cài đặt."
        )

    endpoint = _normalize_openai_endpoint(api_url)
    if len(blocks) == 1:
        blk = blocks[0]
        return {
            blk.id: _translate_openai_single(
                blk.text,
                target_language=target_language,
                endpoint=endpoint,
                api_key=clean_key,
                model=clean_model,
                source_language=source_language,
                custom_prompt=custom_prompt,
                timeout=timeout,
            )
        }

    src = source_language.strip()
    src_clause = f"from {src} " if src and src.lower() != "auto" else ""
    extra = f" {custom_prompt.strip()}" if custom_prompt.strip() else ""
    payload_map = {str(b.id): b.text for b in blocks}
    system_prompt = (
        f"You are a precise screen-text translator. Translate every value in the JSON object "
        f"{src_clause}into {target_language}. Do NOT leave values untranslated. "
        f"Return ONLY a valid JSON object with identical keys and concise {target_language} translations."
        + extra
    )
    user_prompt = (
        f"Translate every JSON value {src_clause}into {target_language} and return ONLY the JSON object:\n\n"
        + json.dumps(payload_map, ensure_ascii=False)
    )

    translations: dict[int, str] = {}
    try:
        raw = _openai_chat_completion(
            endpoint=endpoint,
            api_key=clean_key,
            model=clean_model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout=timeout,
            json_mode=True,
        )
        parsed = extract_json_object(raw)
        if parsed:
            for b in blocks:
                val = parsed.get(str(b.id))
                if val:
                    translations[b.id] = val
    except OnlineTranslationError:
        if len(blocks) <= 1:
            raise

    for b in blocks:
        if b.id not in translations:
            translations[b.id] = _translate_openai_single(
                b.text,
                target_language=target_language,
                endpoint=endpoint,
                api_key=clean_key,
                model=clean_model,
                source_language=source_language,
                custom_prompt=custom_prompt,
                timeout=timeout,
            )
    return translations


def translate_blocks_online(
    blocks: Sequence[OcrBlock],
    provider: str = "google",
    source_language: str = "Auto",
    target_language: str = "Vietnamese",
    api_url: str = "https://api.openai.com/v1",
    api_key: str = "",
    model: str = "gpt-4o-mini",
    custom_prompt: str = "",
    timeout: float = 30.0,
) -> dict[int, str]:
    """Translate OCR text blocks using the configured online provider."""
    if not blocks:
        return {}
    chosen = (provider or "google").strip().lower()
    if chosen in ("openai", "openai_compat", "api"):
        return translate_blocks_openai_compat(
            blocks,
            target_language=target_language,
            api_url=api_url,
            api_key=api_key,
            model=model,
            source_language=source_language,
            custom_prompt=custom_prompt,
            timeout=timeout,
        )
    return translate_blocks_google(
        blocks,
        source_language=source_language,
        target_language=target_language,
        timeout=timeout,
    )
