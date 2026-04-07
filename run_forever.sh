#!/bin/bash
# =====================================================
# АВТОПЕРЕЗАПУСК - Мульти-камерная система
# Запускает start_multi_cameras.py и перезапускает при падении
# =====================================================

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

PYTHON_SCRIPT="start_multi_cameras.py"
RESTART_DELAY=5  # Секунд ожидания перед перезапуском
LOG_FILE="restart.log"

# Цвета для вывода
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

log() {
    echo -e "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG_FILE"
}

cleanup() {
    log "${YELLOW}⏹ Получен сигнал остановки...${NC}"
    # Убиваем дочерний процесс если есть
    if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
        kill -TERM "$PID" 2>/dev/null
        wait "$PID" 2>/dev/null
    fi
    log "${GREEN}✅ Остановлено${NC}"
    exit 0
}

trap cleanup SIGINT SIGTERM

log "${GREEN}🚀 Запуск системы автоперезапуска${NC}"
log "   Скрипт: $PYTHON_SCRIPT"
log "   Задержка перезапуска: ${RESTART_DELAY}с"

RESTART_COUNT=0

while true; do
    log "${GREEN}▶ Запуск $PYTHON_SCRIPT...${NC}"
    
    # Запускаем Python скрипт
    .venv/bin/python3 "$PYTHON_SCRIPT" &
    PID=$!
    
    log "   PID: $PID"
    
    # Ждём завершения
    wait $PID
    EXIT_CODE=$?
    
    # Проверяем код выхода
    if [ $EXIT_CODE -eq 0 ]; then
        log "${GREEN}✅ Скрипт завершился нормально (код 0)${NC}"
        break
    fi
    
    RESTART_COUNT=$((RESTART_COUNT + 1))
    log "${RED}❌ Скрипт упал! Код выхода: $EXIT_CODE${NC}"
    log "${YELLOW}🔄 Перезапуск #$RESTART_COUNT через ${RESTART_DELAY}с...${NC}"
    
    sleep $RESTART_DELAY
done

log "${GREEN}✅ Завершено${NC}"
