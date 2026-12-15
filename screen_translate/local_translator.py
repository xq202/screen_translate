"""Embedded offline multilingual translator using CTranslate2 (NLLB-200 & MarianMT)."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Sequence

from .ocr import OcrBlock

NLLB_MODEL_SUBDIR = "nllb-200-distilled-600M-ct2-int8"
MARIAN_MODEL_SUBDIR = "opus-mt-en-vi-ct2-int8"
DEFAULT_MODEL_SUBDIR = NLLB_MODEL_SUBDIR

_NLLB_REQUIRED_FILES = ("model.bin", "sentencepiece.bpe.model")
_MARIAN_REQUIRED_FILES = ("model.bin", "source.spm", "target.spm", "config.json")
_SPECIAL_TOKENS = {"</s>", "<pad>", "<s>", "<unk>"}

_FLORES_CODE_RE = re.compile(r"^[a-z]{3}_[A-Z][a-z]{3}$")
_VIETNAMESE_CHARS_RE = re.compile(
    r"[ăâđêôơưĂÂĐÊÔƠƯạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỷỹỵ"
    r"ẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỶỸỴ]"
)

FLORES_LANGUAGE_MAP: dict[str, str] = {
    "english": "eng_Latn",
    "en": "eng_Latn",
    "eng": "eng_Latn",
    "vietnamese": "vie_Latn",
    "tiếng việt": "vie_Latn",
    "vi": "vie_Latn",
    "vie": "vie_Latn",
    "chinese": "zho_Hans",
    "chinese (simplified)": "zho_Hans",
    "zh": "zho_Hans",
    "zh-cn": "zho_Hans",
    "chi_sim": "zho_Hans",
    "chinese (traditional)": "zho_Hant",
    "zh-tw": "zho_Hant",
    "chi_tra": "zho_Hant",
    "japanese": "jpn_Jpan",
    "ja": "jpn_Jpan",
    "jpn": "jpn_Jpan",
    "korean": "kor_Hang",
    "ko": "kor_Hang",
    "kor": "kor_Hang",
    "french": "fra_Latn",
    "fr": "fra_Latn",
    "fra": "fra_Latn",
    "german": "deu_Latn",
    "de": "deu_Latn",
    "deu": "deu_Latn",
    "spanish": "spa_Latn",
    "es": "spa_Latn",
    "spa": "spa_Latn",
    "russian": "rus_Cyrl",
    "ru": "rus_Cyrl",
    "rus": "rus_Cyrl",
    "thai": "tha_Thai",
    "th": "tha_Thai",
    "tha": "tha_Thai",
    "indonesian": "ind_Latn",
    "id": "ind_Latn",
    "ind": "ind_Latn",
    "portuguese": "por_Latn",
    "pt": "por_Latn",
    "por": "por_Latn",
    "italian": "ita_Latn",
    "it": "ita_Latn",
    "ita": "ita_Latn",
}

_CACHE_LOCK = threading.Lock()
_TRANSLATOR_CACHE: dict[str, "LocalTranslator"] = {}
_WIN_DLL_HANDLES: list[object] = []
_WIN_DLL_DIRS_ADDED: set[Path] = set()


def _prepare_windows_dll_dirs() -> None:
    """Register bundled Windows DLL directories (sentencepiece/numpy/ctranslate2/Qt6) and keep handles alive."""
    if sys.platform != "win32" or not hasattr(os, "add_dll_directory"):
        return

    subdirs = (
        Path("."),
        Path("sentencepiece"),
        Path("sentencepiece.libs"),
        Path("numpy.libs"),
        Path("ctranslate2"),
        Path("PyQt6") / "Qt6" / "bin",
    )
    for root in _search_roots():
        for sub in subdirs:
            cand = (root / sub) if sub != Path(".") else root
            if not cand.is_dir():
                continue
            resolved = cand.resolve()
            if resolved in _WIN_DLL_DIRS_ADDED:
                continue
            try:
                handle = os.add_dll_directory(str(cand))
            except OSError:
                continue
            _WIN_DLL_HANDLES.append(handle)
            _WIN_DLL_DIRS_ADDED.add(resolved)


class LocalTranslationError(RuntimeError):
    """Raised when the embedded offline translation model cannot be loaded or fails."""


def language_to_flores(language: str, default: str = "vie_Latn") -> str:
    """Convert a UI language name or ISO/Tesseract code into a FLORES-200 code."""
    cleaned = language.strip()
    if not cleaned:
        return default
    if _FLORES_CODE_RE.match(cleaned):
        return cleaned
    return FLORES_LANGUAGE_MAP.get(cleaned.lower(), default)


def detect_source_flores(text: str, ocr_languages: str = "") -> str:
    """Detect FLORES-200 source language code from Unicode script and OCR language hints."""
    ocr_tokens = [tok.strip().lower() for tok in ocr_languages.split("+") if tok.strip()]

    has_kana = False
    has_hangul = False
    has_han = False
    has_cyrillic = False
    has_thai = False

    for ch in text:
        code = ord(ch)
        if 0x3040 <= code <= 0x30FF or 0x31F0 <= code <= 0x31FF:
            has_kana = True
        elif 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF or 0x3130 <= code <= 0x318F:
            has_hangul = True
        elif 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
            has_han = True
        elif 0x0400 <= code <= 0x04FF:
            has_cyrillic = True
        elif 0x0E00 <= code <= 0x0E7F:
            has_thai = True

    if has_kana:
        return "jpn_Jpan"
    if has_hangul:
        return "kor_Hang"
    if has_han:
        if "chi_tra" in ocr_tokens and "chi_sim" not in ocr_tokens:
            return "zho_Hant"
        if "jpn" in ocr_tokens and not any(t.startswith("chi") for t in ocr_tokens):
            return "jpn_Jpan"
        return "zho_Hans"
    if has_cyrillic:
        return "rus_Cyrl"
    if has_thai:
        return "tha_Thai"
    if _VIETNAMESE_CHARS_RE.search(text):
        return "vie_Latn"

    for tok in ocr_tokens:
        if tok != "eng" and tok in FLORES_LANGUAGE_MAP:
            return FLORES_LANGUAGE_MAP[tok]

    return "eng_Latn"


def resolve_source_flores(
    text: str,
    source_language: str = "Auto",
    ocr_languages: str = "",
) -> str:
    """Resolve FLORES-200 source code using explicit setting or script auto-detection."""
    src = source_language.strip()
    if not src or src.lower() == "auto":
        return detect_source_flores(text, ocr_languages=ocr_languages)
    return language_to_flores(src, default="eng_Latn")


def _search_roots() -> list[Path]:
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent)
    roots.append(Path(__file__).resolve().parent.parent)
    return roots


def _is_valid_nllb_dir(path: Path) -> bool:
    return path.is_dir() and all((path / req).is_file() for req in _NLLB_REQUIRED_FILES)


def _is_valid_marian_dir(path: Path) -> bool:
    return path.is_dir() and all((path / req).is_file() for req in _MARIAN_REQUIRED_FILES)


def detect_model_architecture(model_dir: Path) -> str:
    """Return 'nllb' or 'marian' based on model directory contents."""
    return "nllb" if _is_valid_nllb_dir(model_dir) else "marian"


def find_local_model_dir(preferred: str = "") -> Path | None:
    """Locate a valid CTranslate2 model directory (prioritizing NLLB-200 over MarianMT)."""
    candidates: list[Path] = []
    if preferred.strip():
        candidates.append(Path(preferred.strip()))
    env_dir = os.environ.get("SCREEN_TRANSLATE_MODEL_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))

    for subdir in (NLLB_MODEL_SUBDIR, MARIAN_MODEL_SUBDIR):
        for root in _search_roots():
            candidates.append(root / "models" / subdir)
            candidates.append(root / subdir)

    seen: set[Path] = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        if _is_valid_nllb_dir(path) or _is_valid_marian_dir(path):
            return path
    return None


def is_local_engine_available(preferred_dir: str = "") -> tuple[bool, str]:
    """Check whether ctranslate2, sentencepiece, and a local model directory are ready."""
    _prepare_windows_dll_dirs()
    try:
        import ctranslate2  # noqa: F401
        import sentencepiece  # noqa: F401
    except ImportError as exc:
        return (
            False,
            f"Thiếu thư viện chạy offline (ctranslate2 / sentencepiece): {exc}",
        )

    model_dir = find_local_model_dir(preferred_dir)
    if model_dir is None:
        return (
            False,
            f"Chưa tìm thấy model dịch offline ({DEFAULT_MODEL_SUBDIR}). "
            "Hãy dùng bản đóng gói hoặc chạy `packaging/fetch_local_model.py`.",
        )
    return True, str(model_dir)


def _detect_prefix_tokens(model_dir: Path) -> list[str]:
    """Detect MarianMT target language prefix token (e.g. >>vie<<) from model metadata."""
    vocab_path = model_dir / "shared_vocabulary.json"
    if not vocab_path.is_file():
        return []
    try:
        vocab_raw = json.loads(vocab_path.read_text(encoding="utf-8"))
        vocab = set(vocab_raw) if isinstance(vocab_raw, list) else set()
    except (OSError, json.JSONDecodeError):
        return []

    tok_cfg_path = model_dir / "tokenizer_config.json"
    if tok_cfg_path.is_file():
        try:
            tok_cfg = json.loads(tok_cfg_path.read_text(encoding="utf-8"))
            if isinstance(tok_cfg, dict):
                tgt_lang = str(tok_cfg.get("target_lang", "")).strip()
                if tgt_lang:
                    candidate = f">>{tgt_lang}<<"
                    return [candidate] if candidate in vocab else []
        except (OSError, json.JSONDecodeError):
            pass

    if ">>vie<<" in vocab:
        return [">>vie<<"]
    return []


class LocalTranslator:
    """Thread-safe wrapper around CTranslate2 NLLB-200 or MarianMT + SentencePiece."""

    def __init__(self, model_dir: Path) -> None:
        _prepare_windows_dll_dirs()
        try:
            import ctranslate2
            import sentencepiece as spm
        except ImportError as exc:
            raise LocalTranslationError(
                f"Cần cài `ctranslate2` và `sentencepiece` để dịch offline: {exc}"
            ) from exc

        self.model_dir = model_dir
        self.architecture = detect_model_architecture(model_dir)
        threads = min(4, os.cpu_count() or 2)
        self._translator = ctranslate2.Translator(
            str(model_dir),
            device="cpu",
            compute_type="int8",
            intra_threads=threads,
        )

        if self.architecture == "nllb":
            sp_model = spm.SentencePieceProcessor(model_file=str(model_dir / "sentencepiece.bpe.model"))
            self._sp_source = sp_model
            self._sp_target = sp_model
            self._prefix_tokens: list[str] = []
        else:
            self._sp_source = spm.SentencePieceProcessor(model_file=str(model_dir / "source.spm"))
            self._sp_target = spm.SentencePieceProcessor(model_file=str(model_dir / "target.spm"))
            self._prefix_tokens = _detect_prefix_tokens(model_dir)

    def translate_texts(
        self,
        texts: Sequence[str],
        source_language: str = "Auto",
        target_language: str = "Vietnamese",
        ocr_languages: str = "",
        beam_size: int = 4,
    ) -> list[str]:
        if not texts:
            return []

        if self.architecture == "nllb":
            return self._translate_nllb(
                texts,
                source_language=source_language,
                target_language=target_language,
                ocr_languages=ocr_languages,
                beam_size=beam_size,
            )
        return self._translate_marian(texts, beam_size=beam_size)

    def _translate_nllb(
        self,
        texts: Sequence[str],
        source_language: str,
        target_language: str,
        ocr_languages: str,
        beam_size: int,
    ) -> list[str]:
        outputs = [""] * len(texts)
        tgt_code = language_to_flores(target_language, default="vie_Latn")
        non_empty_indices: list[int] = []
        batch_tokens: list[list[str]] = []
        target_prefixes: list[list[str]] = []

        for idx, raw in enumerate(texts):
            cleaned = raw.strip()
            if not cleaned:
                continue
            src_code = resolve_source_flores(
                cleaned,
                source_language=source_language,
                ocr_languages=ocr_languages,
            )
            if src_code == tgt_code:
                outputs[idx] = cleaned
                continue
            tokens = [src_code] + self._sp_source.encode(cleaned, out_type=str) + ["</s>"]
            non_empty_indices.append(idx)
            batch_tokens.append(tokens)
            target_prefixes.append([tgt_code])

        if not batch_tokens:
            return outputs

        max_len = min(512, max(64, max(len(t) for t in batch_tokens) * 4))
        results = self._translator.translate_batch(
            batch_tokens,
            target_prefix=target_prefixes,
            beam_size=beam_size,
            max_decoding_length=max_len,
            no_repeat_ngram_size=3,
            repetition_penalty=1.15,
        )
        for idx, res in zip(non_empty_indices, results):
            hyp = list(res.hypotheses[0]) if res.hypotheses else []
            if hyp and hyp[0] == tgt_code:
                hyp = hyp[1:]
            clean_tokens = [tok for tok in hyp if tok not in _SPECIAL_TOKENS]
            outputs[idx] = self._sp_target.decode(clean_tokens).strip()
        return outputs

    def _translate_marian(self, texts: Sequence[str], beam_size: int) -> list[str]:
        outputs = [""] * len(texts)
        non_empty_indices: list[int] = []
        batch_tokens: list[list[str]] = []

        for idx, raw in enumerate(texts):
            cleaned = raw.strip()
            if not cleaned:
                continue
            tokens = self._prefix_tokens + self._sp_source.encode(cleaned, out_type=str) + ["</s>"]
            non_empty_indices.append(idx)
            batch_tokens.append(tokens)

        if not batch_tokens:
            return outputs

        max_len = min(512, max(64, max(len(t) for t in batch_tokens) * 4))
        results = self._translator.translate_batch(
            batch_tokens,
            beam_size=beam_size,
            max_decoding_length=max_len,
            no_repeat_ngram_size=3,
            repetition_penalty=1.2,
        )
        for idx, res in zip(non_empty_indices, results):
            hyp = res.hypotheses[0] if res.hypotheses else []
            clean_tokens = [tok for tok in hyp if tok not in _SPECIAL_TOKENS]
            outputs[idx] = self._sp_target.decode(clean_tokens).strip()
        return outputs


def _get_translator(model_dir: Path) -> LocalTranslator:
    key = str(model_dir.resolve())
    with _CACHE_LOCK:
        cached = _TRANSLATOR_CACHE.get(key)
        if cached is not None:
            return cached
        translator = LocalTranslator(model_dir)
        _TRANSLATOR_CACHE[key] = translator
        return translator


def translate_blocks_local(
    blocks: Sequence[OcrBlock],
    model_dir: str = "",
    source_language: str = "Auto",
    target_language: str = "Vietnamese",
    ocr_languages: str = "",
) -> dict[int, str]:
    """Translate OCR blocks offline using the bundled CTranslate2 model."""
    if not blocks:
        return {}

    resolved = find_local_model_dir(model_dir)
    if resolved is None:
        raise LocalTranslationError(
            f"Không tìm thấy model dịch offline ({DEFAULT_MODEL_SUBDIR}). "
            "Hãy kiểm tra thư mục models/ hoặc chuyển sang Ollama trong Cài đặt."
        )

    translator = _get_translator(resolved)
    translated_list = translator.translate_texts(
        [b.text for b in blocks],
        source_language=source_language,
        target_language=target_language,
        ocr_languages=ocr_languages,
    )
    return {blk.id: txt for blk, txt in zip(blocks, translated_list)}
