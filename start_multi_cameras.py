#!/usr/bin/env python3
"""
Мульти-камерная система - Sherpa-ONNX Streaming
Архитектура:
- 1 Рекордер (ffmpeg) на 1 камеру
- 1 Воркер (clip) на 1 камеру
- 1 Детектор (Sherpa-ONNX) на 1 камеру
"""
#start_multi_cameras.py
import subprocess
import time
import sys
import signal
import json
from pathlib import Path
import config
from services.api import get_api_data

class CameraSystem:
    def __init__(self):
        self.project_root = Path(__file__).resolve().parent
        self.processes = {}  # {cam_id: {name, recorder, worker, logs, path}}
        self.cleanup_process = None  # Процесс автоочистки клипов
        self.global_detector = None  # Единый процесс детектора

        
    def get_cameras(self):
        """Загрузка камер из API с фильтрацией по schoolId"""
        school_id = getattr(config, 'SCHOOL_ID', None)
        
        print("\n🔍 Загрузка камер из API...")
        url = config.BASE_URL + config.CAMERAS_ENDPOINT
        cameras = get_api_data(url, config.BEARER_TOKEN, "список камер")

        if not cameras:
            print("❌ Не удалось получить камеры!")
            sys.exit(1)

        # Фильтруем по schoolId если задан
        if school_id:
            cameras = [c for c in cameras if c.get('schoolId') == school_id]
            print(f"✅ Получено {len(cameras)} камер(ы) для школы {school_id[:8]}...\n")
        else:
            print(f"✅ Получено {len(cameras)} камер(ы) (все школы)\n")
        
        if not cameras:
            print(f"❌ Нет камер для школы {school_id}!")
            sys.exit(1)

        result = []
        for cam in cameras:
            if cam.get('rtspUrl'):
                result.append({
                    'id': cam['id'],
                    'name': cam.get('name', 'Camera'),
                    'rtsp': cam['rtspUrl']
                })
                print("  📹 {}".format(cam.get('name')))
                print("      RTSP: {}...".format(cam['rtspUrl'][:60]))

        return result
    
    def start_camera(self, camera):
        """Запуск процессов (Рекордер + Воркер) для одной камеры"""
        cam_id = camera['id'].replace('-', '_')
        cam_name = camera['name']
        
        print("\n" + "="*60)
        print("🎥 Запуск: {}".format(cam_name))
        print("="*60)
        
        # Создаем папки
        base = Path("cameras") / cam_id
        clips = base / "clips"
        logs = base / "logs"
        
        # hls = base / "hls_buffer"
        hls = Path(getattr(config, 'HLS_RAM_DIR', '/dev/shm/cameras_hls')) / cam_id
        
        
        for d in [hls, clips, logs]:
            d.mkdir(parents=True, exist_ok=True)
        
        # === РЕКОРДЕР ===
        recorder_script = base / "rec.py"
        with open(recorder_script, 'w') as f:
            f.write('#!/usr/bin/env python3\n')
            f.write('import sys\n')
            f.write('from pathlib import Path\n')
            f.write('sys.path.insert(0, "{}")\n'.format(self.project_root))
            f.write('from utils.recorder import HLSRecorder\n')
            f.write('print("[Recorder] Запуск для {}")\n'.format(cam_name))
            f.write('recorder = HLSRecorder("{}", "{}")\n'.format(camera['rtsp'], hls))
            f.write('recorder.start()\n')
        
        log_handles = []
        if getattr(config, 'LOG_TO_FILES', False):
            rec_log = open(logs / "recorder.log", "w", buffering=1)
            rec_stdout = rec_log
            rec_stderr = subprocess.STDOUT
            log_handles.append(rec_log)
        else:
            rec_stdout = subprocess.DEVNULL
            rec_stderr = subprocess.DEVNULL

        rec_proc = subprocess.Popen(
            [sys.executable, str(recorder_script)],
            stdout=rec_stdout,
            stderr=rec_stderr
        )
        print("  ✓ Recorder: PID {}".format(rec_proc.pid))
        time.sleep(3)
        
        if rec_proc.poll() is not None:
            print("  ❌ Recorder упал!")
            if getattr(config, 'LOG_TO_FILES', False):
                print("     Лог: cameras/{}/logs/recorder.log".format(cam_id))
            return False
        


        # === ВОРКЕР ===
        worker_script = base / "wrk.py"
        with open(worker_script, 'w') as f:
            f.write('#!/usr/bin/env python3\n')
            f.write('import sys\n')
            f.write('from pathlib import Path\n')
            f.write('sys.path.insert(0, "{}")\n'.format(self.project_root))
            f.write('import redis, json, time\n')
            f.write('from clip_worker import ClipWorker\n')
            f.write('print("[Worker] Запуск для {}")\n'.format(cam_name))
            f.write('worker = ClipWorker()\n')
            f.write('worker.hls_buffer_path = Path("{}")\n'.format(hls))
            f.write('worker.output_dir = Path("{}")\n'.format(clips))
            f.write('worker.camera_id = "{}"\n'.format(camera['id']))
            f.write('rc = redis.Redis(host="localhost", port=6379, decode_responses=True)\n')
            f.write('print("[Worker] Слушаю events:{}")\n'.format(cam_id))
            f.write('while True:\n')
            f.write('    try:\n')
            f.write('        r = rc.brpop("events:{}", timeout=1)\n'.format(cam_id))
            f.write('        if r:\n')
            f.write('            _, ej = r\n')
            f.write('            e = json.loads(ej)\n')
            f.write('            print("[Worker] Event: " + e.get("event", "?"))\n')
            f.write('            worker.process_event(e)\n')
            f.write('    except KeyboardInterrupt:\n')
            f.write('        break\n')
            f.write('    except Exception as ex:\n')
            f.write('        print("[Worker] Error: " + str(ex))\n')
            f.write('        time.sleep(1)\n')
        
        if getattr(config, 'LOG_TO_FILES', False):
            wrk_log = open(logs / "worker.log", "w", buffering=1)
            wrk_stdout = wrk_log
            wrk_stderr = subprocess.STDOUT
            log_handles.append(wrk_log)
        else:
            wrk_stdout = subprocess.DEVNULL
            wrk_stderr = subprocess.DEVNULL

        wrk_proc = subprocess.Popen(
            [sys.executable, str(worker_script)],
            stdout=wrk_stdout,
            stderr=wrk_stderr
        )
        print("  ✓ Worker: PID {}".format(wrk_proc.pid))
        time.sleep(2)
        
        if wrk_proc.poll() is not None:
            print("  ❌ Worker упал!")
            if getattr(config, 'LOG_TO_FILES', False):
                print("     Лог: cameras/{}/logs/worker.log".format(cam_id))
            return False
        
        self.processes[cam_id] = {
            'name': cam_name,
            'recorder': rec_proc,
            'worker': wrk_proc,
            'logs': log_handles,
            'path': base
        }
        
        print("✅ {} ЗАПУЩЕН!".format(cam_name))
        return True
    
    def start_all(self):
        """Запуск всех камер (recorder + detector + worker)"""
        cameras = self.get_cameras()
        
        if not cameras:
            print("❌ Нет камер с RTSP!")
            sys.exit(1)
        
        print("\n🚀 Запуск {} камер(ы)...\n".format(len(cameras)))
        
        # --- 1. СНАЧАЛА ЗАПУСКАЕМ РЕКОРДЕРЫ И ВОРКЕРЫ ---
        success = 0
        for cam in cameras:
            try:
                if self.start_camera(cam):
                    success += 1
            except Exception as e:
                print("❌ Ошибка: {}".format(e))
                import traceback
                traceback.print_exc()
        
        if success == 0:
            print("\n❌ НИ ОДНА КАМЕРА НЕ ЗАПУСТИЛАСЬ!")
            sys.exit(1)
        
        print("\n" + "="*60)
        print("✅ ЗАПУЩЕНО {} из {} КАМЕР (Рекордеры + Воркеры)".format(success, len(cameras)))
        print("="*60)
        
        # --- 2. ЗАПУСКАЕМ ГЛОБАЛЬНЫЙ ДЕТЕКТОР ---
        print("\n🧠 Запуск Глобального Детектора (один процесс на все камеры)...")
        detector_script = self.project_root / "detector_service.py"
        
        # Детектор сам управляет своим логом через RotatingFileHandler
        # (cameras/global_logs/detector_global.log, макс 10 МБ, 1 бэкап)
        self.global_detector = subprocess.Popen(
            [sys.executable, str(detector_script), '--global'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        print("   ✓ Global Detector: PID {}".format(self.global_detector.pid))
        time.sleep(3)
        if self.global_detector.poll() is not None:
            print("   ❌ Global Detector упал при запуске!")
            sys.exit(1)
        
        # --- 2. ЗАПУСКАЕМ ДЕМОН АВТООЧИСТКИ КЛИПОВ ---
        if getattr(config, 'CLIPS_AUTO_CLEANUP_ENABLED', True):
            self.start_cleanup_daemon()
        
        print("\nЛоги:")
        for cid, p in self.processes.items():
            print("  📹 {}: cameras/{}/logs/".format(p['name'], cid))
        print("\nОстановка: Ctrl+C")
        print("="*60 + "\n")
    
    def start_cleanup_daemon(self):
        """Запуск демона автоочистки клипов в фоне"""
        cleanup_script = self.project_root / "cleanup_clips.py"
        
        if not cleanup_script.exists():
            print("⚠ Скрипт очистки не найден: {}".format(cleanup_script))
            return
        
        retention_days = getattr(config, 'CLIPS_RETENTION_DAYS', 7)
        interval_hours = getattr(config, 'CLIPS_CLEANUP_INTERVAL_HOURS', 24)
        
        print("\n🧹 Запуск демона автоочистки клипов...")
        print("   Хранить клипы: {} дней".format(retention_days))
        print("   Интервал проверки: {} часов".format(interval_hours))
        
        # Запускаем cleanup в daemon режиме
        self.cleanup_process = subprocess.Popen(
            [
                sys.executable,
                str(cleanup_script),
                '--daemon',
                '--days', str(retention_days),
                '--interval', str(interval_hours)
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
        
        print("   ✓ Cleanup daemon: PID {}".format(self.cleanup_process.pid))
    
    def stop_all(self):
        """Остановка"""
        print("\n🛑 Остановка...")
        
        # Останавливаем демон очистки
        if self.cleanup_process and self.cleanup_process.poll() is None:
            print("  Остановка демона очистки...")
            self.cleanup_process.terminate()
            try:
                self.cleanup_process.wait(timeout=3)
            except:
                self.cleanup_process.kill()

        # Останавливаем Глобальный Детектор
        if self.global_detector and self.global_detector.poll() is None:
            print("  Остановка Глобального Детектора...")
            self.global_detector.terminate()
            try:
                self.global_detector.wait(timeout=3)
            except:
                self.global_detector.kill()
        
        for cid, p in self.processes.items():
            print("  Остановка {}...".format(p['name']))
            for name in ['recorder', 'worker']:
                if name not in p: continue
                proc = p[name]
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except:
                        proc.kill()
            for log in p['logs']:
                log.close()
        print("✅ Остановлено\n")
    
    def monitor(self):
        """Мониторинг"""
        print("[Система] Мониторинг запущен")
        try:
            while True:
                time.sleep(30)
                
                if self.global_detector and self.global_detector.poll() is not None:
                    print("\n⚠️  Глобальный Детектор упал!")
                    print("   Лог: cameras/global_logs/detector_global.log")
                
                for cid, p in self.processes.items():
                    for name in ['recorder', 'worker']:
                        if name not in p: continue
                        if p[name].poll() is not None:
                            print("\n⚠️  {} {} упал!".format(p['name'], name))
                            print("   Лог: cameras/{}/logs/{}.log".format(cid, name))
        except KeyboardInterrupt:
            pass


def main():
    print("\n" + "="*60)
    print("🎬 МУЛЬТИ-КАМЕРНАЯ СИСТЕМА (v3 - Sherpa-ONNX)")
    print("="*60)
    
    # Проверка Redis
    try:
        import redis
        r = redis.Redis(host='localhost', port=6379)
        r.ping()
        print("✅ Redis доступен")
    except:
        print("❌ Redis недоступен! Запусти:")
        print("   (sudo) apt install redis-server")
        sys.exit(1)
    
    Path("cameras").mkdir(exist_ok=True)
    
    system = CameraSystem()
    
    def handler(sig, frame):
        system.stop_all()
        sys.exit(0)
    
    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)
    
    system.start_all()
    system.monitor()


if __name__ == "__main__":
    main()


