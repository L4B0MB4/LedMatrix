# LedMatrix

A clock for an RGB LED panel driven by a Raspberry Pi 3 with the Adafruit RGB
Matrix Bonnet. It starts by itself when the Pi boots.

```
 16:45:38  🎧          <- time (orange) top left, 🎧 emoji top right
   Hi 🍕              <- message area: text and emojis sent from your phone or a script
```

## Hardware

Connect everything with the power unplugged:

1. Press the Bonnet onto all 40 GPIO pins of the Pi.
2. Panel power cable into the panel; other end into the Bonnet's screw terminal (red to +, black to −).
3. Ribbon cable from the Bonnet's 2×8 socket to the panel's **input** connector (the arrows on the back of the panel point away from it).
4. Plug the 5 V / 6 A supply into the Bonnet's DC jack. It powers the Pi too, so leave the Pi's micro-USB empty.

## Install on the Pi

Use Raspberry Pi OS (Lite is fine) with network access, then:

```bash
git clone https://github.com/L4B0MB4/LedMatrix.git
cd LedMatrix
sudo ./install.sh
sudo reboot
```

`install.sh` builds the [rpi-rgb-led-matrix](https://github.com/hzeller/rpi-rgb-led-matrix)
library into `/opt`, turns off the Pi's onboard audio (the library refuses to run
while it is on), and installs a `ledclock` systemd service. After the reboot the
clock comes up on its own.

Set the Pi's time zone once, so the clock shows local time:

```bash
sudo raspi-config   # Localisation Options -> Timezone
```

The Pi 3 has no battery clock: it gets the time from the internet at boot.

## Settings

Edit `clock.env` in the repo folder (created by `install.sh`), then restart:

```bash
nano clock.env
sudo systemctl restart ledclock
```

