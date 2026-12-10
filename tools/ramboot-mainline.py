#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
ramboot-mainline.py — залить образ mainline-ядра в ОЗУ TS-7022 и запустить его.
ramboot-mainline.py — upload a mainline kernel image to TS-7022 RAM and run it.

    python3 ramboot-mainline.py loader.bin [/dev/ttyUSB0] [--log FILE] [--secs N]
                                       [--start OFFSET] [--run-only]

Что делает / What it does:
  1. ловит приглашение <RealTek> (Esc во время загрузки) или использует текущее;
     catches the <RealTek> prompt (Esc during boot) or uses the current one;
  2. AUTOBURN 0 — чтобы загрузчик не полез во флеш сам;
  3. XMOD 82000000 <len> кусками по 512 КиБ (~25 мин на 5.8 МБ);
     XMOD in 512 KiB chunks (~25 min for 5.8 MiB);
  4. сверяет первые и последние байты в ОЗУ командой DB;
     verifies the first and last bytes in RAM with DB;
  5. J 82000000 и пишет консоль в файл (--log), по умолчанию
     ~/ts7022-mainline/logs/ramboot-mainline-<дата>.txt.

--run-only пропускает передачу и сразу сверяет ОЗУ и запускает образ —
полезно, когда заливка уже прошла, а сверка/запуск не удались.
--run-only skips the upload and goes straight to verify + run.

Флеш НЕ трогается: образ живёт только в ОЗУ, после сброса питания
роутер грузится как раньше. / Flash is untouched: the image lives in RAM only.

