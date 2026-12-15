"""PyInstaller entrypoint for Screen Translate standalone builds."""

from screen_translate.app import main

if __name__ == "__main__":
    raise SystemExit(main())
