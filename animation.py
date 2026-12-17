"""GIFs (and other images Pillow can read) played full-screen on the panel."""

import bisect
import io

MAX_FRAMES = 300
MIN_FRAME_MS = 20      # browsers treat faster GIF frames as 100 ms; we allow 20
DEFAULT_FRAME_MS = 100
FITS = ("contain", "cover", "stretch")


class BadImage(ValueError):
    pass


def _fit(frame, cols, rows, fit):
    """Scale an RGBA frame onto a black cols x rows RGB picture."""
    from PIL import Image
    w, h = frame.size
    if fit == "stretch":
        size = (cols, rows)
    else:
        pick = min if fit == "contain" else max
        scale = pick(cols / w, rows / h)
        size = (max(1, round(w * scale)), max(1, round(h * scale)))
    # Small pixel art gets blocky upscaling; big pictures get smooth downscaling.
    resample = Image.NEAREST if size[0] >= w and size[1] >= h else Image.LANCZOS
    frame = frame.resize(size, resample)
    out = Image.new("RGBA", (cols, rows), (0, 0, 0, 255))
    out.paste(frame, ((cols - size[0]) // 2, (rows - size[1]) // 2), frame)  # centred; cover crops
    return out.convert("RGB")


class Animation:
    """Decoded frames, ready to draw. seconds == 0 plays until stopped or
    replaced."""

    def __init__(self, data, cols, rows, fit="contain", seconds=10):
        from PIL import Image, ImageSequence, UnidentifiedImageError
        if fit not in FITS:
            raise BadImage(f"fit must be one of {', '.join(FITS)}")
        try:
            img = Image.open(io.BytesIO(data))
            self.frames, durations = [], []
            for i, frame in enumerate(ImageSequence.Iterator(img)):
                if i >= MAX_FRAMES:
                    break
                ms = frame.info.get("duration") or img.info.get("duration") or DEFAULT_FRAME_MS
                self.frames.append(_fit(frame.convert("RGBA"), cols, rows, fit).tobytes())
                durations.append(max(MIN_FRAME_MS, int(ms)) / 1000)
        except UnidentifiedImageError:
            raise BadImage("not a GIF or other image format the clock can read")
        except (OSError, ValueError, SyntaxError) as e:  # truncated or broken files
            raise BadImage(f"could not read the image: {e}")
        if not self.frames:
            raise BadImage("the image has no frames")
        self.cols = cols
        self.ends = []  # end time of each frame within one loop
        total = 0.0
        for d in durations:
            total += d
            self.ends.append(total)
        self.loop = total
        self.forever = seconds == 0
        self.duration = float("inf") if self.forever else seconds
        self.start = None
        self.shown = None

    def done(self, now):
        return self.start is not None and now - self.start >= self.duration

    def draw(self, canvas, now):
        """Draw the frame due at `now`. Returns False if it is already shown."""
        if self.start is None:
            self.start = now
        t = (now - self.start) % self.loop
        index = min(bisect.bisect_right(self.ends, t), len(self.frames) - 1)
        if index == self.shown:
            return False
        self.shown = index
        canvas.Clear()
        it = iter(self.frames[index])
        cols = self.cols
        for i, (r, g, b) in enumerate(zip(it, it, it)):
            if r or g or b:
                canvas.SetPixel(i % cols, i // cols, r, g, b)
        return True
