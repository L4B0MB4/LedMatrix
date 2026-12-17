#!/usr/bin/env python3
"""LED matrix clock (Adafruit RGB Matrix Bonnet).

Layout: the time in the top-left corner, a headphones icon in the top-right
corner, and below them an area for messages (text and emojis) sent through a
small HTTP API (see api.py).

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
# biggest one that fits.
FONTS = ["10x20", "9x18", "9x15", "8x13", "7x13B", "7x13", "6x13B", "6x10", "5x8", "5x7", "4x6"]
MARGIN = 1  # pixels kept free at the panel edges

# Pixel art for the top-right icon ('#' = lit), scaled up on 64-row panels.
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
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--rows", type=int, default=32, help="panel height in pixels (default 32)")
    p.add_argument("--cols", type=int, default=64, help="panel width in pixels (default 64)")
    p.add_argument("--brightness", type=int, default=60, help="1-100 (default 60)")
    p.add_argument("--gpio-mapping", default="adafruit-hat",
                   help="adafruit-hat, or adafruit-hat-pwm if GPIO4 and GPIO18 are bridged")
    p.add_argument("--slowdown", type=int, default=2,
                   help="GPIO slowdown; raise it if the picture flickers or shows garbage (default 2)")
    p.add_argument("--time-format", default="%H:%M:%S",
                   help="strftime format for the time (default %%H:%%M:%%S)")
    p.add_argument("--short-time-format", default="%H:%M",
                   help="used when the time format does not fit next to the icon (default %%H:%%M)")
    p.add_argument("--icon", choices=["headphones", "none"], default="headphones",
                   help="icon in the top-right corner (default headphones)")
    p.add_argument("--time-color", type=parse_color, default="255,140,0", help="r,g,b")
    p.add_argument("--icon-color", type=parse_color, default="0,120,255", help="r,g,b")
    p.add_argument("--api-port", type=int, default=8080,
                   help="port for the message API and web page, 0 to turn it off (default 8080)")
    p.add_argument("--api-host", default="0.0.0.0", help="address the API listens on (default all)")
    p.add_argument("--message-color", type=parse_color, default="255,255,255",
                   help="default colour for messages, r,g,b")
    p.add_argument("--message-seconds", type=float, default=15,
                   help="default time a message is shown, 0 = until replaced (default 15)")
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


def draw_icon(canvas, bitmap, x0, y0, scale, color):
    for y, row in enumerate(bitmap):
        for x, ch in enumerate(row):
            if ch == "#":
                for dy in range(scale):
                    for dx in range(scale):
                        canvas.SetPixel(x0 + x * scale + dx, y0 + y * scale + dy, *color)


class Layout:
    """Where everything goes. Time and icon share the top half; the rest of
    the panel below them is the message area."""

    def __init__(self, args, fonts):
        self.scale = max(1, args.rows // 32) if args.icon != "none" else 0
        self.icon_w = len(HEADPHONES[0]) * self.scale
        self.icon_h = len(HEADPHONES) * self.scale

        # Time: biggest font (and the long format if possible) that fits in
        # the top half, left of the icon. Sample with the widest digits.
        sample = time.struct_time((2026, 12, 30, 20, 58, 58, 3, 364, 0))
        room = args.cols - 2 * MARGIN - (self.icon_w + 2 if self.icon_w else 0)
        self.time_fmt, self.time_font = args.short_time_format, fonts[-1][1]
        for fmt in (args.time_format, args.short_time_format):
            text = time.strftime(fmt, sample)
            fit = next((f for _, f in fonts if text_width(f, text) <= room and f.height <= args.rows // 2), None)
            if fit:
                self.time_fmt, self.time_font = fmt, fit
                break
        self.time_x = MARGIN
        self.time_y = self.time_font.baseline  # font box starts at the top row

        # Icon: top-right, its bottom on the bottom of the digits.
        self.icon_x = args.cols - MARGIN - self.icon_w
        self.icon_y = max(0, self.time_y - self.icon_h)

        # Message area: everything below the time.
        self.area_top = self.time_font.height + 1
        self.area_h = args.rows - self.area_top
        self.msg_font = next((f for _, f in fonts if f.height <= self.area_h - 2), fonts[-1][1])
        self.emoji_h = max(5, min(self.area_h - 2, round(self.msg_font.height * 0.8)))


def main():
    args = parse_args()

    # Load fonts before creating the matrix: afterwards the process runs as
    # 'daemon' and may no longer be able to read the font folder.
    fonts = load_fonts(args.font_dir, FONTS)
    layout = Layout(args, fonts)
    time_color = graphics.Color(*args.time_color)

    api = None
    if args.api_port:
        emojis = EmojiRenderer(layout.emoji_h)

        def prepare(text, color, seconds):
            return Message(text, color, seconds, layout.msg_font, emojis,
                           args.cols, layout.area_top, layout.area_h)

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

    running = True

    def stop(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    last = None
    message = None
    while running:
        t = time.monotonic()
        if api:
            if api.clear.is_set():
                api.clear.clear()
                message, last = None, None
            if message is None or message.done(t) or (message.forever and api.has_waiting()):
                if message is not None:
                    message, last = None, None
                message = api.next_message()

        time_text = time.strftime(layout.time_fmt, time.localtime())
        if message or time_text != last:  # messages may scroll, so redraw every frame
            last = time_text
            canvas.Clear()
            graphics.DrawText(canvas, layout.time_font, layout.time_x, layout.time_y, time_color, time_text)
            if layout.scale:
                draw_icon(canvas, HEADPHONES, layout.icon_x, layout.icon_y, layout.scale, args.icon_color)
            if message:
                message.draw(canvas, t)
            canvas = matrix.SwapOnVSync(canvas)
        time.sleep(0.02 if message else 0.05)

    matrix.Clear()


if __name__ == "__main__":
    main()
