# Wasla peer bot

A headless Wasla client. It signs in as a normal account and behaves like a
person on the other end of a call: it accepts an invite, joins the room with the
same signalling the Android app uses, plays a 20 second voice clip into the call,
then sends `bye` and hangs up. It also marks incoming messages delivered and
seen, and keeps presence alive so contacts see it online.

## How it works

- `bot.py` — signalling: sign-in, `call_signals` polling, offer/answer/ICE,
  `bye`. WebRTC through `aiortc`.
- `voice.py` — an `AudioStreamTrack` that reads a 48 kHz 16-bit WAV and paces it
  in 20 ms frames.
- `misho.py` — the peer itself: call handling, the voice clip, message receipts,
  a watchdog that hangs up when nothing connects, and a small HTTP server for
  health checks and memory reporting.

No inbound port is needed for calls: the bot polls for signals and opens its own
connection outbound. UDP still has to work both ways for media — if a host blocks
inbound UDP entirely, calls will not connect and the host needs a TURN server.

## Configuration

All through environment variables; see `.env.example`. Nothing is read from
disk except the clip.

| var | meaning |
| --- | --- |
| `SUPABASE_URL`, `SUPABASE_ANON_KEY` | backend the app uses |
| `MISHO_USER`, `MISHO_PASSWORD` | the account the bot signs in as (required) |
| `PORT` | health server port, default 8000 |
| `MISHO_CLIP` | WAV to play into the call, default `./clip_misho.wav` |
| `MISHO_END_DELAY` | seconds between the clip ending and `bye`, default 4 |
| `MISHO_RUN_SECS` | how long one process lives before exiting, default 6 h |
| `OUTCALL_TOKEN` | if set, `POST /outcall` needs `X-Token` |
| `MISHO_TEST_USER`, `MISHO_TEST_CHAT` | defaults for `/outcall` |

## Endpoints

- `GET /` — `ok`, for platform health checks.
- `GET /healthz` — JSON: uptime, whether a call is open, calls handled,
  current and peak RSS in MB.
- `POST /outcall` — `{"to": "<user id>", "chat": "<chat id>"}` makes the bot call
  that account. With `OUTCALL_TOKEN` set, send it as `X-Token`.

## Running

Docker:

    docker build -t wasla-bot . && docker run --env-file .env -p 8000:8000 wasla-bot

Or directly: `pip install -r requirements.txt && python3 misho.py`.

## Memory

Measured by the bot itself, so it is visible on hosts that show no metrics.
Watch `MEM rss` lines, or `GET /healthz`. The clip is 1.9 MB and is held in
memory while it plays; everything else is aiortc and numpy.

Deploy note: environment comes from the platform, nothing is baked into the image.
