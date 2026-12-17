#!/usr/bin/env python3
"""Show the time on an RGB LED matrix (Adafruit RGB Matrix Bonnet), with a
headphones icon or the date below it. Messages with text and emojis can be
sent through a small HTTP API (see api.py); they take over the panel for a
while and then the clock comes back.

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

from messages import EmojiRenderer, Message, text_width

# Fonts from rpi-rgb-led-matrix/fonts, largest first. The clock picks the
# biggest one that fits the panel.
TIME_FONTS = ["10x20", "9x18", "9x15", "8x13", "7x13B", "7x13", "6x13B", "6x10", "5x8", "5x7", "4x6"]
DATE_FONTS = ["6x10", "6x9", "5x8", "5x7", "4x6"]
GAP = 2  # pixels between the time line and the line below it

# Pixel art for --bottom headphones ('#' = lit), 6 pixels tall on a 32-row
# panel and scaled up on taller ones.
HEADPHONES = [
    "..#####..",
    ".#.....#.",
    "#.......#",
    "##.....##",
    "##.....##",
    "##.....##",
]


def parse_color(text):
    try:
        r, g, b = (int(v) for v in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("colour must look like 255,120,0")
    return (r, g, b)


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
    p.add_argument("--bottom", choices=["headphones", "date"], default="headphones",
                   help="what to show below the time (default headphones)")
    p.add_argument("--time-color", type=parse_color, default="255,140,0", help="r,g,b")
    p.add_argument("--date-color", type=parse_color, default="0,120,255", help="r,g,b")
    p.add_argument("--icon-color", type=parse_color, default="0,120,255", help="r,g,b")
    p.add_argument("--api-port", type=int, default=8080,
                   help="port for the message API and web page, 0 to turn it off (default 8080)")
    p.add_argument("--api-host", default="0.0.0.0", help="address the API listens on (default all)")
    p.add_argument("--message-color", type=parse_color, default="255,255,255",
                   help="default colour for messages, r,g,b")
    p.add_argument("--message-seconds", type=float, default=15,
                   help="default time a message is shown (default 15)")
    p.add_argument("--font-dir", default=os.environ.get("LEDCLOCK_FONT_DIR", "/opt/rpi-rgb-led-matrix/fonts"),
                   help="folder with the .bdf fonts")
    return p.parse_args()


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


def icon_scale(args):
    """1 on a 32-row panel, 2 on a 64-row one; 0 if the icon does not fit."""
    scale = max(1, args.rows // 32)
    while scale and (len(HEADPHONES) * scale > args.rows // 2
                     or len(HEADPHONES[0]) * scale > args.cols - 2):
        scale -= 1
    return scale


def draw_icon(canvas, bitmap, x0, y0, scale, color):
    for y, row in enumerate(bitmap):
        for x, ch in enumerate(row):
            if ch == "#":
                for dy in range(scale):
                    for dx in range(scale):
                        canvas.SetPixel(x0 + x * scale + dx, y0 + y * scale + dy, *color)


def pick_layout(args, time_fonts, date_fonts, bottom_height=None):
    """Choose the time format and fonts so both lines fit on the panel.

    bottom_height: pixels taken by an icon below the time; None means the
    date is shown there instead.
    """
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
    if bottom_height is None:
        bottom_height = date_font.height
    time_fmt, time_font = first_fit(
        [args.time_format, args.short_time_format], time_fonts, args.rows - bottom_height - GAP)
    return time_fmt, time_font, date_fmt, date_font


def main():
    args = parse_args()

    scale = icon_scale(args) if args.bottom == "headphones" else 0
    if args.bottom == "headphones" and scale < 1:
        print("Panel too small for the headphones icon, showing the date instead.", file=sys.stderr)
    icon_h = len(HEADPHONES) * scale if scale else None

    # Load fonts before creating the matrix: afterwards the process runs as
    # 'daemon' and may no longer be able to read the font folder.
    time_fonts = load_fonts(args.font_dir, TIME_FONTS)
    time_fmt, time_font, date_fmt, date_font = pick_layout(
        args, time_fonts, load_fonts(args.font_dir, DATE_FONTS), icon_h)
    bottom_h = icon_h if icon_h else date_font.height
    time_color = graphics.Color(*args.time_color)
    date_color = graphics.Color(*args.date_color)

    api = None
    if args.api_port:
        # Messages use the biggest font that fits, with emojis a bit smaller.
        msg_font = next((f for _, f in time_fonts if f.height <= args.rows - 2), time_fonts[-1][1])
        emojis = EmojiRenderer(max(5, min(args.rows - 2, round(msg_font.height * 0.8))))

        def prepare(text, color, seconds):
            return Message(text, color, seconds, msg_font, emojis, args.cols, args.rows)

        from api import Api
        api = Api(args.api_host, args.api_port, prepare, args.message_color, args.message_seconds)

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
    if api:
        api.start()

    # Centre the two lines vertically as one block.
    block = time_font.height + GAP + bottom_h
    top = (args.rows - block) // 2
    time_y = top + time_font.baseline
    bottom_top = top + time_font.height + GAP
    date_y = bottom_top + date_font.baseline
    icon_x = (args.cols - len(HEADPHONES[0]) * scale) // 2

    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    last = None
    message = None
    while running:
        if api:
            if api.clear.is_set():
                api.clear.clear()
                message, last = None, None
            if message is None:
                message = api.next_message()
        if message:
            t = time.monotonic()
            if message.done(t):
                message, last = None, None  # next message, or redraw the clock
                continue
            canvas.Clear()
            message.draw(canvas, t)
            canvas = matrix.SwapOnVSync(canvas)
            time.sleep(0.02)
            continue

        now = time.localtime()
        time_text = time.strftime(time_fmt, now)
        date_text = time.strftime(date_fmt, now)
        if (time_text, date_text) != last:
            last = (time_text, date_text)
            canvas.Clear()
            x = (args.cols - text_width(time_font, time_text)) // 2
            graphics.DrawText(canvas, time_font, x, time_y, time_color, time_text)
            if icon_h:
                draw_icon(canvas, HEADPHONES, icon_x, bottom_top, scale, args.icon_color)
            else:
                x = (args.cols - text_width(date_font, date_text)) // 2
                graphics.DrawText(canvas, date_font, x, date_y, date_color, date_text)
            canvas = matrix.SwapOnVSync(canvas)
        time.sleep(0.05)

    matrix.Clear()


if __name__ == "__main__":
    main()
