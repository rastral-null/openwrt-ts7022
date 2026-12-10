#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
serial-log.py — писать всё, что приходит с консоли TS-7022, в файл.

    python3 serial-log.py [/dev/ttyUSB0] [--log FILE] [--secs N]

Нужен, когда ядро запускается не скриптом, а изнутри устройства (kexec,
reboot): порт открыт только на чтение, ничего не отправляется, поэтому
логируется и загрузка OpenWrt, и переход в mainline-ядро.

Остановка: Ctrl-C или истечение --secs (0 — бесконечно).
"""
import argparse
import os
import sys
import time

try:
    import serial
except ImportError:
    sys.exit("нужен pyserial / pyserial required:  pip install pyserial")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port", nargs="?", default="/dev/ttyUSB0")
    ap.add_argument("--baud", type=int, default=38400)
    ap.add_argument("--log", default=None)
    ap.add_argument("--secs", type=int, default=0,
                    help="0 — писать до Ctrl-C")
    args = ap.parse_args()

    path = args.log or os.path.expanduser(
        "~/ts7022-mainline/logs/serial-%s.txt" % time.strftime("%Y-%m-%d_%H-%M"))
    os.makedirs(os.path.dirname(path), exist_ok=True)

    def open_port():
        return serial.Serial(args.port, args.baud, timeout=0.5)

    ser = open_port()
    print("%s лог: %s" % (time.strftime("%H:%M:%S"), path), flush=True)

    deadline = time.time() + args.secs if args.secs else None
    total = 0
    fails = 0
    with open(path, "wb", buffering=0) as fh:
        try:
            while deadline is None or time.time() < deadline:
                try:
                    data = ser.read(4096)
                    fails = 0
                except serial.SerialException:
                    # CP210x иногда рапортует готовность без данных, а при
                    # переподключении USB порт пропадает совсем. Не выходим:
                    # ждём, пока устройство вернётся, и открываем заново.
                    fails += 1
                    time.sleep(0.2)
                    if fails < 3 and os.path.exists(args.port):
                        continue
                    fails = 0
                    try:
                        ser.close()
                    except Exception:
                        pass
                    while (deadline is None or time.time() < deadline) \
                            and not os.path.exists(args.port):
                        time.sleep(0.5)
                    try:
                        ser = open_port()
                    except (serial.SerialException, OSError):
                        time.sleep(0.5)
                    continue
                if data:
                    fh.write(data)
                    total += len(data)
        except KeyboardInterrupt:
            pass
        finally:
            try:
                ser.close()
            except Exception:
                pass

    print("%s байт: %d" % (time.strftime("%H:%M:%S"), total), flush=True)


if __name__ == "__main__":
    main()
