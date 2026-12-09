"""Точка входа: скачивает статистику грейдера и загружает ее в PostgreSQL."""

import argparse
import logging
from datetime import datetime

import aggregate
import api_client
import config
import notify
import sheets
from db import Database
from loader import load_records
from logging_setup import setup_logging

log = logging.getLogger("main")


def positive_int(value):
    """Проверяет --window-days: ноль и минус зациклили бы iter_windows.

    Такая же проверка стоит в api_client.iter_windows, но здесь она нужна ради
    понятного текста: argparse покажет его сразу, без трейсбека.
    """
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("размер окна должен быть больше нуля")
    return number


def parse_args():
    parser = argparse.ArgumentParser(description="Выгрузка статистики грейдера в PostgreSQL")
    parser.add_argument("--start", default=config.PERIOD_START, help="начало периода")
    parser.add_argument("--end", default=config.PERIOD_END, help="конец периода")
    parser.add_argument(
        "--window-days",
        type=positive_int,
        default=config.WINDOW_DAYS,
        help="размер окна в сутках",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    setup_logging()

    log.info("старт выгрузки: %s — %s, окно %d дн.", args.start, args.end, args.window_days)
    started = datetime.now()

    db = Database(**config.DB_CONFIG)
    totals = {"inserted": 0, "duplicates": 0, "invalid": 0}
    # windows считает только успешно полученные окна, а fetch_stats - все попытки
    # и неудачи. Без второй пары неполная выгрузка выглядела бы как полная.
    fetch_stats = {"windows": 0, "failed": 0}
    windows = 0

    try:
        for chunk in api_client.fetch_all(
            args.start, args.end, args.window_days, stats=fetch_stats
        ):
            windows += 1
            stats = load_records(db, chunk)
            for key, value in stats.items():
                totals[key] += value
            log.info(
                "окно %d: вставлено %d, дублей %d, отброшено %d",
                windows,
                stats["inserted"],
                stats["duplicates"],
                stats["invalid"],
            )
        log.info("расчет агрегатов за день")
        daily_rows = aggregate.daily_stats(db)
    finally:
        db.close()
    log.info("выгрузка агрегатов в Google Sheets")
    sheets_ok = sheets.upload(daily_rows)

    elapsed = (datetime.now() - started).total_seconds()
    log.info("загрузка в базу завершилась")
    # Неудачные окна пишем отдельной строкой с уровнем ERROR: это не мелочь,
    # а признак того, что данные в базе неполные.
    if fetch_stats["failed"]:
        log.error(
            "выгрузка неполная: не скачано окон %d из %d",
            fetch_stats["failed"],
            fetch_stats["windows"],
        )
    log.info(
        "итог: окон %d, неудачных %d, вставлено %d, дублей %d, отброшено %d, время %.0f с",
        fetch_stats["windows"],
        fetch_stats["failed"],
        totals["inserted"],
        totals["duplicates"],
        totals["invalid"],
        elapsed,
    )
    text = (
        "Выгрузка завершена.\n\n"
        f"Период: {args.start} – {args.end}\n"
        f"Окон: {fetch_stats['windows']}\n"
        f"Неудачных окон: {fetch_stats['failed']}\n"
        f"Вставлено строк: {totals['inserted']}\n"
        f"Дублей: {totals['duplicates']}\n"
        f"Отброшено: {totals['invalid']}\n"
        f"Google-таблица: {'обновлена' if sheets_ok else 'не обновлена'}\n"
        f"Время: {elapsed:.0f} с"
    )
    # Тема письма меняется, чтобы неполную выгрузку было видно в списке писем,
    # не открывая само письмо.
    if fetch_stats["failed"]:
        subject = "Выгрузка грейдера завершена с потерями"
    else:
        subject = "Выгрузка грейдера завершена"
    notify.send_report(subject, text)
    print(
        f"Готово. Окон: {fetch_stats['windows']}. Неудачных: {fetch_stats['failed']}. "
        f"Вставлено: {totals['inserted']}. "
        f"Дублей: {totals['duplicates']}. Отброшено: {totals['invalid']}. "
        f"Время: {elapsed:.0f} с."
    )


if __name__ == "__main__":
    main()