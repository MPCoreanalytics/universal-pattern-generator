# -*- coding: utf-8 -*-
"""
app_logger.py - Centralne logowanie aplikacji Universal Pattern Generator
==========================================================================
Konfiguruje jeden logger 'upg' (Universal Pattern Generator) używany
przez wszystkie moduły aplikacji.

Logi trafiają równolegle do:
  - pliku  app.log  (rotacja: max 2 MB, 3 kopie zapasowe, kodowanie UTF-8)
  - stderr          (tylko WARNING i wyżej, żeby nie zaśmiecać konsoli)

Użycie w każdym module:
    from app_logger import get_logger
    log = get_logger(__name__)

    log.debug("szczegóły debugowania")
    log.info("informacja o stanie")
    log.warning("ostrzeżenie")
    log.error("błąd, ale aplikacja działa dalej")
    log.exception("błąd z pełnym traceback (wewnątrz bloku except)")
"""
import logging
import os
from logging.handlers import RotatingFileHandler

_LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.log")
_MAX_BYTES = 2 * 1024 * 1024   # 2 MB na plik
_BACKUP_COUNT = 3               # app.log + app.log.1 + app.log.2 + app.log.3
_LOGGER_NAME = "upg"

_initialized = False


def _setup():
    global _initialized
    if _initialized:
        return
    _initialized = True

    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(logging.DEBUG)

    fmt = logging.Formatter(
        fmt="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # --- plik (DEBUG i wyżej) ---
    try:
        fh = RotatingFileHandler(
            _LOG_FILE,
            maxBytes=_MAX_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
        )
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    except OSError as exc:
        # Nie przerywamy startu aplikacji gdy nie można pisać do pliku
        print(f"[app_logger] Nie można otworzyć pliku logu: {exc}")

    # --- stderr (WARNING i wyżej) ---
    sh = logging.StreamHandler()
    sh.setLevel(logging.WARNING)
    sh.setFormatter(fmt)
    logger.addHandler(sh)

    logger.info("=" * 60)
    logger.info("Universal Pattern Generator - start sesji")
    logger.info("Plik logu: %s", _LOG_FILE)
    logger.info("=" * 60)


def get_logger(name: str = "") -> logging.Logger:
    """Zwraca logger w przestrzeni nazw 'upg.<name>'.

    Wywołanie _setup() jest idempotentne - bezpieczne przy wielokrotnym imporcie.
    """
    _setup()
    if name:
        return logging.getLogger(f"{_LOGGER_NAME}.{name}")
    return logging.getLogger(_LOGGER_NAME)
