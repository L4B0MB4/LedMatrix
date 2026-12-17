#!/usr/bin/env python3
"""LED matrix clock (Adafruit RGB Matrix Bonnet).

Layout: the time in the top-left corner, an emoji (🎧 by default) as tall as the
digits in the top-right corner, and below them an area for messages (text and emojis) sent through a
small HTTP API (see api.py). GIFs sent through the API play full-screen.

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

import messages
from messages import EmojiRenderer, Message, text_width

# Fonts from rpi-rgb-led-matrix/fonts, largest first. The clock picks the
# biggest one that fits.
FONTS = ["10x20", "9x18", "9x15", "8x13", "7x13B", "7x13", "6x13B", "6x10", "5x8", "5x7", "4x6"]
MARGIN = 1  # pixels kept free at the panel edges

ICON_GAP = 2  # empty columns between the seconds and the icon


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
    p.add_argument("--icon", default="🎧",
                   help="emoji in the top-right corner, or 'none' (default 🎧)")
    p.add_argument("--icon-off-delay", type=float, default=5,
                   help="seconds HeadphoneDetector must report none/no face before the "
                        "icon goes off (default 5)")
    p.add_argument("--time-color", type=parse_color, default="255,140,0", help="r,g,b")
    p.add_argument("--api-port", type=int, default=8080,
                   help="port for the message API and web page, 0 to turn it off (default 8080)")
    p.add_argument("--api-host", default="0.0.0.0", help="address the API listens on (default all)")
    p.add_argument("--message-color", type=parse_color, default="255,255,255",
                   help="default colour for messages, r,g,b")
    p.add_argument("--scroll-speed", type=float, default=messages.SCROLL_SPEED,
                   help=f"how fast long messages scroll, pixels per second (default {messages.SCROLL_SPEED})")
    p.add_argument("--message-seconds", type=float, default=15,
                   help="default time a message is shown, 0 = until replaced (default 15)")
    p.add_argument("--gif-brightness", type=int, default=30,
                   help="brightness while a GIF plays, 1-100 (default 30)")
    p.add_argument("--gif-seconds", type=float, default=10,
                   help="default time a GIF plays, 0 = until stopped (default 10)")
    p.add_argument("--font-dir", default=os.environ.get("LEDCLOCK_FONT_DIR", "/opt/rpi-rgb-led-matrix/fonts"),
                   help="folder with the .bdf fonts")
    return p.parse_args()


def digit_rows(path, baseline):
    """(top row, height) of the lit part of the digit '0' in a BDF font
    whose box starts at row 0, read from the font file. None if not found."""
    glyph = bbx = bitmap = None
    with open(path, encoding="latin-1") as f:
        for line in f:
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "ENCODING":
                glyph = parts[1] == "48"
            elif glyph and parts[0] == "BBX":
                bbx = [int(v) for v in parts[1:5]]
            elif glyph and parts[0] == "BITMAP":
                bitmap = []
            elif glyph and parts[0] == "ENDCHAR":
                break
            elif bitmap is not None:
                bitmap.append(int(parts[0], 16))
    if not bbx or not bitmap or not any(bitmap):
        return None
    lit = [i for i, row in enumerate(bitmap) if row]
    glyph_top = baseline - bbx[1] - bbx[3]  # row of the glyph's first bitmap line
    return glyph_top + lit[0], lit[-1] - lit[0] + 1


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


class Layout:
    """Where everything goes. Time and icon share the top band; the rest of
    the panel below them is the message area."""

    MIN_ICON = 9  # the time leaves at least this many columns for the icon

    def __init__(self, args, fonts):
        self.icon = None if args.icon.lower() == "none" else args.icon

        # Time: biggest font (and the long format if possible) that fits in
        # the top half, left of the icon. Sample with the widest digits.
        sample = time.struct_time((2026, 12, 30, 20, 58, 58, 3, 364, 0))
        room = args.cols - 2 * MARGIN - (self.MIN_ICON + ICON_GAP if self.icon else 0)
        self.time_fmt, (name, self.time_font) = args.short_time_format, fonts[-1]
        for fmt in (args.time_format, args.short_time_format):
            text = time.strftime(fmt, sample)
            fit = next(((n, f) for n, f in fonts if text_width(f, text) <= room and f.height <= args.rows // 2), None)
            if fit:
                self.time_fmt, (name, self.time_font) = fmt, fit
                break
        self.time_x = MARGIN
        self.time_y = self.time_font.baseline  # font box starts at the top row
        self.time_end = self.time_x + text_width(self.time_font, time.strftime(self.time_fmt, sample))
        # Rows the digits actually cover, so the icon can match them.
        self.digits = (digit_rows(os.path.join(args.font_dir, name + ".bdf"), self.time_font.baseline)
                       or (0, self.time_font.height))
        self.icon_pixels = []

        # Message area: everything below the time.
        self.area_top = self.time_font.height + 1
        self.area_h = args.rows - self.area_top
        self.msg_font = next((f for _, f in fonts if f.height <= self.area_h - 2), fonts[-1][1])
        self.emoji_h = max(5, min(self.area_h - 2, round(self.msg_font.height * 0.8)))

    def place_icon(self, cols, emojis):
        """The icon as tall as the clock digits and level with them, centred
        in the space right of the time (at least ICON_GAP columns away; smaller
        if the panel is too narrow for that)."""
        if not self.icon:
            return
        x = self.time_end + ICON_GAP
        top, height = self.digits
        for h in range(height, 3, -1):
            w, pixels = emojis.render(self.icon, h)
            if w <= cols - x:
                break
        y = top + (height - h) // 2
        x = max(x, self.time_end + (cols - self.time_end - w) // 2)
        self.icon_pixels = [(x + px, y + py, r, g, b) for px, py, r, g, b in pixels]


def main():
    args = parse_args()
    messages.SCROLL_SPEED = max(1.0, args.scroll_speed)

    # Load fonts before creating the matrix: afterwards the process runs as
    # 'daemon' and may no longer be able to read the font folder.
    fonts = load_fonts(args.font_dir, FONTS)
    layout = Layout(args, fonts)
    time_color = graphics.Color(*args.time_color)

    # Render emojis now too: Pillow needs to read the emoji font.
    emojis = EmojiRenderer(layout.emoji_h)
    layout.place_icon(args.cols, emojis)

    api = None
    if args.api_port:
        def prepare_message(text, color, seconds):
            return Message(text, color, seconds, layout.msg_font, emojis,
                           args.cols, layout.area_top, layout.area_h)

        def prepare_gif(data, fit, seconds):
            return Animation(data, args.cols, args.rows, fit, seconds)

        from animation import Animation
        from api import Api
        api = Api(args.api_host, args.api_port, prepare_message, prepare_gif,
                  args.message_color, args.message_seconds, args.gif_seconds, args.icon_off_delay)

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

    def advance(current, slot, t):
        """Next thing to show from `slot`: keep `current` unless it was
        cleared, has run its time, or is kept forever and something waits."""
        if slot.clear.is_set():
            slot.clear.clear()
            current = None
        if current is None or current.done(t) or (current.forever and slot.has_waiting()):
            current = slot.next()
        return current

    last = None
    message = gif = None
    brightness = args.brightness
    while running:
        t = time.monotonic()
        if api:
            # A GIF takes over the whole panel; messages wait until it ends.
            gif = advance(gif, api.gifs, t)
            # GIFs fill the whole panel, so they get their own (lower) brightness.
            wanted = args.gif_brightness if gif else args.brightness
            if wanted != brightness:
                matrix.brightness = brightness = wanted
            if gif:
                if gif.draw(canvas, t):
                    canvas = matrix.SwapOnVSync(canvas)
                last = None  # redraw the clock when the GIF ends
                time.sleep(0.005)
                continue
            new = advance(message, api.messages, t)
            if new is not message:
                message, last = new, None

        time_text = time.strftime(layout.time_fmt, time.localtime())
        icon_on = api.icon.shown(t) if api else True  # switched through POST /icon
        # Redraw when anything visible changes, incl. each pixel a message scrolls.
        state = (time_text, icon_on, id(message), message.position(t) if message else None)
        if state != last:
            last = state
            canvas.Clear()
            graphics.DrawText(canvas, layout.time_font, layout.time_x, layout.time_y, time_color, time_text)
            for x, y, r, g, b in layout.icon_pixels if icon_on else ():
                canvas.SetPixel(x, y, r, g, b)
            if message:
                message.draw(canvas, t)
            canvas = matrix.SwapOnVSync(canvas)
        # Scrolling text: wake up exactly when it is due to move one pixel, so
        # every frame moves it by one (a fixed sleep sometimes gives 0 or 2).
        due = message.next_move(t) if message else None
        time.sleep(min(0.05, max(0.0, due - time.monotonic())) if due else 0.05)

    matrix.Clear()


if __name__ == "__main__":
    main()