Основано на flash-uart-ts7022.py (тот же загрузчик, тот же XMODEM-отправитель).
"""
import os
import re
import sys
import time

try:
    import serial
except ImportError:
    sys.exit("нужен pyserial / pyserial required:  pip install pyserial")

BAUD = 38400
LOAD_ADDR = 0x82000000   # куда кладём loader / where the loader goes
CHUNK = 512 * 1024       # размер куска XMOD / XMOD chunk size


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def crc16(data, _t=[]):
    if not _t:
        for b in range(256):
            c = b << 8
            for _ in range(8):
                c = ((c << 1) ^ 0x1021) if c & 0x8000 else c << 1
            _t.append(c & 0xFFFF)
    c = 0
    for b in data:
        c = ((c << 8) & 0xFFFF) ^ _t[((c >> 8) ^ b) & 0xFF]
    return c


class Bootloader:
    def __init__(self, dev):
        self.p = serial.Serial(dev, BAUD, timeout=0.5)

    def drain(self, quiet, limit):
        buf, last, start = b"", time.time(), time.time()
        while time.time() - last < quiet and time.time() - start < limit:
            c = self.p.read(4096)
            if c:
                buf += c
                last = time.time()
        return buf

    def prompt(self):
        self.p.reset_input_buffer()
        self.p.write(b"\r\n")
        time.sleep(1.5)
        return b"<RealTek>" in self.p.read(512)

    def wait_prompt(self, timeout=40):
        """Ждать <RealTek>, подталкивая консоль переводом строки.
        Wait for <RealTek>, nudging the console with a newline."""
        buf, end, last = b"", time.time() + timeout, 0.0
        while time.time() < end:
            if time.time() - last > 2:
                self.p.write(b"\r\n")
                last = time.time()
            c = self.p.read(512)
            if c:
                buf = (buf + c)[-2000:]
                if b"<RealTek>" in buf:
                    self.drain(0.5, 3)
                    return True
        return False

    def abort_xmod(self):
        """Прервать подвисший приём XMODEM (CAN-байты).
        Break a stuck XMODEM receive with CAN bytes."""
        self.p.write(b"\x18" * 12)
        time.sleep(0.4)
        self.p.write(b"\r\n")
        time.sleep(0.4)
        self.drain(0.5, 3)

    def catch(self, timeout=90):
        log("жду загрузчик: перезагрузите роутер / power-cycle the router now")
        self.p.reset_input_buffer()
        buf, end = b"", time.time() + timeout
        while time.time() < end:
            self.p.write(b"\x1b")
            time.sleep(0.15)
            buf = (buf + self.p.read(256))[-3000:]
            if b"<RealTek>" in buf:
                time.sleep(0.5)
                self.drain(1, 5)
                return True
        return False

    def cmd(self, line, timeout, until=()):
        self.p.reset_input_buffer()
        self.p.write((line + "\r\n").encode())
        buf, end = b"", time.time() + timeout
        while time.time() < end:
            c = self.p.read(4096)
            if not c:
                continue
            buf += c
            if any(u in buf for u in until):
                time.sleep(0.5)
                buf += self.p.read(4096)
                break
        return buf

    def xmodem(self, data, addr):
        length = len(data)
        buf = b""
        for attempt in range(1, 4):
            self.p.reset_input_buffer()
            self.p.write(f"XMOD {addr:x} {length:X}\r\n".encode())
            buf, end = b"", time.time() + 25
            while time.time() < end and b"Load address" not in buf:
                buf += self.p.read(64)
            if b"Load address" in buf:
                break
            log(f"!! загрузчик не ответил на XMOD (попытка {attempt}/3)")
            self.abort_xmod()
            self.wait_prompt(20)
        if b"Load address" not in buf:
            return False
        time.sleep(0.6)
        self.p.reset_input_buffer()
        mode, end = None, time.time() + 40
        while time.time() < end and not mode:
            b = self.p.read(1)
            mode = {b"C": "crc", b"\x15": "sum"}.get(b)
        if not mode:
            log("!! приёмник не запросил передачу")
            return False

        seq, i, junk, fails, t0 = 1, 0, 0, 0, time.time()
        total = len(data) // 1024
        while i < len(data):
            chunk = data[i:i + 1024]
            tail = (bytes([sum(chunk) & 0xFF]) if mode == "sum"
                    else crc16(chunk).to_bytes(2, "big"))
            self.p.write(bytes([2, seq & 0xFF, 255 - (seq & 0xFF)]) + chunk + tail)
            self.p.flush()
            ans, end = b"", time.time() + 5
            while time.time() < end and not ans:
                ans = self.p.read(1)
            if ans == b"\x06":
                seq, i, junk, fails = seq + 1, i + 1024, 0, 0
                if (i // 1024) % 512 == 0:
                    log(f"  {i // 1024}/{total} КиБ, {time.time() - t0:.0f} с")
            elif ans in (b"\x15", b""):
                fails += 1
                if fails in (3, 8):
                    log(f"!! пакет {i // 1024}: нет ACK ({fails} попыток подряд)")
                if fails >= 12:
                    log(f"!! приёмник замолчал на пакете {i // 1024} — нужен новый XMOD")
                    return False
                continue
            elif ans == b"C":
                mode = "crc"
            else:
                junk += 1
                if junk > 8:
                    log(f"!! рассинхрон на пакете {seq}")
                    return False
                time.sleep(0.3)
                self.p.reset_input_buffer()
        for _ in range(6):
            self.p.write(b"\x04")
            end = time.time() + 5
            while time.time() < end:
                if self.p.read(1) == b"\x06":
                    log(f"XMODEM OK за {time.time() - t0:.0f} с")
                    return True
        log("!! EOT не подтверждён")
        return False

    def read_mem(self, addr, n):
        """DB <addr> <len> — вернуть (сырой вывод, разобранные байты).

        Загрузчик печатает шапку с номерами колонок и затем строки вида
        "82000000: 00 90 80 40 ...  ...@".  Ждём шапку, а потом — приглашение
        в конце вывода: эхо команды тоже содержит "<RealTek>", поэтому
        останавливаемся только на приглашении в конце буфера.
        Длина в DB — десятичная (проверено: "DB 82000000 20" печатает
        20 байт, а не 0x20).
        """
        self.p.reset_input_buffer()
        self.p.write(f"DB {addr:x} {n}\r\n".encode())
        r, end = b"", time.time() + 8
        while time.time() < end:
            c = self.p.read(4096)
            if not c:
                continue
            r += c
            if b"[Addr]" in r and re.search(rb"<RealTek>\s*$", r):
                break
        out = b""
        for m in re.finditer(rb"([0-9a-fA-F]{8}):\s+((?:[0-9a-fA-F]{2} )*[0-9a-fA-F]{2})",
                             r):
            out += bytes.fromhex(m.group(2).decode())
        return r, out


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    img = open(args[0], "rb").read()
    dev = args[1] if len(args) > 1 else "/dev/ttyUSB0"

    logfile = None
    secs = 900
    start_off = 0
    run_only = "--run-only" in sys.argv[1:]
    for i, a in enumerate(sys.argv[1:]):
        if a == "--log" and i + 2 <= len(sys.argv[1:]):
            logfile = sys.argv[2 + i]
        if a == "--secs":
            secs = int(sys.argv[2 + i])
        if a == "--start":
            start_off = int(sys.argv[2 + i], 0)

    n = len(img)
    img += b"\x1a" * (-n % 1024)
    log(f"образ {args[0]}: {n} Б (0x{n:X}) -> {LOAD_ADDR:#x}..{LOAD_ADDR + n:#x}")

    bl = Bootloader(dev)
    if not bl.prompt() and not bl.catch():
        sys.exit("нет приглашения <RealTek> / no bootloader prompt")
    log("загрузчик на связи")
    if not run_only:
        r = bl.cmd("AUTOBURN 0", 5, until=(b"AutoBurning=0",))
        if b"AutoBurning=0" not in r:
            log("(AUTOBURN 0 не подтвердился — продолжаю)")

    t0 = time.time()
    parts = [img[o:o + CHUNK] for o in range(0, len(img), CHUNK)]
    if run_only:
        log("--run-only: образ уже в ОЗУ, передача пропущена")
        parts = []
    if start_off:
        skip = start_off // CHUNK
        parts = parts[skip:]
        log(f"возобновление с {LOAD_ADDR + start_off:#x} (кусок {skip + 1})")
    for k, part in enumerate(parts, 1):
        base = LOAD_ADDR + start_off + (k - 1) * CHUNK
        for attempt in range(1, 4):
            log(f"часть {k}/{len(parts)}: XMOD {base:x} "
                f"{len(part):X}, попытка {attempt}")
            if bl.xmodem(part, base):
                break
            bl.abort_xmod()
            bl.wait_prompt(20)
        else:
            sys.exit(f"часть {k} не передалась / chunk {k} failed; "
                     f"продолжить: --start {start_off + (k - 1) * CHUNK:#x}")
        bl.wait_prompt(40)
    if not run_only:
        log(f"передача заняла {(time.time() - t0) / 60:.0f} мин")

    time.sleep(1.5)
    bl.drain(1, 5)

    head_raw, head = bl.read_mem(LOAD_ADDR, 16)
    tail_raw, tail = bl.read_mem(LOAD_ADDR + n - 16, 16)
    log(f"ОЗУ {LOAD_ADDR:#x}: {head.hex(' ') or head_raw.strip()!r}")
    log(f"ОЗУ {LOAD_ADDR + n - 16:#x}: {tail.hex(' ') or tail_raw.strip()!r}")
    if (len(head) != 16 or len(tail) != 16
            or head != img[:16] or tail != img[n - 16:n]):
        log("!! содержимое ОЗУ не совпало с образом — НЕ запускаю")
        log(f"   ожидалось {img[:16].hex(' ')} / {img[n - 16:n].hex(' ')}")
        log(f"   сырой вывод DB: {head_raw!r} / {tail_raw!r}")
        return 1
    log("сверка ОЗУ с образом: совпало")

    if not logfile:
        logfile = os.path.expanduser(
            "~/ts7022-mainline/logs/ramboot-mainline-"
            + time.strftime("%Y-%m-%d_%H-%M") + ".txt")
    os.makedirs(os.path.dirname(logfile), exist_ok=True)
    log(f"J {LOAD_ADDR:x} — запуск, консоль в {logfile} ({secs} с)")
    bl.p.reset_input_buffer()
    bl.p.write(f"J {LOAD_ADDR:x}\r\n".encode())
    with open(logfile, "wb") as f:
        f.write(f"# {args[0]} {n} байт, старт {time.strftime('%H:%M:%S')}\n".encode())
        end, last = time.time() + secs, time.time()
        while time.time() < end:
            c = bl.p.read(4096)
            if c:
                f.write(c)
                f.flush()
                last = time.time()
                sys.stdout.write(c.decode("utf-8", "replace"))
                sys.stdout.flush()
            elif time.time() - last > 60:
                break
    log(f"конец записи консоли: {logfile}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
