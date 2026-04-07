import ssl
import certifi
import requests

# Чтоб Python не рыдал на ngrok-сертификаты
ssl._create_default_https_context = lambda: ssl.create_default_context(cafile=certifi.where())

def get_api_data(url: str, token: str, description: str):
    """Универсальный GET с печатью статуса. Возвращает .json() или None."""
    print(f"Получение данных: {description}...")
    headers = {"Authorization": f"Bearer {token}"}
    try:
        r = requests.get(url, headers=headers, timeout=10, verify=False)
        if r.status_code == 200:
            print("...Успешно.")
            return r.json()
        print(f"...Ошибка: сервер ответил {r.status_code}.")
        return None
    except requests.exceptions.RequestException as e:
        print(f"...Не удалось подключиться к серверу: {e}")
        return None
