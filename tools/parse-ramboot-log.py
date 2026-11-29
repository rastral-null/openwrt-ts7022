#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
parse-ramboot-log.py — разобрать лог консоли ramboot-образа.
parse-ramboot-log.py — summarise a ramboot console log.

    python3 parse-ramboot-log.py ~/ts7022-mainline/logs/ramboot-<дата>.txt

Лог — это сырой поток с UART, поэтому в нём есть \r, backspace и эхо
команд. Скрипт вырезает отчёт, который печатает /init, раскладывает его
по разделам и в конце выдаёт короткий вердикт по ключевым пунктам.
/The log is a raw UART stream, so it contains \r, backspaces and command
echo. The script extracts the report printed by /init, prints it section
by section, and ends with a short verdict on the key bring-up items.
"""
import os
import re
import sys

ORDER = ["model", "compatible", "cmdline", "clocksource / sched_clock",
         "cpuinfo", "memory", "interrupts", "irqchips", "gpiochips", "mtd",
         "iomem"]

CHECKS = [
    ("built-in DTB picked up", r"TRANSERV TS-7022"),
    ("compatible matched", r"transerv,ts7022"),
    ("INTC probed", r"rtl8197f.*(intc|interrupt)|RTL8197F-ICTL"),
    ("HPT at 500 MHz", r"500\s*MHz|500000000"),
    ("two GPIO banks", r"gpiochip1"),
    ("SPI controller probed", r"sheipa|spi0"),
    ("SPI NOR detected", r"spi-nor.*(id|detected|found)|XM25QH"),
    ("MTD partitions", r"mtd\d"),
    ("no panic / oops", r"(?!)|^(?!.*(Kernel panic|Oops|Unable to handle))"),
    ("init reached the shell", r"end of ramboot report"),
]


def clean(raw):
    txt = raw.replace("\r", "")
    return re.sub(r"[^\n]\x08", "", txt)


def section(txt, name, nxt):
    m = re.search(r"--- %s\n(.*?)\n--- %s" % (re.escape(name), re.escape(nxt)),
                  txt, re.S)
    return m.group(1) if m else None


def show(title, body, limit):
    print("=" * 72)
    print(title)
    print("-" * 72)
    if body is None:
        print("(section missing)")
        return
    lines = [l for l in body.splitlines() if l.strip()]
    for line in lines[:limit]:
        print(line)
    if len(lines) > limit:
        print("... (%d more lines)" % (len(lines) - limit))


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)

    path = os.path.expanduser(sys.argv[1])
    txt = clean(open(path, "rb").read().decode("utf-8", "replace"))

    for i, name in enumerate(ORDER):
        nxt = ORDER[i + 1] if i + 1 < len(ORDER) else \
            "dmesg: spi / nor / mtd / flash"
        show(name, section(txt, name, nxt), 45)

    blocks = re.findall(r"--- (dmesg: [^\n]+)\n(.*?)(?=\n--- |\n=+ end of ramboot)",
                        txt, re.S)
    for title, body in blocks:
        show(title, body, 60)

    print("=" * 72)
    print("verdict")
    print("-" * 72)
    for label, pattern in CHECKS:
        if label.startswith("no panic"):
            ok = not re.search(r"Kernel panic|Oops|Unable to handle", txt)
        else:
            ok = re.search(pattern, txt, re.I) is not None
        print("%-26s %s" % (label + ":", "yes" if ok else "NO"))


if __name__ == "__main__":
    main()
