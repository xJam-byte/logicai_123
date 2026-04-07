#!/usr/bin/env python3
"""
# ГЛОБАЛЬНЫЙ ДЕТЕКТОР КАМЕР (FASTER-WHISPER + TENSORRT + Тяжелый BERT)
# - Полностью на GPU (CUDA/TensorRT)
# - Сам различает казахский и русский языки
# - Отключена цензура
# - Подтверждение агрессии через rubert-base-toxicity
"""

import argparse
import time
import json
import subprocess
import warnings
import sys
import os
import re
import redis
import queue
import threading
import numpy as np
from pathlib import Path
from datetime import datetime
from cachetools import LRUCache

# Новые тяжелые зависимости для GPU
from faster_whisper import WhisperModel
from transformers import pipeline

warnings.filterwarnings("ignore", message="pkg_resources is deprecated.*")

import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
import ssl
try:
    _create_unverified_https_context = ssl._create_unverified_context
except AttributeError:
    pass
else:
    ssl._create_default_https_context = _create_unverified_https_context

os.environ["CURL_CA_BUNDLE"] = ""
os.environ["REQUESTS_CA_BUNDLE"] = ""
os.environ["HF_HUB_DISABLE_PROXY"] = "1"
os.environ["HF_HUB_OFFLINE"] = "1"

try:
    import requests
    from unittest.mock import patch
    
    class CustomSession(requests.Session):
        def request(self, *args, **kwargs):
            kwargs['verify'] = False
            return super().request(*args, **kwargs)

    def get_unverified_session():
        return CustomSession()

    import huggingface_hub.utils._http
    import huggingface_hub.file_download
    
    patcher1 = patch('huggingface_hub.utils._http.get_session', return_value=get_unverified_session())
    patcher1.start()
    patcher2 = patch('huggingface_hub.file_download.get_session', return_value=get_unverified_session())
    patcher2.start()
except Exception as e:
    print(f"Ошибка применения SSL патча: {e}")

import config

DETECTOR_CHECK_INTERVAL_SEC = config.DETECTOR_CHECK_INTERVAL_SEC
DETECTOR_MIN_FILE_AGE_SEC = config.DETECTOR_MIN_FILE_AGE_SEC
AUDIO_ALERT_COOLDOWN_SECONDS = config.AUDIO_ALERT_COOLDOWN_SECONDS

# Ключевые слова
AUDIO_HELP_WORDS = config.AUDIO_HELP_WORDS
AUDIO_PROFANITY_WORDS = config.AUDIO_PROFANITY_WORDS
AUDIO_ABUSE_WORDS = config.AUDIO_ABUSE_WORDS

EVENT_TYPE_HELP = config.EVENT_TYPE_HELP
EVENT_TYPE_PROFANITY = "profanity"
EVENT_TYPE_ABUSE = config.EVENT_TYPE_ABUSE

def _build_word_patterns(words: list) -> list:
    return [re.compile(r'\b' + re.escape(w) + r'\b', re.IGNORECASE) for w in words]

KW_HELP_PATTERNS = _build_word_patterns(AUDIO_HELP_WORDS)
KW_ABUSE_PATTERNS = _build_word_patterns(AUDIO_ABUSE_WORDS)

profanity_regex = re.compile(
    r'\b(?:' + '|'.join(AUDIO_PROFANITY_WORDS) + r')\b', 
    re.IGNORECASE
)
KW_PROFANITY_PATTERNS = [profanity_regex]

HALLUCINATION_PATTERNS = [
    re.compile(r'^[оаэуыияе\s]+$'),
    re.compile(r'^.{1,2}$'),
    re.compile(r'(.)\1{3,}'),
    re.compile(r'^(о|а|э|у|м|н|ну|да|не|ой|ай|эй|ого|ага)\s*$'),
]

MIN_TEXT_LENGTH = 3

def is_hallucination(text: str) -> bool:
    if not text or len(text) < MIN_TEXT_LENGTH:
        return True
    for pattern in HALLUCINATION_PATTERNS:
        if pattern.match(text):
            return True
    return False

