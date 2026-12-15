#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STANDALONE_BIN="${PROJECT_DIR}/dist/ScreenTranslate/screen-translate"
BIN_DIR="${HOME}/.local/bin"
mkdir -p "${BIN_DIR}"

if [[ -x "${STANDALONE_BIN}" ]]; then
    cat > "${BIN_DIR}/screen-translate" <<EOF
#!/usr/bin/env bash
exec "${STANDALONE_BIN}" "\$@"
EOF
    chmod +x "${BIN_DIR}/screen-translate"
    "${STANDALONE_BIN}" --create-launcher --autostart
    if [[ $# -ge 1 ]]; then
        "${STANDALONE_BIN}" --apply-shortcut "$1"
    else
        "${STANDALONE_BIN}" --apply-shortcut
    fi
else
    PY_BIN="/usr/bin/python3"
    if [[ -x "${PROJECT_DIR}/.build-venv/bin/python" ]]; then
        PY_BIN="${PROJECT_DIR}/.build-venv/bin/python"
    fi
    cat > "${BIN_DIR}/screen-translate" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="${PROJECT_DIR}\${PYTHONPATH:+:\${PYTHONPATH}}"
exec "${PY_BIN}" -m screen_translate "\$@"
EOF
    chmod +x "${BIN_DIR}/screen-translate"
    "${BIN_DIR}/screen-translate" --create-launcher --autostart
    if [[ $# -ge 1 ]]; then
        "${BIN_DIR}/screen-translate" --apply-shortcut "$1"
    else
        "${BIN_DIR}/screen-translate" --apply-shortcut
    fi
fi

echo ""
echo "Đã cài đặt Screen Translate!"
echo "- Lệnh chạy: ${BIN_DIR}/screen-translate"
echo "- Lệnh phím tắt: ${BIN_DIR}/screen-translate --trigger"
echo "Khởi động daemon ngay: ${BIN_DIR}/screen-translate --daemon &"
