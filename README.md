# Screen Translate (Offline + Ollama)

Ứng dụng chụp vùng màn hình cho **Linux (Fedora KDE Wayland / GNOME / X11)** và **Windows 10/11**, nhận dạng chữ đa ngôn ngữ bằng **Tesseract OCR** (đóng gói sẵn 10 ngôn ngữ phổ biến: Anh, Việt, Trung Giản/Phồn thể, Nhật, Hàn, Pháp, Đức, Tây Ban Nha, Nga), dịch **100% offline không cần mạng/Ollama** bằng model **CTranslate2 (`nllb-200-distilled-600M-ct2-int8`)** đóng gói sẵn (hoặc tùy chọn dịch qua **Ollama** local), và hiển thị bản dịch **đè trực tiếp lên đúng vị trí text gốc trên màn hình**.

## Tính năng

- **Dịch đa ngôn ngữ 100% Offline (mặc định)**: Tích hợp sẵn model dịch `NLLB-200 distilled 600M` INT8 trên CTranslate2 (200 ngôn ngữ, tự nhận diện chữ Anh/Trung/Nhật/Hàn/Nga/Việt...), không cần cài Ollama hay kết nối mạng.
- **Dịch Online chất lượng cao**: Hỗ trợ **Google Translate** (miễn phí, không cần API key) hoặc **OpenAI-compatible API** (OpenAI, Gemini, DeepSeek, OpenRouter...), chuyển nhanh ngay trong menu khay hệ thống hoặc **Cài đặt**.
- **Hỗ trợ Ollama cục bộ**: Tùy chọn kết nối server Ollama local (ví dụ `HY-MT1.5-1.8B`, `TranslateGemma`, `Qwen2.5`).
- **OCR đa ngôn ngữ đóng gói sẵn**: Đóng gói sẵn 10 bộ `tessdata_fast`: `eng`, `vie`, `chi_sim`, `chi_tra`, `jpn`, `kor`, `fra`, `deu`, `spa`, `rus` (kèm preset hỗn hợp như `chi_sim+eng`, `jpn+eng`, `kor+eng`).
- **Chụp vùng linh hoạt**: Đóng băng màn hình khi kéo chọn vùng, hỗ trợ HiDPI / Fractional Scaling và đa màn hình (`spectacle` trên KDE, `grim` trên wlroots, `gnome-screenshot` trên GNOME, `ImageGrab` trên Windows).
- **OCR tại chỗ theo đoạn văn**: Dùng `libtesseract.so` / `tesseract.exe` (đóng gói sẵn trong bản standalone), tự nhóm từ/dòng thành từng đoạn kèm tọa độ chính xác.
- **Hiển thị đè đúng vị trí text**: Tự động lấy mẫu màu nền/chữ xung quanh từng đoạn để nền bản dịch hòa hợp với màn hình, tự co giãn cỡ chữ vừa khung, kèm thanh công cụ nổi:
  - **Copy**: Sao chép toàn bộ bản dịch (hoặc click từng đoạn để copy riêng).
  - **Gốc / Dịch**: Chuyển nhanh giữa văn bản gốc và bản dịch (hover chuột lên đoạn dịch cũng hiện tooltip bản gốc).
  - **Ghim**: Bật chế độ click xuyên qua vùng trống (`setMask`) để vừa đọc bản dịch vừa thao tác cửa sổ bên dưới.
  - **Esc / Click ngoài**: Đóng overlay nhanh.

## Yêu cầu hệ thống (Fedora)

Các gói chính trên Fedora:

```bash
sudo dnf install python3-pyqt6 python3-pillow python3-requests tesseract-libs tesseract-langpack-eng
```

Cài thêm ngôn ngữ OCR khác nếu cần (ví dụ tiếng Nhật, Trung, Hàn, Việt):

```bash
sudo dnf install tesseract-langpack-jpn tesseract-langpack-vie tesseract-langpack-chi_sim tesseract-langpack-kor
```

Đảm bảo Ollama đang chạy và đã có ít nhất 1 model (ví dụ `ollama serve` và `ollama pull qwen2.5:7b`).

## Cài đặt & Gán phím tắt

Chạy script cài đặt (mặc định gán phím tắt `Meta+Shift+T` trên KDE):

```bash
chmod +x install.sh
./install.sh
```

Hoặc chỉ định phím tắt khác:

```bash
./install.sh "Alt+Shift+T"
```

### Khởi động & sử dụng

- Chạy nền với biểu tượng System Tray:
  ```bash
  screen-translate --daemon &
  ```
- Kích hoạt chụp & dịch ngay (đây là lệnh gắn vào phím tắt):
  ```bash
  screen-translate --trigger
  ```
- Chạy một lần không cần tray:
  ```bash
  screen-translate --once
  ```
- Mở cài đặt (gồm tab **Dịch & OCR** và tab **Phím tắt & Icon** để ghi phím tắt toàn cục, kiểm tra xung đột, tạo icon Menu/Desktop và bật Autostart):
  ```bash
  screen-translate --settings
  ```
- Tạo nhanh icon SVG và file khởi chạy trên Menu ứng dụng & Desktop:
  ```bash
  screen-translate --create-launcher
  ```

File cấu hình được lưu tại `~/.config/screen-translate/config.json` (trên Windows: `%APPDATA%\screen-translate\config.json`).

## Build bản độc lập (không cần cài môi trường)

### Linux (Fedora / Ubuntu / Arch)
```bash
./build_linux.sh
```
Kết quả nằm tại `dist/ScreenTranslate/screen-translate` và gói nén `dist/screen-translate-linux-x86_64.tar.gz` (đã đóng gói sẵn Python, PyQt6, `libtesseract`, `tessdata`). Chạy trực tiếp:
```bash
./dist/ScreenTranslate/screen-translate --daemon &
```

### Windows (Windows 10/11)
Hỗ trợ sẵn chụp màn hình Win32 (`ImageGrab`), phím tắt toàn cục Win32 (`RegisterHotKey`, mặc định `Alt+Shift+T`), và tạo shortcut Start Menu / Desktop / Autostart.

- **Build trực tiếp trên máy Windows**:
  - **Cách dễ nhất**: Nhấp đúp file [build_windows.bat](build_windows.bat) (cửa sổ sẽ tự dừng cuối quá trình và lưu toàn bộ log vào `build_windows.log`).
  - **Hoặc chạy từ PowerShell**:
    ```powershell
    .\build_windows.ps1
    ```
  Build sẽ tạo venv/tạm trên ổ Windows nội bộ để tránh lỗi khóa file/symlink, sau đó xuất ra `dist\windows\ScreenTranslate\ScreenTranslate.exe` và `dist\screen-translate-windows-x86_64.zip` (tự đóng gói kèm Tesseract OCR + model dịch offline NLLB-200). *(Lưu ý: luôn chạy `ScreenTranslate.exe` trong thư mục `dist\windows\ScreenTranslate\`, không chạy file trung gian trong `build\`)*.
- **Hoặc build tự động trên GitHub Actions**: Workflow [.github/workflows/build.yml](.github/workflows/build.yml) build đồng thời cả bản Linux `.tar.gz` và Windows `.zip` khi push tag `v*` hoặc bấm *Run workflow*.