def decode_segment_audio(ts_file: Path) -> np.ndarray | None:
    cmd = [
        'ffmpeg', '-hide_banner', '-nostdin',
        '-fflags', '+discardcorrupt+genpts',
        '-err_detect', 'ignore_err',
        '-i', str(ts_file),
        '-map', '0:a:0?', '-vn',
        '-ac', '1', '-ar', '16000', # Whisper требует 16000 Hz
        '-f', 's16le', '-loglevel', 'error', '-'
    ]
    try:
        result = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=15
        )
    except subprocess.CalledProcessError as e:
        stderr = e.stderr.decode(errors='ignore') if e.stderr else str(e)
        if "Stream map" not in stderr:
            print(f"[ERROR] FFmpeg error ({ts_file.name}): {stderr.strip()[:200]}")
        return None
    except Exception as e:
        print(f"[ERROR] FFmpeg exception ({ts_file.name}): {e}")
        return None

    pcm_bytes = result.stdout or b""
    if not pcm_bytes:
        return None

    samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    return samples

# ==========================================
# НОВЫЙ ДЕТЕКТОР НА GPU
# ==========================================
class GigaDetectorGPU:
    def __init__(self):
        print(f"[Detector] Загрузка Faster-Whisper ({config.WHISPER_MODEL_SIZE}) на {config.WHISPER_DEVICE}...")
        self.whisper = WhisperModel(
            model_size_or_path=config.WHISPER_MODEL_SIZE,
            device=config.WHISPER_DEVICE,
            compute_type=config.WHISPER_COMPUTE_TYPE,
            download_root="models/" 
        )
        print("[Detector] ✓ Whisper готов.")

        print(f"[Detector] Загрузка тяжелого BERT ({config.TOXICITY_MODEL}) на GPU...")
        self.tox_pipeline = pipeline(
            "text-classification", 
            model=config.TOXICITY_MODEL, 
            device=0 
        )
        print("[Detector] ✓ BERT готов.")

    def transcribe_and_check(self, samples: np.ndarray) -> tuple:
        """ Возвращает (text, event_type, found_word) """
        if samples.size == 0:
            return "", None, None

        # 1. Распознаем текст (Whisper на GPU со встроенным VAD и снятием цензуры)
        segments, info = self.whisper.transcribe(
            samples, 
            beam_size=5,
            vad_filter=True, 
            initial_prompt=config.WHISPER_INITIAL_PROMPT
        )
        
        text = " ".join([segment.text for segment in segments]).lower().strip()
        if not text:
            return "", None, None

        found_word = None
        event_type = None

        # Проверка SOS
        for pattern in KW_HELP_PATTERNS:
            match = pattern.search(text)
            if match:
                return text, EVENT_TYPE_HELP, match.group()

        # Проверка ABUSE
        for pattern in KW_ABUSE_PATTERNS:
            match = pattern.search(text)
            if match:
                return text, EVENT_TYPE_ABUSE, match.group()

        # Проверка PROFANITY
        for pattern in KW_PROFANITY_PATTERNS:
            match = pattern.search(text)
            if match:
                found_word = match.group()
                event_type = EVENT_TYPE_PROFANITY
                break

        # Умная проверка (BERT) для отсечения ложного мата
        if event_type == EVENT_TYPE_PROFANITY:
            result = self.tox_pipeline(text)[0]
            # Метки зависят от модели (rubert-base-toxicity возвращает toxic/neutral или LABEL_1/LABEL_0)
            is_toxic = (result['label'] == 'toxic' or result['label'] == 'LABEL_1') and result['score'] > 0.6
            
            if not is_toxic:
                return text, None, None # BERT спас от ложного срабатывания

        return text, event_type, found_word


def process_segment(
    ts_file: Path,
    detector: GigaDetectorGPU,
    redis_client,
    redis_queue: str,
    camera_id: str,
    camera_name: str
):
    start_time = time.time()
    seg_tag = f"[{camera_name}|{ts_file.name}]"
    try:
        raw_samples = decode_segment_audio(ts_file)
        if raw_samples is None:
            return

        # Единый проход нейросетью
        text, event_type, found_word = detector.transcribe_and_check(raw_samples)

        if not text:
            return

        if is_hallucination(text):
            print(f"{seg_tag} ⏭ ПРОПУСК — шум: \"{text}\"")
            return

        if found_word and event_type:
            now = time.time()
            cooldown_key = f"cooldown:{camera_id}:{event_type}"
            last_event_time = float(redis_client.get(cooldown_key) or 0)

            if (now - last_event_time) < AUDIO_ALERT_COOLDOWN_SECONDS:
                print(f"{seg_tag} 🚨 \"{text}\" → {event_type} (кулдаун)")
                return

            redis_client.set(cooldown_key, now, ex=int(AUDIO_ALERT_COOLDOWN_SECONDS))

            payload = {
                "event": event_type,
                "segment": ts_file.name,
                "timestamp": datetime.utcnow().isoformat(),
                "camera_id": camera_id,
                "transcript": text
            }
            redis_client.lpush(redis_queue, json.dumps(payload))
            elapsed = time.time() - start_time
            print(f"{seg_tag} 🚨 \"{text}\" → {event_type.upper()} (\"{found_word}\") → ОТПРАВЛЕНО за {elapsed:.2f}s")
        else:
            elapsed = time.time() - start_time
            print(f"{seg_tag} 👂 \"{text}\" — чисто [{elapsed:.2f}s]")

    except Exception as e:
        print(f"{seg_tag} ❌ ОШИБКА: {e}")


