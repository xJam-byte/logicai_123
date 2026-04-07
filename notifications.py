#!/usr/bin/env python3
"""
Уведомления/инжест событий: отправка клипов/картинок на сервер в одном месте.

Формирует multipart/form-data и POST'ит на BASE_URL + endpoint
с заголовком Authorization: Bearer <token>.

Контракт сервера (NestJS controller):
  - file field: 'video' (или 'image'); при 4xx пробуем fallback 'file'
  - text fields: camera_id (str), type (str), timestamp (number, ms), meta (JSON-string, optional)
"""

from __future__ import annotations

import os
import ssl
import time
import json
import warnings
from pathlib import Path
from typing import Optional, Dict, Any

# === Отключаем SSL верификацию ===
# ВАЖНО: НЕ ставить REQUESTS_CA_BUNDLE="" — это ломает requests (зависает навечно)
# Достаточно verify=False в каждом вызове + urllib3 disable_warnings
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
warnings.filterwarnings("ignore", message="Unverified HTTPS request")

try:
    ssl._create_default_https_context = ssl._create_unverified_context
except AttributeError:
    pass

import requests


def _normalize_event_type(event_type: str) -> str:
    """Нормализуем SOS к верхнему регистру (enum на сервере)."""
    if isinstance(event_type, str) and event_type.lower() == "sos":
        return "SOS"
    return event_type


def send_event_with_video(
    *,
    base_url: str,
    endpoint: str,
    token: str,
    camera_id: str,
    event_type: str,
    video_path: Optional[Path] = None,
    image_path: Optional[Path] = None,
    meta: Optional[Dict[str, Any]] = None,
    timeout: int = 60,
) -> bool:
    """Отправляет событие на сервер. Возвращает True при 200/201, иначе False.

    Отправляет одно из: video или image, если переданы соответствующие пути.
    """
    full_url = base_url.rstrip("/") + endpoint
    headers = {"Authorization": f"Bearer {token}"}

    etype = _normalize_event_type(event_type)
    data_payload = {
        "camera_id": camera_id,
        "type": etype,
        "timestamp": int(time.time() * 1000),
    }
    if meta is not None:
        try:
            data_payload["meta"] = json.dumps(meta, ensure_ascii=False)
        except Exception:
            # Если мета не сериализуется — отправим как есть (сервер сам отвергнет при необходимости)
            data_payload["meta"] = str(meta)

    # Используем with open() для гарантированного закрытия файлов
    try:
        if video_path and Path(video_path).exists():
            with open(Path(video_path), "rb") as video_file:
                files_payload = {"video": (Path(video_path).name, video_file, "video/mp4")}

                # Основной запрос
                resp = requests.post(
                    full_url,
                    headers=headers,
                    data=data_payload,
                    files=files_payload,
                    timeout=timeout,
                    verify=False,
                )

                if resp.status_code in (200, 201):
                    return True
                print(f"[ingest] HTTP {resp.status_code} {resp.text[:400]}")

                # Fallback: некоторые бэкенды ожидают поле 'file'
                # Нужно перемотать файл в начало для повторного чтения
                video_file.seek(0)
                files_payload_fallback = {"file": (Path(video_path).name, video_file, "video/mp4")}
                resp2 = requests.post(
                    full_url,
                    headers=headers,
                    data=data_payload,
                    files=files_payload_fallback,
                    timeout=timeout,
                    verify=False,
                )
                if resp2.status_code in (200, 201):
                    return True
                print(f"[ingest] HTTP {resp2.status_code} {resp2.text[:400]}")

        elif image_path and Path(image_path).exists():
            with open(Path(image_path), "rb") as image_file:
                files_payload = {"image": (Path(image_path).name, image_file, "image/jpeg")}

                resp = requests.post(
                    full_url,
                    headers=headers,
                    data=data_payload,
                    files=files_payload,
                    timeout=timeout,
                    verify=False,
                )

                if resp.status_code in (200, 201):
                    return True
                print(f"[ingest] HTTP {resp.status_code} {resp.text[:400]}")

        return False
    except Exception as e:
        print(f"[ingest] Ошибка отправки: {e}")
        return False


def send_profanity_event(
    *,
    base_url: str,
    endpoint: str,
    token: str,
    camera_id: str,
    video_path: Optional[Path],
    meta: Optional[Dict[str, Any]] = None,
    timeout: int = 60,
) -> bool:
    """Шорткат для события 'profanity'."""
    return send_event_with_video(
        base_url=base_url,
        endpoint=endpoint,
        token=token,
        camera_id=camera_id,
        event_type="profanity",
        video_path=video_path,
        meta=meta,
        timeout=timeout,
    )
