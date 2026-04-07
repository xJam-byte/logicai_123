#!/usr/bin/env python3
"""
Скрипт для скачивания ВСЕХ моделей проекта:

1. GigaAM v2 CTC (русская транскрипция, Сбер) — ~226 МБ (INT8)
2. Vosk Kazakh (казахская транскрипция, Alphacephei) — ~42 МБ
3. SpeechBrain Lang-ID (определение языка) — ~150 МБ  (скачивается автоматически)
4. BERT Toxicity (токсичность текста) — ~50 МБ  (скачивается автоматически)

Использование:
    python download_model.py                # Скачать всё (RU + KK)
    python download_model.py --ru           # Только русскую модель
    python download_model.py --kk           # Только казахскую (Vosk)
    python download_model.py --preload-all  # Скачать + предзагрузить SpeechBrain/BERT
"""

import os
import sys
import ssl
import argparse
import tarfile
import zipfile
import tempfile
import urllib.request
import urllib.error
from pathlib import Path

# Обход SSL ошибки на macOS
try:
    import certifi
    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CONTEXT = ssl.create_default_context()
    SSL_CONTEXT.check_hostname = False
    SSL_CONTEXT.verify_mode = ssl.CERT_NONE


# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

MODELS_ROOT = Path(__file__).resolve().parent / "models"

# --- Русский (GigaAM v2 CTC — Сбер, лучшая модель для русского) ---
RU_MODEL_DIR_NAME = "sherpa-onnx-nemo-ctc-giga-am-v2-russian-2025-04-19"
RU_MODEL_DIR = MODELS_ROOT / RU_MODEL_DIR_NAME
RU_ARCHIVE_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-ctc-giga-am-v2-russian-2025-04-19.tar.bz2"
# Файлы, которые должны быть после распаковки:
RU_REQUIRED_FILES = ["model.int8.onnx", "tokens.txt"]

# --- Казахский (Vosk Kazakh 0.15 — около 42 МБ, быстрая, без цензуры) ---
KK_MODEL_DIR_NAME = "vosk-model-kz-0.15"
KK_MODEL_DIR = MODELS_ROOT / KK_MODEL_DIR_NAME
KK_ARCHIVE_URL = "https://alphacephei.com/vosk/models/vosk-model-kz-0.15.zip"
# Внутри zip-архива лежит папка vosk-model-kz-0.15, в ней am, graph, ivector и т.д.
KK_REQUIRED_FILES = ["am/final.mdl", "graph/HCLG.fst"]


# ---------------------------------------------------------------------------
# Утилиты
# ---------------------------------------------------------------------------

def format_size(size_bytes: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"


def download_file(url: str, dest: Path, force: bool = False) -> bool:
    if dest.exists() and not force:
        print(f"  ✅ {dest.name} — уже существует (пропускаем)")
        return False

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_suffix(dest.suffix + ".tmp")

    print(f"  ⬇️  {dest.name} ... ", end="", flush=True)

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120, context=SSL_CONTEXT) as response:
            total = int(response.headers.get("Content-Length", 0))
            downloaded = 0
            chunk_size = 1024 * 256

            with open(tmp_path, "wb") as f:
                while True:
                    chunk = response.read(chunk_size)
                    if not chunk:
                        break
                    f.write(chunk)
                    downloaded += len(chunk)

                    if total > 0:
                        pct = downloaded / total * 100
                        bar_len = 30
                        filled = int(bar_len * downloaded / total)
                        bar = "█" * filled + "░" * (bar_len - filled)
                        print(
                            f"\r  ⬇️  {dest.name} [{bar}] "
                            f"{pct:5.1f}% ({format_size(downloaded)}/{format_size(total)})",
                            end="",
                            flush=True,
                        )

        tmp_path.rename(dest)
        print(f"\r  ✅ {dest.name} — скачано ({format_size(downloaded)})" + " " * 20)
        return True

    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
        print(f"\n  ❌ Ошибка: {e}")
        if tmp_path.exists():
            tmp_path.unlink()
        return False


def download_model_set(name: str, model_dir: Path, files: dict, categories: set, force: bool):
    """Скачивает набор файлов модели."""
    print(f"\n{'='*60}")
    print(f"  📦 {name}")
    print(f"  Папка: {model_dir}")
    print(f"{'='*60}")

    model_dir.mkdir(parents=True, exist_ok=True)

    filtered = {k: v for k, v in files.items() if v["category"] in categories}

    downloaded = 0
    skipped = 0
    failed = 0

    for key, info in filtered.items():
        dest = model_dir / info["filename"]
        result = download_file(info["url"], dest, force=force)

        if result:
            downloaded += 1
        elif dest.exists():
            skipped += 1
        else:
            failed += 1

    print(f"\n  📊 {name}: скачано={downloaded}, пропущено={skipped}, ошибки={failed}")
    return failed == 0


