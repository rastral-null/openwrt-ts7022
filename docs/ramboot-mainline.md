# Ram-загрузка mainline-ядра на TS-7022 (без записи во флеш)

Скрипт `tools/ramboot-mainline.py` заливает готовый образ в ОЗУ по UART,
запускает его командой `J` и пишет консоль в файл. Флеш при этом не
меняется: после сброса питания роутер грузится как раньше.

Зачем это нужно: проверить фундамент mainline-порта (встроенный DTB,
INTC на 64 входа, два банка GPIO, SPI-контроллер и распознавание
SPI NOR) до того, как трогать флеш.

## Что нужно

- USB-UART на CP210x, `/dev/ttyUSB0`, 38400 8N1.
- Загрузчик `<RealTek>` — либо уже в консоли, либо скрипт поймает его
  сам, если перезагрузить роутер при запущенном скрипте.
- Готовый образ `ramboot-rtl8197f-mainline.bin` (lzma-loader + LZMA-ядро
  + встроенный DTB + минимальный initramfs).

## Запуск

```sh
python3 tools/ramboot-mainline.py \
  ~/ts7022-mainline/ramboot-mainline/ramboot-rtl8197f-mainline.bin \
  /dev/ttyUSB0 \
  --log ~/ts7022-mainline/logs/ramboot-mainline-$(date +%Y-%m-%d_%H-%M).txt
```

Скрипт делает следующее:

1. ловит приглашение `<RealTek>` (Esc во время загрузки) или использует
   текущее;
2. `AUTOBURN 0` — чтобы загрузчик не полез во флеш сам;
3. `XMOD 82000000 <len>` кусками по 512 КиБ, с ожиданием приглашения
   между кусками;
4. сверяет первые и последние 16 байт в ОЗУ командой `DB`;
5. `J 82000000` и пишет консоль в файл.

Передача идёт ~3.7 КБ/с, то есть около 26 минут на 5.8 МБ. Если сессия
оборвалась на середине, передачу можно продолжить с нужного смещения:

```sh
python3 tools/ramboot-mainline.py <образ> /dev/ttyUSB0 --start 0x180000
```

## Что смотреть в консоли

`/init` печатает готовый отчёт. Ключевые строки:

- `TRANSERV TS-7022` и `transerv,ts7022` — встроенный DTB подхватился;
- `sched_clock: 32 bits at 500MHz` — HPT считается от `cpuclk` 1 ГГц;
- `/proc/interrupts` — 64 входа INTC, `SOC 9 ttyS0` на своём IRQ;
- `gpiochip0`/`gpiochip1` — два банка по 32 линии;
- `spi-nor spi0.0` + `Creating N MTD partitions` — флеш XM25QH128C
  опознан по JEDEC ID, разделы из DTB применились.

Выход из шелла — `poweroff -f` или сброс питания.

## Ограничения

- TFTP в консоли загрузчика нет: в таблице команд только
  `DB/DW/EB/EW/CMP/IPCONFIG/MEMCPY/AUTOBURN/LOADADDR/J/REBOOT/FLI/FLR/FLW/…/XMOD/T/ETH/CPUCLK/CP0/ERASE…`.
  TFTP-клиент в прошивке есть, но он завязан на заводской autoburn-путь,
  а тот пишет во флеш.
- Команды без полных аргументов могут подвесить консоль, поэтому
  «пробные» команды вроде `tftp` отправлять не нужно.

## Как собран образ

1. `make ARCH=mips O=/tmp/kb-8197f vmlinux` (конфиг — `32r2el_defconfig`
   плюс `MACH_REALTEK_RTL8197F`, `BUILTIN_DTB_ALL=y`,
   `INITRAMFS_SOURCE=/tmp/ramboot-initramfs`).
2. `objcopy -O binary vmlinux vmlinux.bin` → 15.8 МБ, грузится в
   `0x80100000`.
3. `lzma e -lc1 -lp2 -pb2` → ~5.8 МБ.
4. lzma-loader из OpenWrt собирается с `LOADADDR=0x80100000`,
   `LZMA_TEXT_START=0x82000000`, `LOADER_DATA=<lzma-ядро>`; в `loader.c`
   локально обнуляются `a0..a3` перед прыжком в ядро, иначе mainline
   принимает `a0 == -2` за UHI и подменяет встроенный DTB мусорным
   указателем.
