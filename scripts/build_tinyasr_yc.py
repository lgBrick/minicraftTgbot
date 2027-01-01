#!/usr/bin/env python3
"""
Собирает готовый ZIP-архив для загрузки в Yandex Cloud Function (через Object Storage).
Точка входа функции: index.handler (среда выполнения: Python 3.12).

В архив попадают:
- index.py (из tinyasr_cloud/index.py)
- бинарные Linux x86_64 пакеты (tinyasr, av, platformdirs) под Python 3.12
- models/en-ru-uk.tzf.gz (~31.9 МБ)
- models/silero_vad.onnx.gz (~1.9 МБ)

Запуск:
    python3 scripts/build_tinyasr_yc.py
"""

import pathlib
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "tinyasr_cloud"
MODELS_CACHE_DIR = SRC_DIR / "models"
DIST_DIR = ROOT_DIR / "dist"
OUTPUT_ZIP = DIST_DIR / "tinyasr_yc.zip"

YC_ZIP_LIMIT_MB = 128
YC_UNZIPPED_LIMIT_MB = 680

HF_BASE = "https://huggingface.co/TelegramMessenger/TinyASR/resolve/main/models"
MODELS = [
    ("en-ru-uk.tzf.gz", f"{HF_BASE}/en-ru-uk.tzf.gz"),
    ("silero_vad.onnx.gz", f"{HF_BASE}/silero_vad.onnx.gz"),
]

# Пинним точные совместимые версии, проверенные под manylinux_2_28_x86_64 / Python 3.12+
PACKAGES = [
    "tinyasr==0.3.0",
    "av<20,>=19.0.2",
    "platformdirs<5,>=4",
]


def _build_ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return None


def download_models():
    MODELS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    ssl_ctx = _build_ssl_context()
    curl_bin = shutil.which("curl")

    for filename, url in MODELS:
        dest = MODELS_CACHE_DIR / filename
        if dest.exists() and dest.stat().st_size > 100_000:
            print(f"[cache] {filename} ({dest.stat().st_size / 1048576:.2f} МБ)")
            continue
        print(f"[download] {url} ...")
        if ssl_ctx is not None:
            req = urllib.request.Request(url, headers={"User-Agent": "tinyasr-yc-builder"})
            with urllib.request.urlopen(req, timeout=180, context=ssl_ctx) as resp, open(dest, "wb") as f:
                shutil.copyfileobj(resp, f)
        elif curl_bin:
            # На macOS системный python.org часто не видит CA-сертификаты, а curl использует системное хранилище
            subprocess.run([curl_bin, "-fSL", "--retry", "2", "-o", str(dest), url], check=True)
        else:
            req = urllib.request.Request(url, headers={"User-Agent": "tinyasr-yc-builder"})
            with urllib.request.urlopen(req, timeout=180) as resp, open(dest, "wb") as f:
                shutil.copyfileobj(resp, f)
        print(f"[saved] {dest} ({dest.stat().st_size / 1048576:.2f} МБ)")


def download_and_extract_wheels(target_dir):
    with tempfile.TemporaryDirectory(prefix="tinyasr_whls_") as whl_dir:
        cmd = [
            sys.executable, "-m", "pip", "download",
            "--dest", whl_dir,
            "--only-binary=:all:",
            "--platform", "manylinux_2_28_x86_64",
            "--python-version", "3.12",
            "--implementation", "cp",
            "--abi", "abi3",
            "--no-deps",
            *PACKAGES,
        ]
        # platformdirs — pure-python wheel (py3-none-any), докачаем отдельно без --abi abi3
        cmd_abi = [c for c in cmd if c != "platformdirs<5,>=4"]
        print("[pip] Скачиваю бинарные колёса tinyasr и av (linux_x86_64, cp312)...")
        subprocess.run(cmd_abi, check=True)

        cmd_pure = [
            sys.executable, "-m", "pip", "download",
            "--dest", whl_dir,
            "--only-binary=:all:",
            "--no-deps",
            "platformdirs<5,>=4",
        ]
        print("[pip] Скачиваю platformdirs...")
        subprocess.run(cmd_pure, check=True)

        wheels = sorted(pathlib.Path(whl_dir).glob("*.whl"))
        if len(wheels) < 3:
            raise RuntimeError(f"Ожидалось 3 .whl файла, найдено: {[w.name for w in wheels]}")

        for whl in wheels:
            print(f"[unzip] {whl.name} ({whl.stat().st_size / 1048576:.2f} МБ)")
            with zipfile.ZipFile(whl, "r") as zf:
                zf.extractall(target_dir)


def build_zip():
    download_models()
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="tinyasr_pkg_") as stage:
        stage_path = pathlib.Path(stage)
        download_and_extract_wheels(stage_path)

        # Копируем index.py
        shutil.copy2(SRC_DIR / "index.py", stage_path / "index.py")

        # Копируем модели
        models_out = stage_path / "models"
        models_out.mkdir(exist_ok=True)
        for filename, _ in MODELS:
            shutil.copy2(MODELS_CACHE_DIR / filename, models_out / filename)

        # Убираем лишний мусор (кэш и __pycache__)
        for pyc in stage_path.rglob("__pycache__"):
            shutil.rmtree(pyc, ignore_errors=True)

        total_uncompressed = 0
        with zipfile.ZipFile(OUTPUT_ZIP, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for item in sorted(stage_path.rglob("*")):
                if item.is_file():
                    arcname = item.relative_to(stage_path).as_posix()
                    zf.write(item, arcname)
                    total_uncompressed += item.stat().st_size

    zip_mb = OUTPUT_ZIP.stat().st_size / 1048576
    raw_mb = total_uncompressed / 1048576

    print(f"\nГотово: {OUTPUT_ZIP}")
    print(f"  Размер ZIP:           {zip_mb:.2f} МБ (лимит YC из S3: {YC_ZIP_LIMIT_MB} МБ)")
    print(f"  Размер распакованный: {raw_mb:.2f} МБ (лимит YC из S3: {YC_UNZIPPED_LIMIT_MB} МБ)")

    if zip_mb > YC_ZIP_LIMIT_MB:
        raise RuntimeError(f"ZIP превысил лимит Yandex Cloud ({zip_mb:.2f} > {YC_ZIP_LIMIT_MB} МБ)")
    if raw_mb > YC_UNZIPPED_LIMIT_MB:
        raise RuntimeError(f"Распакованный архив превысил лимит ({raw_mb:.2f} > {YC_UNZIPPED_LIMIT_MB} МБ)")


if __name__ == "__main__":
    build_zip()