- Panel size: `--cols 64 --rows 32` (change for 32x32, 64x64 and so on). Fonts are picked automatically to fit.
- `--brightness 1-100`
- `--icon 🎧` (default): the emoji in the top-right corner, as tall as the clock digits and centred in the space right of the time. Any emoji works; `--icon none` hides it.
- `--time-color 255,140,0`
- `--time-format`: [strftime](https://docs.python.org/3/library/time.html#time.strftime) codes, e.g. `--time-format %I:%M%p` for 12-hour time. If it does not fit next to the icon, `--short-time-format` (`%H:%M`) is used.
- `--slowdown 2`: raise to 3 or 4 if the picture flickers or shows random pixels.
- `--api-port 8080` (`0` turns the API off), `--message-color 255,255,255`, `--message-seconds 15`, `--scroll-speed 42` (pixels per second), `--gif-seconds 10`, `--gif-brightness 30`

## Sending messages

The clock runs a small web server on port 8080. A message (text and emojis)
appears in the area below the time, scrolls if it is wider than the panel, and
disappears after the given number of seconds. With `"seconds": 0` it stays until
the next message arrives. Messages sent meanwhile wait their turn.

**From a browser** (phone or PC on the same network): open `http://<pi-name>:8080/`,
type a message, pick a colour and press *Show*.

**From a script:**

```bash
curl -X POST http://<pi-name>:8080/message \
     -H 'Content-Type: application/json' \
     -d '{"text": "Dinner is ready 🍝", "color": "#ff8800", "seconds": 20}'

curl -X POST http://<pi-name>:8080/message -d 'Just text works too 👋'
curl -X DELETE http://<pi-name>:8080/message      # clear the message area now
```

From Windows PowerShell 5.1, send the body as UTF-8 bytes so emojis survive:

```powershell
$body = [Text.Encoding]::UTF8.GetBytes('{"text": "Hallo 🎧", "seconds": 10}')
Invoke-RestMethod -Method Post -Uri http://<pi-name>:8080/message -ContentType 'application/json' -Body $body
```

| Field     | Default                   | Notes                                  |
|-----------|---------------------------|----------------------------------------|
| `text`    | required                  | up to 200 characters, one line         |
| `color`   | `--message-color`         | `"#rrggbb"`, `"r,g,b"` or `[r, g, b]`  |
| `seconds` | `--message-seconds` (15)  | 0–600; 0 keeps it until the next message; scrolling text finishes its pass |

Emojis come from the Noto Color Emoji font and are scaled down to fit the
panel, so detailed ones get blurry.

## Playing GIFs

A GIF sent to `/gif` plays full-screen, looping, for the given number of
seconds; then the clock and any message come back. On the web page, pick a file
under *GIF* and press *Play*. Animated WebP and still images (PNG, JPEG) work too.

```bash
curl -X POST 'http://<pi-name>:8080/gif?seconds=20&fit=cover' \
     -H 'Content-Type: image/gif' --data-binary @party.gif

curl -X DELETE http://<pi-name>:8080/gif           # stop it now
```

```powershell
Invoke-RestMethod -Method Post -Uri 'http://<pi-name>:8080/gif?seconds=20' -ContentType 'image/gif' -InFile party.gif
```

| Query     | Default               | Notes |
|-----------|-----------------------|-------|
| `seconds` | `--gif-seconds` (10)  | 0–600; 0 plays until stopped or another GIF arrives |
| `fit`     | `contain`             | `contain` shows the whole picture with black bars, `cover` fills the panel and crops, `stretch` distorts to fill |

The body is the file itself (up to 10 MB). The Pi scales every frame to the
panel when it arrives, so a large GIF takes a few seconds before it starts;
only the first 300 frames are used. Small pixel-art GIFs are scaled up without
blurring.

## Turning the icon on and off

`POST /icon` shows or hides the top-right emoji. The body is `on` or `off`
(or `{"visible": true}`); `GET /icon` tells you the current state. The web
page has *On* / *Off* buttons. After a restart the icon starts shown.

```bash
curl -X POST http://<pi-name>:8080/icon -d off
```

### With HeadphoneDetector (InEarTracking)

[HeadphoneDetector](https://github.com/L4B0MB4/InEarTracking) watches your
webcam and can run a command whenever its result changes. `/icon` understands
its states directly: `both`, `left` and `right` show the 🎧, `none` and
`no face` hide it. Use the helper `tools\led-icon.bat`, which takes care of
the quoting (`no face` has a space). On the PC, in the HeadphoneDetector folder:

```powershell
.\hd.bat run --no-preview --on-change "C:\path\to\LedMatrix\tools\led-icon.bat {state}"
```

The 🎧 comes on as soon as an earbud is seen, but only goes off after the
detector has reported `none` / `no face` for 5 seconds without a break, so
short detection dropouts don't make it blink. Change that with
`--icon-off-delay` in `clock.env`. Plain `off` (and the *Off* button) still
switch it off at once.

The helper talks to `http://k8host:8080`; set `LEDCLOCK_URL` if your Pi has
another name. When the detector stops, the icon keeps its last state.

## Security

The API has no password: anyone on your home network can send messages and
GIFs. Do not forward port 8080 to the internet.

## Updating

Changes to the clock are plain Python, so nothing has to be rebuilt:

```bash
cd LedMatrix
git pull
sudo systemctl restart ledclock
```

Running `sudo ./install.sh` again is quick too: it skips the LED library build
when the library is already installed. To update and rebuild the library itself
(10-20 minutes on a Pi 3), run `sudo ./install.sh --rebuild`.

## Troubleshooting

```bash
systemctl status ledclock       # is it running?
journalctl -u ledclock -e       # error messages
sudo systemctl stop ledclock    # stop it to run clock.py by hand
sudo /opt/ledclock-venv/bin/python clock.py --font-dir /opt/rpi-rgb-led-matrix/fonts
```

- Nothing lights up: check the ribbon goes into the panel's input, and the 6 A supply is in the Bonnet's jack.
- Colours or rows look scrambled: try `--slowdown 3` or `4`.
- Slight flicker: for a steadier image, solder a wire between GPIO4 and GPIO18 on the Bonnet and add `--gpio-mapping adafruit-hat-pwm`.