def download_gigaam(model_dir: Path, archive_url: str, required_files: list, force: bool) -> bool:
    """Скачивает GigaAM v2 как tar.bz2 архив и распаковывает."""
    print(f"\n{'='*60}")
    print(f"  📦 🇷🇺 Русский (GigaAM v2 CTC — Сбер)")
    print(f"  Папка: {model_dir}")
    print(f"{'='*60}")

    # Проверяем, уже скачано ли
    if not force and model_dir.exists():
        all_present = all((model_dir / f).exists() for f in required_files)
        if all_present:
            print(f"  ✅ GigaAM v2 уже скачана (пропускаем)")
            for f in required_files:
                size = (model_dir / f).stat().st_size
                print(f"     {f} — {format_size(size)}")
            return True

    model_dir.mkdir(parents=True, exist_ok=True)

    # Скачиваем архив во временный файл
    print(f"  ⬇️  Скачивание архива GigaAM v2 (~226 МБ)...")
    
    try:
        tmp_archive = model_dir / "_download.tar.bz2"
        req = urllib.request.Request(archive_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=300, context=SSL_CONTEXT) as response:
            total = int(response.headers.get("Content-Length", 0))
            downloaded = 0
            chunk_size = 1024 * 256

            with open(tmp_archive, "wb") as f:
                while True:
                    chunk = response.read(chunk_size)
                    if not chunk:
                        break
                    f.write(chunk)
                    downloaded += len(chunk)

                    if total > 0:
                        pct = downloaded / total * 100
                        bar_len = 30
                        filled = int(bar_len * downloaded / total)
                        bar = "█" * filled + "░" * (bar_len - filled)
                        print(
                            f"\r  ⬇️  GigaAM v2 [{bar}] "
                            f"{pct:5.1f}% ({format_size(downloaded)}/{format_size(total)})",
                            end="",
                            flush=True,
                        )

        print(f"\r  ✅ Архив скачан ({format_size(downloaded)})" + " " * 30)

        # Распаковываем
        print(f"  📂 Распаковка...")
        with tarfile.open(tmp_archive, "r:bz2") as tar:
            # Извлекаем содержимое вложенной папки прямо в model_dir
            for member in tar.getmembers():
                # Убираем верхнюю директорию из пути
                parts = member.name.split("/", 1)
                if len(parts) > 1:
                    member.name = parts[1]
                else:
                    continue  # пропускаем корневую директорию
                tar.extract(member, model_dir)

        # Удаляем архив
        tmp_archive.unlink()

        # Проверяем
        all_ok = all((model_dir / f).exists() for f in required_files)
        if all_ok:
            print(f"  ✅ GigaAM v2 готова!")
            for f in required_files:
                size = (model_dir / f).stat().st_size
                print(f"     {f} — {format_size(size)}")
            return True
        else:
            missing = [f for f in required_files if not (model_dir / f).exists()]
            print(f"  ❌ Отсутствуют файлы: {missing}")
            return False

    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
        print(f"\n  ❌ Ошибка скачивания GigaAM: {e}")
        if tmp_archive.exists():
            tmp_archive.unlink()
        return False


def download_vosk_kz(model_dir: Path, archive_url: str, required_files: list, force: bool) -> bool:
    """Скачивает Vosk KZ как zip архив и распаковывает."""
    print(f"\n{'='*60}")
    print(f"  📦 🇰🇿 Казахский (Vosk KZ)")
    print(f"  Папка: {model_dir}")
    print(f"{'='*60}")

    if not force and model_dir.exists():
        all_present = all((model_dir / f).exists() for f in required_files)
        if all_present:
            print(f"  ✅ Vosk KZ уже скачана (пропускаем)")
            return True

    # Скачиваем в корень models/
    models_root = model_dir.parent
    models_root.mkdir(parents=True, exist_ok=True)

    print(f"  ⬇️  Скачивание архива Vosk KZ (~42 МБ)...")
    
    try:
        tmp_archive = models_root / "_download_kk.zip"
        req = urllib.request.Request(archive_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=300, context=SSL_CONTEXT) as response:
            total = int(response.headers.get("Content-Length", 0))
            downloaded = 0
            chunk_size = 1024 * 256

            with open(tmp_archive, "wb") as f:
                while True:
                    chunk = response.read(chunk_size)
                    if not chunk:
                        break
                    f.write(chunk)
                    downloaded += len(chunk)

                    if total > 0:
                        pct = downloaded / total * 100
                        bar_len = 30
                        filled = int(bar_len * downloaded / total)
                        bar = "█" * filled + "░" * (bar_len - filled)
                        print(
                            f"\r  ⬇️  Vosk KZ [{bar}] "
                            f"{pct:5.1f}% ({format_size(downloaded)}/{format_size(total)})",
                            end="",
                            flush=True,
                        )

        print(f"\r  ✅ Архив скачан ({format_size(downloaded)})" + " " * 30)

        print(f"  📂 Распаковка...")
        with zipfile.ZipFile(tmp_archive, "r") as zip_ref:
            # Извлекаем прямо в parent (архив содержит папку vosk-model-kz-0.15)
            zip_ref.extractall(models_root)

        tmp_archive.unlink()

        # Проверяем
        all_ok = all((model_dir / f).exists() for f in required_files)
        if all_ok:
            print(f"  ✅ Vosk KZ готова!")
            return True
        else:
            print(f"  ❌ Отсутствуют файлы после распаковки!")
            return False

    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
        print(f"\n  ❌ Ошибка скачивания Vosk KZ: {e}")
        if tmp_archive.exists():
            tmp_archive.unlink()
        return False


