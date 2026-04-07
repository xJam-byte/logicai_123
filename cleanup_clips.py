#!/usr/bin/env python3
"""
АВТОМАТИЧЕСКАЯ ОЧИСТКА КЛИПОВ
Удаляет клипы старше указанного количества дней.

Режимы запуска:
1. Вручную: python cleanup_clips.py
2. Как демон (фоновый процесс): python cleanup_clips.py --daemon
3. Через cron: 0 3 * * 0 /path/to/python3 /path/to/cleanup_clips.py  # каждое воскресенье в 3:00

Конфигурация в config.py (опционально добавляется):
- CLIPS_RETENTION_DAYS = 7  # Хранить клипы 7 дней (можно изменить)
- CLIPS_CLEANUP_INTERVAL_HOURS = 24  # Проверка каждые 24 часа (для daemon режима)
"""

import os
import sys
import time
import argparse
from pathlib import Path
from datetime import datetime, timedelta

# Попытка импорта config для настроек
try:
    sys.path.insert(0, str(Path(__file__).parent))
    import config as global_config
except ImportError:
    global_config = None


# ===== КОНФИГУРАЦИЯ =====

# Директория с клипами
CLIPS_DIR = Path(__file__).parent / "clips"

# Количество дней хранения клипов (по умолчанию 7 дней = 1 неделя)
CLIPS_RETENTION_DAYS = getattr(global_config, 'CLIPS_RETENTION_DAYS', 7)

# Интервал проверки в daemon режиме (часы)
CLIPS_CLEANUP_INTERVAL_HOURS = getattr(global_config, 'CLIPS_CLEANUP_INTERVAL_HOURS', 24)

# Расширения файлов для удаления
CLIP_EXTENSIONS = {'.mp4', '.mkv', '.avi', '.ts', '.webm'}


# ===== ЛОГИКА ОЧИСТКИ =====

def get_clips_to_delete(clips_dir: Path, retention_days: int) -> list[Path]:
    """
    Находит все клипы старше retention_days дней.
    
    Args:
        clips_dir: Директория с клипами
        retention_days: Количество дней хранения
        
    Returns:
        Список путей к файлам для удаления
    """
    if not clips_dir.exists():
        print(f"[Cleanup] ⚠ Директория клипов не существует: {clips_dir}")
        return []
    
    cutoff_time = datetime.now() - timedelta(days=retention_days)
    cutoff_timestamp = cutoff_time.timestamp()
    
    files_to_delete = []
    
    for file_path in clips_dir.iterdir():
        # Пропускаем директории и не-видео файлы
        if file_path.is_dir():
            continue
        if file_path.suffix.lower() not in CLIP_EXTENSIONS:
            continue
        
        try:
            file_mtime = file_path.stat().st_mtime
            if file_mtime < cutoff_timestamp:
                files_to_delete.append(file_path)
        except (OSError, FileNotFoundError):
            # Файл мог быть удалён другим процессом
            continue
    
    return files_to_delete


def delete_old_clips(clips_dir: Path, retention_days: int, dry_run: bool = False) -> tuple[int, int]:
    """
    Удаляет клипы старше retention_days дней.
    
    Args:
        clips_dir: Директория с клипами
        retention_days: Количество дней хранения
        dry_run: Если True, только печатает что будет удалено (без реального удаления)
        
    Returns:
        (количество удалённых файлов, освобождённое место в байтах)
    """
    files_to_delete = get_clips_to_delete(clips_dir, retention_days)
    
    if not files_to_delete:
        print(f"[Cleanup] ✓ Нет клипов старше {retention_days} дней для удаления")
        return 0, 0
    
    deleted_count = 0
    freed_bytes = 0
    
    for file_path in files_to_delete:
        try:
            file_size = file_path.stat().st_size
            file_age_days = (datetime.now().timestamp() - file_path.stat().st_mtime) / 86400
            
            if dry_run:
                print(f"[Cleanup] [DRY-RUN] Будет удалён: {file_path.name} "
                      f"({file_size / 1024 / 1024:.2f} MB, возраст: {file_age_days:.1f} дней)")
            else:
                file_path.unlink()
                print(f"[Cleanup] 🗑 Удалён: {file_path.name} "
                      f"({file_size / 1024 / 1024:.2f} MB, возраст: {file_age_days:.1f} дней)")
            
            deleted_count += 1
            freed_bytes += file_size
            
        except (OSError, FileNotFoundError) as e:
            print(f"[Cleanup] ⚠ Ошибка удаления {file_path.name}: {e}")
    
    action = "будет удалено" if dry_run else "удалено"
    print(f"\n[Cleanup] 📊 Итого: {deleted_count} файлов {action}, "
          f"освобождено {freed_bytes / 1024 / 1024:.2f} MB")
    
    return deleted_count, freed_bytes


