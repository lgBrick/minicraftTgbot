#!/usr/bin/env python3
"""
Собирает готовый ZIP-архив для загрузки в Yandex Cloud Function (точка входа: index.handler).

В архив попадают только stdlib-модули (без сторонних зависимостей):
- index.py (из yandex_cloud/index.py)
- index.html (public/miniapp/index.html с встроенными styles.css и app.js)
- bot/__init__.py
- bot/keys.py
- bot/services/__init__.py
- bot/services/admin_core.py

Запуск:
    python3 scripts/build_yc.py
"""

import pathlib
import zipfile

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
MINIAPP_DIR = ROOT_DIR / "public" / "miniapp"
DIST_DIR = ROOT_DIR / "dist"
OUTPUT_ZIP = DIST_DIR / "yandex_cloud_miniapp.zip"

FILES_TO_COPY = [
    (ROOT_DIR / "yandex_cloud" / "index.py", "index.py"),
    (ROOT_DIR / "bot" / "__init__.py", "bot/__init__.py"),
    (ROOT_DIR / "bot" / "keys.py", "bot/keys.py"),
    (ROOT_DIR / "bot" / "services" / "__init__.py", "bot/services/__init__.py"),
    (ROOT_DIR / "bot" / "services" / "admin_core.py", "bot/services/admin_core.py"),
]

CSS_LINK_TAG = '<link rel="stylesheet" href="/miniapp/styles.css" />'
JS_SCRIPT_TAG = '<script src="/miniapp/app.js"></script>'


def build_single_file_html():
    html_text = (MINIAPP_DIR / "index.html").read_text(encoding="utf-8")
    css_text = (MINIAPP_DIR / "styles.css").read_text(encoding="utf-8").strip()
    js_text = (MINIAPP_DIR / "app.js").read_text(encoding="utf-8").strip()

    if CSS_LINK_TAG not in html_text:
        raise RuntimeError(f"Не найден тег {CSS_LINK_TAG!r} в public/miniapp/index.html")
    if JS_SCRIPT_TAG not in html_text:
        raise RuntimeError(f"Не найден тег {JS_SCRIPT_TAG!r} в public/miniapp/index.html")

    compiled = html_text.replace(CSS_LINK_TAG, f"<style>\n{css_text}\n  </style>", 1)
    compiled = compiled.replace(JS_SCRIPT_TAG, f"<script>\n{js_text}\n  </script>", 1)
    return compiled


def build_zip(output_path=OUTPUT_ZIP):
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    compiled_html = build_single_file_html()

    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for src, arcname in FILES_TO_COPY:
            if not src.exists():
                raise FileNotFoundError(f"Отсутствует файл для сборки: {src}")
            zf.write(src, arcname)
        zf.writestr("index.html", compiled_html.encode("utf-8"))

    size_kb = output_path.stat().st_size / 1024
    print(f"Готово: {output_path} ({size_kb:.1f} КБ)")
    with zipfile.ZipFile(output_path, "r") as zf:
        for name in zf.namelist():
            print(f"  - {name}")


if __name__ == "__main__":
    build_zip()
