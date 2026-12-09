"""Скачивание данных грейдера из API окнами по времени."""

import logging
from datetime import datetime, timedelta

import requests

import config

log = logging.getLogger(__name__)

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def iter_windows(start, end, window_days):
    """Отдает пары (начало, конец) окнами по window_days суток."""
    # Защита от нуля и отрицательных: при 0 шаг не двигает дату и while крутится
    # вечно, при минусе дата уезжает назад и цикл тоже не заканчивается.
    if window_days < 1:
        raise ValueError(f"window_days должен быть не меньше 1, получено {window_days}")

    current = datetime.strptime(start, TIME_FORMAT)
    finish = datetime.strptime(end, TIME_FORMAT)
    step = timedelta(days=window_days)

    while current < finish:
        window_end = min(current + step, finish)
        yield current, window_end
        current = window_end


def fetch_window(window_start, window_end):
    """Скачивает одно окно и возвращает список записей."""
    params = {
        "client": config.API_CLIENT,
        "client_key": config.API_CLIENT_KEY,
        "start": window_start.strftime(TIME_FORMAT),
        "end": window_end.strftime(TIME_FORMAT),
    }
    response = requests.get(config.API_URL, params=params, timeout=120)

    if response.status_code != 200:
        raise RuntimeError(f"API вернул {response.status_code}: {response.text[:200]}")

    # Дальше записи используются как список словарей: len(), перебор, convert(row).
    # Если придет не список (например, {"error": ...}) или не JSON, ошибка вылезет
    # в середине прогона, и будет непонятно, на каком окне. Проверяем формат сразу.
    try:
        records = response.json()
    except ValueError as error:
        raise RuntimeError(f"ответ не JSON: {error}") from error

    if not isinstance(records, list):
        raise RuntimeError(
            f"API вернул не список, а {type(records).__name__}: {str(records)[:200]}"
        )

    return records


def fetch_all(start=config.PERIOD_START, end=config.PERIOD_END,
              window_days=config.WINDOW_DAYS, stats=None):
    """Скачивает период окнами; ошибки отдельных окон логирует и продолжает.

    Если передан словарь stats, в него пишутся счетчики windows и failed -
    по ним main.py отличает полную выгрузку от неполной.
    """
    # fetch_all - генератор (yield), вернуть значение через return неудобно,
    # поэтому счетчики живут в словаре, который создает вызывающий код.
    if stats is None:
        stats = {"windows": 0, "failed": 0}

    for window_start, window_end in iter_windows(start, end, window_days):
        stats["windows"] += 1
        log.info("скачивание началось: %s — %s", window_start, window_end)
        started = datetime.now()
        try:
            records = fetch_window(window_start, window_end)
        except (requests.RequestException, RuntimeError) as error:
            # Одно упавшее окно не должно ронять двухчасовой прогон, но и терять
            # его молча нельзя: считаем в failed, main покажет это в итоге и в письме.
            stats["failed"] += 1
            log.error("скачивание не удалось: %s — %s: %s", window_start, window_end, error)
            continue
        elapsed = (datetime.now() - started).total_seconds()
        log.info(
            "скачивание завершилось: %s — %s, записей %d, %.1f с",
            window_start, window_end, len(records), elapsed,
        )
        yield records

    # Отдельная строка в лог: если что-то не скачалось, это должно быть видно
    # одной записью, а не искаться по всему файлу среди сообщений об окнах.
    if stats["failed"]:
        log.error("не скачано окон: %d из %d", stats["failed"], stats["windows"])