def get_clips_stats(clips_dir: Path) -> dict:
    """
    Возвращает статистику по клипам в директории.
    """
    if not clips_dir.exists():
        return {"total_files": 0, "total_size_bytes": 0, "oldest_file": None, "newest_file": None}
    
    total_files = 0
    total_size = 0
    oldest_mtime = float('inf')
    newest_mtime = 0
    oldest_file = None
    newest_file = None
    
    for file_path in clips_dir.iterdir():
        if file_path.is_dir() or file_path.suffix.lower() not in CLIP_EXTENSIONS:
            continue
        
        try:
            stat = file_path.stat()
            total_files += 1
            total_size += stat.st_size
            
            if stat.st_mtime < oldest_mtime:
                oldest_mtime = stat.st_mtime
                oldest_file = file_path.name
            
            if stat.st_mtime > newest_mtime:
                newest_mtime = stat.st_mtime
                newest_file = file_path.name
        except (OSError, FileNotFoundError):
            continue
    
    return {
        "total_files": total_files,
        "total_size_bytes": total_size,
        "oldest_file": oldest_file,
        "newest_file": newest_file,
        "oldest_date": datetime.fromtimestamp(oldest_mtime) if oldest_file else None,
        "newest_date": datetime.fromtimestamp(newest_mtime) if newest_file else None,
    }


def run_daemon(clips_dir: Path, retention_days: int, interval_hours: float):
    """
    Запускает демон для периодической очистки клипов.
    """
    print("\n" + "=" * 60)
    print("🧹 ДЕМОН ОЧИСТКИ КЛИПОВ")
    print("=" * 60)
    print(f"Директория:        {clips_dir}")
    print(f"Хранить клипы:     {retention_days} дней")
    print(f"Интервал проверки: {interval_hours} часов")
    print("=" * 60 + "\n")
    
    interval_seconds = interval_hours * 3600
    
    try:
        while True:
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            print(f"\n[{timestamp}] Запуск очистки...")
            
            # Печатаем статистику до очистки
            stats = get_clips_stats(clips_dir)
            print(f"[Cleanup] 📁 Файлов в директории: {stats['total_files']}, "
                  f"размер: {stats['total_size_bytes'] / 1024 / 1024:.2f} MB")
            
            # Выполняем очистку
            delete_old_clips(clips_dir, retention_days)
            
            # Ждём до следующей проверки
            print(f"\n[Cleanup] ⏰ Следующая проверка через {interval_hours} ч.")
            time.sleep(interval_seconds)
            
    except KeyboardInterrupt:
        print("\n[Cleanup] 🛑 Демон остановлен")


def main():
    parser = argparse.ArgumentParser(
        description="Автоматическая очистка старых видеоклипов",
        epilog="""
Примеры использования:
  python cleanup_clips.py                    # Разовая очистка
  python cleanup_clips.py --dry-run          # Показать что будет удалено (без удаления)
  python cleanup_clips.py --days 14          # Хранить 14 дней вместо 7
  python cleanup_clips.py --daemon           # Запустить как фоновый демон
  python cleanup_clips.py --stats            # Только показать статистику
        """
    )
    
    parser.add_argument(
        "--daemon", 
        action="store_true", 
        help="Запустить как демон (фоновый процесс)"
    )
    parser.add_argument(
        "--days", 
        type=int, 
        default=CLIPS_RETENTION_DAYS,
        help=f"Количество дней хранения клипов (по умолчанию: {CLIPS_RETENTION_DAYS})"
    )
    parser.add_argument(
        "--interval", 
        type=float, 
        default=CLIPS_CLEANUP_INTERVAL_HOURS,
        help=f"Интервал проверки в часах для daemon режима (по умолчанию: {CLIPS_CLEANUP_INTERVAL_HOURS})"
    )
    parser.add_argument(
        "--dry-run", 
        action="store_true",
        help="Только показать что будет удалено (без реального удаления)"
    )
    parser.add_argument(
        "--stats", 
        action="store_true",
        help="Только показать статистику по клипам"
    )
    parser.add_argument(
        "--clips-dir",
        type=Path,
        default=CLIPS_DIR,
        help=f"Директория с клипами (по умолчанию: {CLIPS_DIR})"
    )
    
    args = parser.parse_args()
    
    clips_dir = args.clips_dir
    retention_days = args.days
    
    # Режим статистики
    if args.stats:
        stats = get_clips_stats(clips_dir)
        print("\n📊 СТАТИСТИКА КЛИПОВ")
        print("=" * 40)
        print(f"Директория:      {clips_dir}")
        print(f"Всего файлов:    {stats['total_files']}")
        print(f"Общий размер:    {stats['total_size_bytes'] / 1024 / 1024:.2f} MB")
        if stats['oldest_file']:
            print(f"Самый старый:    {stats['oldest_file']} ({stats['oldest_date']})")
        if stats['newest_file']:
            print(f"Самый новый:     {stats['newest_file']} ({stats['newest_date']})")
        print("=" * 40)
        return
    
    # Режим демона
    if args.daemon:
        run_daemon(clips_dir, retention_days, args.interval)
        return
    
    # Разовая очистка
    print("\n🧹 ОЧИСТКА КЛИПОВ")
    print("=" * 40)
    print(f"Директория:    {clips_dir}")
    print(f"Хранить:       {retention_days} дней")
    print(f"Режим:         {'DRY-RUN (без удаления)' if args.dry_run else 'РЕАЛЬНОЕ УДАЛЕНИЕ'}")
    print("=" * 40 + "\n")
    
    delete_old_clips(clips_dir, retention_days, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
