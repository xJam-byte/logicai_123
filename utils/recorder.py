#!/usr/bin/env python3
"""
Процесс 1: Рекордер (HLS Recorder)
СТАБИЛЬНАЯ ВЕРСИЯ
- Читает H.264 и создаёт ТОЛЬКО .ts сегменты.
"""

import subprocess
import time
from pathlib import Path
import config


class HLSRecorder:
    def __init__(self, rtsp_url: str, output_dir: str = "hls_buffer"):
        self.rtsp_url = rtsp_url
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.process = None
        self._last_cleanup = 0

    def start(self):
        """Запуск FFmpeg для записи HLS"""

        def build_cmd():
            # путь для .ts (видео + аудио)
            ts_pattern = str(self.output_dir / "segment%03d.ts")

            # utils/recorder.py (build_cmd)
            return [
                    "ffmpeg",
                    "-rtsp_transport", "tcp",
                    "-rtsp_flags", "prefer_tcp",
                    "-stimeout", "5000000",           # 5s на сетевые паузы (для FFmpeg 8.0+)

                    "-fflags", "+genpts+discardcorrupt",
                    "-use_wallclock_as_timestamps", "1",
                    "-max_interleave_delta", "0",     # не накапливать задержку интерливинга
                    "-flush_packets", "1",

                    "-i", self.rtsp_url,
                    
                    "-map", "0:v:0",
                    "-map", "0:a?",
                    
                    "-c:v", "copy",
                    "-c:a", "copy",                   # копируем оригинальный AAC
                    
                    "-f", "segment",
                    "-segment_time", "3",
                    "-segment_format", "mpegts",
                    "-segment_time_delta", "0.05",
                    "-reset_timestamps", "1",
                    "-strftime", "0",
                    ts_pattern,
                    "-y",
                    ]


        print("\n" + "=" * 60)
        print("ПРОЦЕСС 1: РЕКОРДЕР (HLS Recorder) [СТАБИЛЬНЫЙ]")
        print("=" * 60)
        print(f"RTSP: {self.rtsp_url}")
        print(f"Вывод: {self.output_dir}/segment*.ts")
        print("=" * 60 + "\n")

        backoff_sequence = [5, 10, 30, 60]
        backoff_idx = 0

        try:
            while True:
                try:
                    cmd = build_cmd()
                    self.process = subprocess.Popen(
                        cmd,
                        stdout=None,
                        stderr=None,
                    )
                    started_at = time.time()
                    print("[Рекордер] ✓ Запущен")

                    while True:
                        if self.process.poll() is not None:
                            print("[Рекордер] ⚠ Процесс завершился")
                            break

                        now = time.time()
                        if now - self._last_cleanup > 3:
                            self._prune_old_segments()
                            self._last_cleanup = now
                        time.sleep(1)

                    runtime = time.time() - started_at
                    if runtime >= 60:
                        backoff_idx = 0
                    else:
                        backoff_idx = min(backoff_idx + 1, len(backoff_sequence) - 1)

                    delay = backoff_sequence[backoff_idx]
                    print(f"[Рекордер] Повторный запуск через {delay}с...")
                    time.sleep(delay)

                except KeyboardInterrupt:
                    print("\n[Рекордер] Остановка по Ctrl+C...")
                    self.stop()
                    break
                except Exception as e:
                    print(f"[Рекордер] Ошибка: {e}")
                    time.sleep(5)
        finally:
            try:
                self.stop()
            except Exception:
                pass

    def _prune_old_segments(self):
        """Удаляем старые .ts сегменты"""
        try:
            segs = sorted(self.output_dir.glob("segment*.ts"), key=lambda p: p.stat().st_mtime)
            max_segments = getattr(config, "HLS_MAX_SEGMENTS", 150)  # 100 * 3 = 300 сек
            if len(segs) > max_segments:
                to_delete = segs[: len(segs) - max_segments]
                for p in to_delete:
                    try:
                        p.unlink()
                    except Exception:
                        pass
        except Exception as e:
            print(f"[Рекордер] Очистка буфера: {e}")

    def stop(self):
        """Остановка записи"""
        if self.process:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
            print("[Рекордер] Остановлен")


if __name__ == "__main__":
    rtsp_url = "rtsp://admin:password@192.168.1.100:554/stream"
    recorder = HLSRecorder(rtsp_url)
    recorder.start()
