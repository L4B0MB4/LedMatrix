#!/usr/bin/env python3
"""Show the time and date on an RGB LED matrix (Adafruit RGB Matrix Bonnet).

Uses the hzeller/rpi-rgb-led-matrix Python bindings. Run as root (the
systemd service does this); the library drops to the 'daemon' user after
it has set up the GPIO.
"""

import argparse
import os
import signal
import sys
import time

from rgbmatrix import RGBMatrix, RGBMatrixOptions, graphics

# Fonts from rpi-rgb-led-matrix/fonts, largest first. The clock picks the
# biggest one that fits the panel.
TIME_FONTS = ["10x20", "9x18", "9x15", "8x13", "7x13B", "7x13", "6x13B", "6x10", "5x8", "5x7", "4x6"]
DATE_FONTS = ["6x10", "6x9", "5x8", "5x7", "4x6"]
GAP = 2  # pixels between the time line and the date line


def parse_color(text):
    try:
        r, g, b = (int(v) for v in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("colour must look like 255,120,0")
    return graphics.Color(r, g, b)


def parse_args():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--rows", type=int, default=32, help="panel height in pixels (default 32)")
    p.add_argument("--cols", type=int, default=64, help="panel width in pixels (default 64)")
    p.add_argument("--brightness", type=int, default=60, help="1-100 (default 60)")
    p.add_argument("--gpio-mapping", default="adafruit-hat",
                   help="adafruit-hat, or adafruit-hat-pwm if GPIO4 and GPIO18 are bridged")
    p.add_argument("--slowdown", type=int, default=2,
                   help="GPIO slowdown; raise it if the picture flickers or shows garbage (default 2)")
    p.add_argument("--time-format", default="%H:%M:%S",
                   help="strftime format for the time line (default %%H:%%M:%%S)")
    p.add_argument("--short-time-format", default="%H:%M",
                   help="used when the time format does not fit the panel (default %%H:%%M)")
    p.add_argument("--date-format", default="%a %d.%m.%y",
                   help="strftime format for the date line (default '%%a %%d.%%m.%%y')")
    p.add_argument("--short-date-format", default="%d.%m.",
                   help="used when the date format does not fit the panel (default %%d.%%m.)")
    p.add_argument("--time-color", type=parse_color, default="255,140,0", help="r,g,b")
    p.add_argument("--date-color", type=parse_color, default="0,120,255", help="r,g,b")
    p.add_argument("--font-dir", default=os.environ.get("LEDCLOCK_FONT_DIR", "/opt/rpi-rgb-led-matrix/fonts"),
                   help="folder with the .bdf fonts")
    return p.parse_args()


def text_width(font, text):
    return sum(max(font.CharacterWidth(ord(c)), 0) for c in text)


def load_fonts(font_dir, names):
    fonts = []
    for name in names:
        path = os.path.join(font_dir, name + ".bdf")
        if os.path.exists(path):
            f = graphics.Font()
            f.LoadFont(path)
            fonts.append((name, f))
    if not fonts:
        sys.exit(f"No fonts found in {font_dir}. Set --font-dir to rpi-rgb-led-matrix/fonts.")
    return fonts


def pick_layout(args, time_fonts, date_fonts):
    """Choose the time format and fonts so both lines fit on the panel."""
    # A sample with the widest digits, so the layout never changes while running.
    sample = time.struct_time((2026, 12, 30, 20, 58, 58, 3, 364, 0))
    max_w = args.cols - 2

    def first_fit(formats, fonts, max_h):
        for fmt in formats:
            text = time.strftime(fmt, sample)
            for _, f in fonts:
                if text_width(f, text) <= max_w and f.height <= max_h:
                    return fmt, f
        return formats[-1], fonts[-1][1]

    date_fmt, date_font = first_fit(
        [args.date_format, args.short_date_format], date_fonts, args.rows // 3)
    time_fmt, time_font = first_fit(
        [args.time_format, args.short_time_format], time_fonts, args.rows - date_font.height - GAP)
    return time_fmt, time_font, date_fmt, date_font


def main():
    args = parse_args()

    # Load fonts before creating the matrix: afterwards the process runs as
    # 'daemon' and may no longer be able to read the font folder.
    time_fmt, time_font, date_fmt, date_font = pick_layout(
        args, load_fonts(args.font_dir, TIME_FONTS), load_fonts(args.font_dir, DATE_FONTS))

    options = RGBMatrixOptions()
    options.rows = args.rows
    options.cols = args.cols
    options.chain_length = 1
    options.parallel = 1
    options.hardware_mapping = args.gpio_mapping
    options.gpio_slowdown = args.slowdown
    options.brightness = args.brightness
    matrix = RGBMatrix(options=options)
    canvas = matrix.CreateFrameCanvas()

    # Centre the two lines vertically as one block.
    block = time_font.height + GAP + date_font.height
    top = (args.rows - block) // 2
    time_y = top + time_font.baseline
    date_y = top + time_font.height + GAP + date_font.baseline

    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    last = None
    while running:
        now = time.localtime()
        time_text = time.strftime(time_fmt, now)
        date_text = time.strftime(date_fmt, now)
        if (time_text, date_text) != last:
            last = (time_text, date_text)
            canvas.Clear()
            x = (args.cols - text_width(time_font, time_text)) // 2
            graphics.DrawText(canvas, time_font, x, time_y, args.time_color, time_text)
            x = (args.cols - text_width(date_font, date_text)) // 2
            graphics.DrawText(canvas, date_font, x, date_y, args.date_color, date_text)
            canvas = matrix.SwapOnVSync(canvas)
        time.sleep(0.05)

    matrix.Clear()


if __name__ == "__main__":
    main()
