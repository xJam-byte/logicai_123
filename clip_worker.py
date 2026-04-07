#!/usr/bin/env python3
"""
Процесс 3: Клип-Мейкер (Video/Clip Worker)
ОПТИМИЗИРОВАННАЯ ВЕРСИЯ
- Использует -c:v copy (быстро)
- Отправляет транскрипт на сервер
"""

import math
import time
import json
import redis
import subprocess
import shutil
from pathlib import Path
from typing import Optional, Dict, Any # <--- Добавил типы
from datetime import datetime
import config
from services.api import get_api_data
from notifications import send_event_with_video


class ClipWorker:
    def __init__(self):
        self.hls_buffer_path = Path("hls_buffer")
        self.output_dir = Path("clips")
        self.output_dir.mkdir(exist_ok=True)
        self.redis_client = redis.Redis(host='localhost', port=6379, decode_responses=True)
        self._camera_id: Optional[str] = None
        self.queue_key = ""
        # camera_id ДОЛЖЕН быть установлен явно через worker.camera_id = "..." перед запуском

    @staticmethod
    def _queue_for_camera(camera_id: Optional[str]) -> str:
        """Возвращает Redis-очередь вида events:<camera_id_with_underscores>."""
        clean_id = (camera_id or config.DEFAULT_CAMERA_ID).replace('-', '_')
        return f"events:{clean_id}"

    @property
    def camera_id(self) -> Optional[str]:
        return self._camera_id

    @camera_id.setter
    def camera_id(self, value: Optional[str]):  # type: ignore[override]
        self._camera_id = value
        self.queue_key = self._queue_for_camera(value)

    def _any_segment_has_audio(self, segs):
        ffprobe = shutil.which("ffprobe") or "ffprobe"
        for s in segs:
            r = subprocess.run(
                [ffprobe, "-v", "error", "-select_streams", "a",
                 "-show_entries", "stream=index", "-of", "csv=p=0", str(s)],
                capture_output=True
            )
            if r.stdout.strip():
                return True
        return False

    def get_segment_files(self, trigger_segment):
        all_segments = sorted(self.hls_buffer_path.glob("segment*.ts"), key=lambda p: p.stat().st_mtime)
        if not all_segments:
            return []
        try:
            trigger_idx = [s.name for s in all_segments].index(trigger_segment)
        except ValueError:
            print(f"[Клип] ⚠ Триггерный файл {trigger_segment} не найден")
            return []

        # Реальная длительность сегментов ~4 сек (FFmpeg segment_time=3 создаёт ~4 сек)
        seg = 4
        pre_count = math.ceil(config.PRE_EVENT_SECONDS / seg)
        post_count = math.ceil(config.POST_EVENT_SECONDS / seg)
        start_idx = max(0, trigger_idx - pre_count)
        end_idx = min(len(all_segments), trigger_idx + post_count + 1)
        selected = all_segments[start_idx:end_idx]
        print(f"[Клип] Выбрано {len(selected)} сегментов для склейки")
        return selected

    def create_clip(self, segments, event_type):
        """Склеивает сегменты в mp4 (максимально быстро, без лишней перекодировки)"""
        if not segments:
            return None

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_file = self.output_dir / f"clip_{event_type}_{timestamp}.mp4"
        concat_file = self.output_dir / f"concat_{timestamp}.txt"

        with open(concat_file, "w") as f:
            for s in segments:
                f.write(f"file '{s.absolute()}'\n")

        def _run_concat():
            cmd = [
                "ffmpeg", "-fflags", "+genpts",
                "-f", "concat", "-safe", "0", "-i", str(concat_file),
                "-map", "0:v:0",
                "-map", "0:a:0?",                # возьмём аудио если есть
                "-c:v", "copy",                  # видео копируем
                "-c:a", "aac", "-b:a", "128k",   # аудио перекодируем в AAC
                "-movflags", "+faststart",
                "-shortest",
                "-avoid_negative_ts", "make_zero",
                str(output_file), "-y"
            ]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)

        try:
            _run_concat()
            concat_file.unlink(missing_ok=True)
            print(f"[Клип] ✓ Создан: {output_file.name}")
            return output_file
        except subprocess.CalledProcessError as e:
            print(f"[Клип] ✗ Ошибка склейки: {e}")
            concat_file.unlink(missing_ok=True)
            return None

    def upload_clip(self, clip_path: Path, event_type: str, meta: Optional[Dict[str, Any]] = None):
        """Отправляет клип на сервер"""
        # Используем camera_id который установлен явно для этой камеры
        upload_camera_id = self.camera_id or config.DEFAULT_CAMERA_ID
        print(f"[Клип] Отправка на сервер с camera_id: {upload_camera_id}")

        ok = send_event_with_video(
            base_url=config.BASE_URL,
            endpoint=config.EVENTS_INGEST_ENDPOINT,
            token=config.BEARER_TOKEN,
            camera_id=upload_camera_id,
            event_type=event_type,
            video_path=clip_path,
            meta=meta, # <--- ПЕРЕДАЕМ 'meta' В ЗАПРОС
            timeout=60,
        )
        print("[Клип] ✓ Успешно загружен" if ok else "[Клип] ✗ Ошибка загрузки")
        return ok

    # --- ИЗМЕНЕНИЕ 2: Получаем 'transcript' и передаем его в 'upload_clip' ---
    def process_event(self, event_data):
        """Обрабатывает одно событие"""
        event_type = str(event_data.get("event", "unknown"))
        trigger_segment = event_data.get("segment")
        transcript = event_data.get("transcript") # <--- ПОЛУЧАЕМ ТРАНСКРИПТ

        # антидублирование
        dedup_cam = self.camera_id or config.DEFAULT_CAMERA_ID
        dedup_key = f"cliplock:{dedup_cam}:{event_type}:{trigger_segment}"
        if not self.redis_client.set(dedup_key, "1", nx=True, ex=120):
            print(f"[Клип] ⚠ Дубликат события {event_type}, пропускаю")
            return

        print(f"\n[Клип] 📹 Обработка события: {event_type}")
        if transcript:
            print(f"[Клип] Текст: \"{transcript}\"") # <--- Печатаем в лог
        print(f"[Клип] Триггер: {trigger_segment}")
        print(f"[Клип] Камера: {self.camera_id}")

        wait_time = config.POST_EVENT_SECONDS
        print(f"[Клип] Ожидание {wait_time}с для завершения записи...")
        time.sleep(wait_time)

        segments = self.get_segment_files(trigger_segment)
        if not segments:
            print("[Клип] ✗ Не удалось найти сегменты")
            return

        clip_path = self.create_clip(segments, event_type)
        if clip_path:
            # --- Собираем 'meta' для отправки ---
            meta_payload = None
            if transcript:
                meta_payload = {"transcript": transcript}
            
            # --- Передаем 'meta_payload' в upload_clip ---
            self.upload_clip(clip_path, event_type, meta=meta_payload)

    # -------------------------- ОСНОВНОЙ ЦИКЛ --------------------------
    def run(self):
        if not self.queue_key:
            raise RuntimeError("Очередь событий не задана (camera_id отсутствует)")

        print("\n" + "="*60)
        print("ПРОЦЕСС 3: КЛИП-МЕЙКЕР (Video/Clip Worker)")
        print("="*60)
        print(f"Камера: {self.camera_id}")
        print(f"Очередь: {self.queue_key}")
        print(f"Redis: localhost:6379")
        print("="*60 + "\n")

        print("[Клип] Ожидание событий...")

        while True:
            try:
                result = self.redis_client.brpop(self.queue_key, timeout=1)
                if result:
                    _, event_json = result
                    event_data = json.loads(event_json)
                    self.process_event(event_data)
            except KeyboardInterrupt:
                print("\n[Клип] Остановка...")
                break
            except Exception as e:
                print(f"[Клип] Ошибка: {e}")
                time.sleep(1)


if __name__ == "__main__":
    worker = ClipWorker()
    worker.run()
