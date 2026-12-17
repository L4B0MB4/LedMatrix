"""Messages sent through the API: text mixed with emojis, shown in the
message area below the time and scrolled when wider than the panel."""

import math
import os
import sys
import time

from rgbmatrix import graphics

EMOJI_FONT_PATHS = [
    os.environ.get("LEDCLOCK_EMOJI_FONT", ""),
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
]
SCROLL_SPEED = 42  # pixels per second (--scroll-speed)
EMOJI_GAP = 1      # pixels after each emoji


def text_width(font, text):
    return sum(max(font.CharacterWidth(ord(c)), 0) for c in text)


# --- splitting text into plain text and emoji parts -------------------------

def _always_emoji(cp):
    return (0x1F000 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF
            or 0x2300 <= cp <= 0x23FF or 0x2B00 <= cp <= 0x2BFF)


def _emoji_end(text, i):
    """Index just past the emoji starting at text[i], or i if there is none."""
    n = len(text)
    cp = ord(text[i])
    nxt = ord(text[i + 1]) if i + 1 < n else 0

    if text[i] in "0123456789#*":  # keycaps like 1️⃣
        j = i + 1
        if j < n and text[j] == "️":
            j += 1
        return j + 1 if j < n and text[j] == "⃣" else i
    if 0x1F1E6 <= cp <= 0x1F1FF:  # flags are pairs of regional indicators
        return i + 2 if 0x1F1E6 <= nxt <= 0x1F1FF else i + 1
    if not (_always_emoji(cp) or nxt == 0xFE0F):
        return i

    j = i + 1
    while j < n:
        c = ord(text[j])
        if c == 0xFE0F or 0x1F3FB <= c <= 0x1F3FF or 0xE0020 <= c <= 0xE007F:
            j += 1  # variation selector, skin tone, tag characters
        elif c == 0x200D and j + 1 < n:
            j += 2  # zero-width joiner plus the next emoji
        else:
            break
    return j


def split_text(text):
    """Split text into [('text', '...'), ('emoji', '🎧'), ...]."""
    parts, buf, i = [], [], 0
    while i < len(text):
        j = _emoji_end(text, i)
        if j > i:
            if buf:
                parts.append(("text", "".join(buf)))
                buf = []
            parts.append(("emoji", text[i:j]))
            i = j
        else:
            if text[i] not in "︎️‍":
                buf.append(text[i])
            i += 1
    if buf:
        parts.append(("text", "".join(buf)))
    return parts


# --- emoji pictures ----------------------------------------------------------

class EmojiRenderer:
    """Turns an emoji into a small coloured pixel picture, using Pillow and a
    colour emoji font. Without them, emojis are drawn as a hollow box."""

    def __init__(self, height):
        self.height = height
        self.cache = {}
        self.font = None
        try:
            # Import now: once the matrix is set up the process runs as 'daemon'.
            from PIL import Image, ImageDraw, ImageFont
            self._Image, self._ImageDraw = Image, ImageDraw
        except ImportError:
            print("Pillow is not installed; emojis are shown as boxes.", file=sys.stderr)
            return
        path = next((p for p in EMOJI_FONT_PATHS if p and os.path.exists(p)), None)
        if not path:
            print("No colour emoji font found; emojis are shown as boxes.", file=sys.stderr)
            return
        for size in (109, 128):  # Noto Color Emoji only works at 109
            try:
                self.font = ImageFont.truetype(path, size)
                break
            except OSError:
                pass

    def render(self, emoji, height=None):
        """Return (width, [(x, y, r, g, b), ...]) for one emoji, `height`
        pixels tall (default: the renderer's height)."""
        height = height or self.height
        key = (emoji, height)
        if key not in self.cache:
            try:
                self.cache[key] = self._render(emoji, height) if self.font else self._box(height)
            except Exception as e:  # a broken glyph must not stop the clock
                print(f"Could not draw {emoji!r}: {e}", file=sys.stderr)
                self.cache[key] = self._box(height)
        return self.cache[key]

    def _render(self, emoji, height):
        Image = self._Image
        img = Image.new("RGBA", (160 * len(emoji), 180))
        self._ImageDraw.Draw(img).text((10, 10), emoji, font=self.font, embedded_color=True)
        bbox = img.getbbox()
        if not bbox:
            return self._box(height)
        img = img.crop(bbox)
        w = max(1, round(img.width * height / img.height))
        img = img.resize((w, height), Image.LANCZOS)
        pixels = []
        for y in range(height):
            for x in range(w):
                r, g, b, a = img.getpixel((x, y))
                if a >= 96:
                    f = a / 255
                    pixels.append((x, y, int(r * f), int(g * f), int(b * f)))
        return w, pixels

    def _box(self, height):
        s = height
        pixels = [(x, y, 160, 160, 160) for y in range(s) for x in range(s)
                  if x in (0, s - 1) or y in (0, s - 1)]
        return s, pixels


# --- one message on the panel ------------------------------------------------

class Message:
    """One message in the area from row area_top, area_h rows tall.
    seconds == 0 keeps it until another message or a clear arrives."""

    def __init__(self, text, color, seconds, font, emojis, cols, area_top, area_h):
        self.text = text
        self.color = graphics.Color(*color)
        self.seconds = seconds
        self.font = font
        self.cols = cols
        self.parts = []  # (x, kind, data)
        x = 0
        for kind, s in split_text(text):
            if kind == "text":
                self.parts.append((x, "text", s))
                x += text_width(font, s)
            else:
                w, pixels = emojis.render(s)
                self.parts.append((x, "emoji", pixels))
                x += w + EMOJI_GAP
        self.width = x
        self.baseline = area_top + (area_h - font.height) // 2 + font.baseline
        self.emoji_top = area_top + (area_h - emojis.height) // 2
        self.scrolls = self.width > cols
        self.forever = seconds == 0
        if self.forever:
            self.duration = float("inf")
        elif self.scrolls:
            lap = (self.width + cols) / SCROLL_SPEED  # seconds for one pass
            self.duration = max(1, math.ceil(seconds / lap)) * lap
        else:
            self.duration = seconds
        self.start = None

    def done(self, now):
        return self.start is not None and now - self.start >= self.duration

    def position(self, now):
        """Scroll position at `now` in whole pixels (0 for still messages).
        Starts the message's clock the first time it is asked."""
        if self.start is None:
            self.start = now
        if not self.scrolls:
            return 0
        return int((now - self.start) * SCROLL_SPEED) % (self.width + self.cols)

    def next_move(self, now):
        """When the text moves on by the next pixel (None if it does not scroll)."""
        if not self.scrolls or self.start is None:
            return None
        steps = int((now - self.start) * SCROLL_SPEED) + 1
        return self.start + steps / SCROLL_SPEED

    def draw(self, canvas, now):
        if self.scrolls:
            x0 = self.cols - self.position(now)
        else:
            self.position(now)
            x0 = (self.cols - self.width) // 2
        for x, kind, data in self.parts:
            px = x0 + x
            if kind == "text":
                if px < self.cols and px + text_width(self.font, data) > 0:
                    graphics.DrawText(canvas, self.font, px, self.baseline, self.color, data)
            else:
                for ex, ey, r, g, b in data:
                    if 0 <= px + ex < self.cols:
                        canvas.SetPixel(px + ex, self.emoji_top + ey, r, g, b)