def run_global_detector():
    import logging
    from logging.handlers import RotatingFileHandler

    log_dir = Path("cameras/global_logs")
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "detector_global.log"

    log_handler = RotatingFileHandler(
        str(log_path), maxBytes=10 * 1024 * 1024, backupCount=1, encoding='utf-8'
    )
    log_handler.setFormatter(logging.Formatter('%(message)s'))

    logger = logging.getLogger('detector')
    logger.addHandler(log_handler)
    logger.setLevel(logging.INFO)

    class _LogWriter:
        def __init__(self, log_func):
            self._log = log_func
        def write(self, msg):
            if msg and msg.strip():
                self._log(msg.rstrip())
        def flush(self):
            pass

    sys.stdout = _LogWriter(logger.info)
    sys.stderr = _LogWriter(logger.error)

    print("\n" + "=" * 80)
    print("🌍 ЗАПУСК ГЛОБАЛЬНОГО ДЕТЕКТОРА (FASTER-WHISPER GPU)")
    print("=" * 80 + "\n")

    # Инициализация единого умного детектора
    detector = GigaDetectorGPU()
    redis_client = redis.Redis(host='localhost', port=6379, decode_responses=True)
    
    task_queue = queue.Queue()
    
    def worker_process(task_queue, worker_name):
        print(f"[Worker] Запущен поток {worker_name}")
        while True:
            try:
                task = task_queue.get()
                if task is None:
                    break
                    
                ts_file = task['ts_file']
                camera_id = task['camera_id']
                camera_name = task['camera_name']
                
                redis_queue = f"events:{camera_id.replace('-', '_')}"
                
                process_segment(
                    ts_file=ts_file,
                    detector=detector,
                    redis_client=redis_client,
                    redis_queue=redis_queue,
                    camera_id=camera_id,
                    camera_name=camera_name
                )
            except Exception as e:
                print(f"[Worker] Ошибка в процессе: {e}")
            
    num_workers = 4 # Под GPU-модель 4-6 воркеров — идеально
    threads = []
    for i in range(num_workers):
        t = threading.Thread(target=worker_process, args=(task_queue, f"Worker-{i}"), name=f"Worker-{i}")
        t.daemon = True
        t.start()
        threads.append(t)

    # Ищем в RAM-диске
    cameras_dir = Path(getattr(config, 'HLS_RAM_DIR', '/dev/shm/cameras_hls'))
    processed_files = LRUCache(maxsize=2000)

    try:
        while True:
            if cameras_dir.exists():
                for cam_path in cameras_dir.iterdir():
                    if not cam_path.is_dir():
                        continue
                        
                    camera_id = cam_path.name
                    if not cam_path.exists():
                        continue
                        
                    for ts_file in cam_path.glob("segment*.ts"):
                        try:
                            mtime = ts_file.stat().st_mtime
                            age = time.time() - mtime

                            if age < DETECTOR_MIN_FILE_AGE_SEC: continue
                            if age > 30: continue
                        except FileNotFoundError:
                            continue

                        ident_key = f"{camera_id}_{ts_file.name}"
                        
                        if processed_files.get(ident_key) == mtime:
                            continue
                            
                        task_queue.put({
                            'ts_file': ts_file,
                            'camera_id': camera_id,
                            'camera_name': camera_id
                        })
                        
                        processed_files[ident_key] = mtime

            time.sleep(DETECTOR_CHECK_INTERVAL_SEC)
            
    except KeyboardInterrupt:
        print("\n🛑 Остановка глобального детектора")
        
def main():
    parser = argparse.ArgumentParser(description="GPU Звуковой детектор")
    parser.add_argument("--global", action="store_true", dest="is_global", help="Запустить")
    args, unknown = parser.parse_known_args()
    
    if args.is_global:
        run_global_detector()
    else:
        print("Пожалуйста, запустите через start_multi_cameras.py")

if __name__ == "__main__":
    main()