def preload_auto_models():
    """Предзагрузка моделей которые скачиваются автоматически при первом запуске."""
    print(f"\n{'='*60}")
    print("  🧠 Предзагрузка SpeechBrain + BERT")
    print(f"{'='*60}")

    try:
        print("\n  ⬇️  SpeechBrain VoxLingua107 (Language ID)...")
        from speechbrain.pretrained import EncoderClassifier
        EncoderClassifier.from_hparams(
            source="speechbrain/lang-id-voxlingua107-ecapa",
            savedir="tmpdir"
        )
        print("  ✅ SpeechBrain скачан")
    except Exception as e:
        print(f"  ⚠️  SpeechBrain: {e}")

    try:
        print("\n  ⬇️  BERT Toxicity (cointegrated/rubert-tiny-toxicity)...")
        from transformers import pipeline
        pipeline("text-classification", model="cointegrated/rubert-tiny-toxicity")
        print("  ✅ BERT Toxicity скачан")
    except Exception as e:
        print(f"  ⚠️  BERT Toxicity: {e}")


# ---------------------------------------------------------------------------
# Главная логика
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Скачивание ВСЕХ моделей проекта аудиодетекции",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Примеры:
  python download_model.py                # Скачать RU + KK (INT8, рекомендуется)
  python download_model.py --ru           # Только русскую
  python download_model.py --kk           # Только казахскую (Whisper)
  python download_model.py --fp32         # Полноточные модели (больше, но точнее)
  python download_model.py --preload-all  # + предзагрузка SpeechBrain и BERT
        """,
    )
    parser.add_argument("--ru", action="store_true", help="Скачать только русскую модель (GigaAM v2)")
    parser.add_argument("--kk", action="store_true", help="Скачать только казахскую модель (Vosk)")
    parser.add_argument("--force", action="store_true", help="Перезаписать существующие файлы")
    parser.add_argument("--preload-all", action="store_true", help="Предзагрузить SpeechBrain и BERT")
    args = parser.parse_args()

    # По умолчанию скачиваем обе модели
    download_ru = True
    download_kk = True

    if args.ru and not args.kk:
        download_kk = False
    elif args.kk and not args.ru:
        download_ru = False

    print("\n" + "=" * 60)
    print("  🎯 СКАЧИВАНИЕ МОДЕЛЕЙ АУДИОДЕТЕКЦИИ")
    print("=" * 60)

    all_ok = True

    if download_ru:
        ok = download_gigaam(
            model_dir=RU_MODEL_DIR,
            archive_url=RU_ARCHIVE_URL,
            required_files=RU_REQUIRED_FILES,
            force=args.force,
        )
        if not ok:
            all_ok = False

    if download_kk:
        ok = download_vosk_kz(
            model_dir=KK_MODEL_DIR,
            archive_url=KK_ARCHIVE_URL,
            required_files=KK_REQUIRED_FILES,
            force=args.force,
        )
        if not ok:
            all_ok = False

    if args.preload_all:
        preload_auto_models()

    # Итог
    print("\n" + "=" * 60)
    if all_ok:
        print("  🎉 Все модели скачаны успешно!")
    else:
        print("  ⚠️  Некоторые файлы не удалось скачать. Повторите скрипт.")
    print("=" * 60)
    print(f"\n  📁 Модели лежат в: {MODELS_ROOT}")
    print("  🚀 Запуск: python evaluate.py  (тест на dataset)")
    print("  🚀 Запуск: python start_multi_cameras.py  (боевой режим)")


if __name__ == "__main__":
    main()
