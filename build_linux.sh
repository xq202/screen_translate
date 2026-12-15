#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${ROOT}/.build-venv"

echo "==> Fetching popular Tesseract OCR packs (eng, vie, chi_sim, chi_tra, jpn, kor, fra, deu, spa, rus)..."
/usr/bin/python3 "${ROOT}/packaging/fetch_tessdata.py"

echo "==> Fetching multilingual offline NLLB-200 translation model (CTranslate2 INT8)..."
/usr/bin/python3 "${ROOT}/packaging/fetch_local_model.py"

echo "==> Preparing isolated Python 3.12 build environment via uv..."
uv venv --python 3.12 "${VENV_DIR}" --clear
uv pip install --python "${VENV_DIR}/bin/python" PyQt6 Pillow requests ctranslate2 sentencepiece pyinstaller

echo "==> Building standalone Linux bundle..."
rm -rf "${ROOT}/build/linux" "${ROOT}/dist/ScreenTranslate" "${ROOT}/dist/screen-translate-linux-x86_64.tar.gz"
"${VENV_DIR}/bin/pyinstaller" --noconfirm --clean --workpath "${ROOT}/build/linux" "${ROOT}/packaging/screen-translate.spec"

echo "==> Archiving portable tarball..."
tar -C "${ROOT}/dist" -czf "${ROOT}/dist/screen-translate-linux-x86_64.tar.gz" ScreenTranslate

echo ""
echo "Build hoàn tất!"
echo "- Thư mục chạy trực tiếp: ${ROOT}/dist/ScreenTranslate/screen-translate"
echo "- Gói nén portable:       ${ROOT}/dist/screen-translate-linux-x86_64.tar.gz"
echo ""
echo "Cách chạy (không cần cài Python/PyQt6/Tesseract):"
echo "  ${ROOT}/dist/ScreenTranslate/screen-translate --daemon &"
echo "  ${ROOT}/dist/ScreenTranslate/screen-translate --settings"
