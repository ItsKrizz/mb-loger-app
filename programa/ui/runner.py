"""
Пуска един от логерите (mb_logger.py, egs_logger.py ...) БЕЗ ПРОМЯНА, като отделен процес.
Добавя само едно: команда за спиране през stdin (както Ctrl+C), за да може логерът
да затвори адаптера нормално (finally: j.close()).

    python runner.py <скрипт.py> [аргументите на скрипта]

Спира се с ред "stop" на stdin, или когато прозорецът (сървърът) се затвори.
"""
import _thread
import os
import runpy
import signal
import sys
import threading


def _watch_stdin():
    try:
        for line in sys.stdin:
            if line.strip() == "stop":
                break
    except Exception:
        pass
    # "stop" или затворен сървър -> същото като Ctrl+C в черния прозорец
    _thread.interrupt_main()


def main():
    if len(sys.argv) < 2:
        sys.exit("runner.py <скрипт.py> [аргументи]")
    script = os.path.abspath(sys.argv[1])
    sys.argv = [script] + sys.argv[2:]
    sys.path.insert(0, os.path.dirname(script))
    # ако Ctrl+C е бил изключен от родителя, interrupt_main() не прави нищо - връщаме нормалното поведение
    signal.signal(signal.SIGINT, signal.default_int_handler)
    threading.Thread(target=_watch_stdin, daemon=True).start()
    try:
        runpy.run_path(script, run_name="__main__")
    except KeyboardInterrupt:
        print("\nСпряно.")


if __name__ == "__main__":
    main()
