"""Wasla peer bot ("misho").

Signs in as a normal Wasla account and answers incoming calls with a voice clip,
using the same signalling and WebRTC protocol as the Android app (aiortc).

Everything is configured from the environment; nothing is read from disk except
the clip. A tiny HTTP server on $PORT satisfies platform health checks and
exposes memory use, which is the number that matters on a 256 MB host.
"""
import asyncio, json, os, sys, time, threading, uuid
import bot as B
from bot import *
from aiortc import RTCIceServer


def env(k, d=None, required=False):
    v = os.environ.get(k, d)
    if required and not v:
        sys.exit('missing required env: %s' % k)
    return v


HERE = os.path.dirname(os.path.abspath(__file__))
USER = env('MISHO_USER', 'misho')
PW = env('MISHO_PASSWORD', required=True)
CLIP = env('MISHO_CLIP', os.path.join(HERE, 'clip_misho.wav'))
END_DELAY = float(env('MISHO_END_DELAY', '4'))
PORT = int(env('PORT', '8000'))
OUTCALL_TOKEN = env('OUTCALL_TOKEN', '')
DEFAULT_TO = env('MISHO_TEST_USER', '')
DEFAULT_CHAT = env('MISHO_TEST_CHAT', '')
IGNORE = tuple(x for x in env('MISHO_IGNORE_USERS', '').split(',') if x)
REQ = env('MISHO_REQ', '/tmp/misho_outcall.json')
START = time.time()
STATE = {'uid': None, 'joined': False, 'calls': 0}
PEAK = [0.0]


def mlog(*a):
    B.log(*a)


def rss_mb():
    try:
        with open('/proc/self/status') as f:
            for l in f:
                if l.startswith('VmRSS'):
                    return int(l.split()[1]) / 1024.0
    except Exception:
        pass
    return -1.0


def mem_watch():
    """Log memory every 30 s idle, every 5 s during a call, and the peak at the end."""
    while True:
        r = rss_mb()
        if r > PEAK[0]:
            PEAK[0] = r
        mlog('MEM rss %.1f MB peak %.1f MB joined %s' % (r, PEAK[0], STATE['joined']))
        time.sleep(5 if STATE['joined'] else 30)


def health_server():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype='application/json'):
            b = body.encode()
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            r = rss_mb()
            if r > PEAK[0]:
                PEAK[0] = r
            if self.path.startswith('/healthz'):
                self._send(200, json.dumps({
                    'ok': True,
                    'uid': STATE['uid'],
                    'joined': STATE['joined'],
                    'calls': STATE['calls'],
                    'rss_mb': round(rss_mb(), 1),
                    'peak_mb': round(PEAK[0], 1),
                    'uptime_s': int(time.time() - START),
                }))
            else:
                self._send(200, 'ok', 'text/plain')

        def do_POST(self):
            n = int(self.headers.get('Content-Length') or 0)
            raw = self.rfile.read(n) if n else b'{}'
            if not self.path.startswith('/outcall'):
                return self._send(404, '{}')
            if OUTCALL_TOKEN and self.headers.get('X-Token') != OUTCALL_TOKEN:
                return self._send(403, '{"error":"bad token"}')
            try:
                req = json.loads(raw or b'{}')
            except Exception:
                req = {}
            if not req.get('to') and DEFAULT_TO:
                req['to'] = DEFAULT_TO
            if not req.get('chat') and DEFAULT_CHAT:
                req['chat'] = DEFAULT_CHAT
            if not req.get('to') or not req.get('chat'):
                return self._send(400, '{"error":"need to and chat"}')
            with open(REQ, 'w') as f:
                json.dump(req, f)
            mlog('OUTCALL queued via http', req['to'][:8])
            self._send(200, '{"queued":true}')

    srv = ThreadingHTTPServer(('0.0.0.0', PORT), H)
    mlog('health server on', PORT)
    srv.serve_forever()


def login2(user, pw):
    r = http('POST', '/auth/v1/token?grant_type=password', {'email': user + '@wasla.chat', 'password': pw})
    if 'access_token' not in r:
        r = http('POST', '/auth/v1/signup', {'email': user + '@wasla.chat', 'password': pw,
                                             'data': {'username': user, 'display_name': 'ميشو'}})
    return r['access_token'], r['user']['id']


B.login = lambda user, pw=None: login2(user, PW)

_orig = Bot.mkpc


def mkpc(s, peer):
    return _orig(s, peer)


ICE = [RTCIceServer('stun:stun.l.google.com:19302')]


def load_ice(tok):
    """Optional extra TURN servers from the app_config row, then always a public STUN."""
    global ICE
    try:
        r = http('GET', '/rest/v1/app_config?select=value&key=eq.ice', tok=tok)
        if isinstance(r, list) and r:
            ICE = [RTCIceServer(urls=x['urls'], username=x.get('username'), credential=x.get('credential'))
                   for x in r[0]['value']]
            ICE.append(RTCIceServer('stun:stun.l.google.com:19302'))
    except Exception as e:
        mlog('ice config skipped', repr(e))


from aiortc import RTCPeerConnection as _PC, RTCConfiguration as _C
from voice import VoiceTrack

TRACKS = []


def voice_tone():
    t = VoiceTrack(CLIP, loop=False)
    TRACKS.append(t)
    return t


class PC2(_PC):
    def __init__(self, configuration=None):
        super().__init__(_C(ICE))


B.RTCPeerConnection = PC2

# Relay-only mode: advertise just the TURN relay candidate, which is what a host
# with no inbound UDP can actually use. aiortc has no iceTransportPolicy switch,
# so the equivalent is to strip every other candidate from the SDP we send.
RELAY_ONLY = env('MISHO_RELAY_ONLY', '0') == '1'


def relay_only_sdp(sdp):
    out = []
    kept = dropped = 0
    for line in sdp.split('\r\n'):
        if line.startswith('a=candidate:'):
            if ' typ relay' in line:
                out.append(line)
                kept += 1
            else:
                dropped += 1
            continue
        out.append(line)
    mlog('SDP relay-only kept %d dropped %d' % (kept, dropped))
    return '\r\n'.join(out)


_orig_send = Bot.send


def send2(s, to, kind, payload=None):
    if RELAY_ONLY and isinstance(payload, dict) and 'sdp' in payload:
        payload = dict(payload)
        payload['sdp'] = relay_only_sdp(payload['sdp'])
    return _orig_send(s, to, kind, payload)


Bot.send = send2
if os.path.exists(CLIP):
    B.Tone = voice_tone
else:
    mlog('clip missing, falling back to tone:', CLIP)

orig_on_sig = Bot.on_sig
INV = {}


async def reset_call(s, why):
    mlog('CALL reset:', why)
    for pr, pc in list(s.pcs.items()):
        if pc:
            try:
                await pc.close()
            except Exception:
                pass
    s.pcs.clear()
    s.q.clear()
    s.remote.clear()
    TRACKS.clear()
    s.joined = False
    s.outbound = False
    STATE['joined'] = False


async def on_sig(s, g):
    if g['kind'] == 'invite':
        INV[g['call_id']] = time.time()
        mlog('CALL invite', g['call_id'][:8], g.get('payload'), 'rss %.1f MB' % rss_mb())
        STATE['calls'] += 1
        STATE['joined'] = True
        if s.joined and g['call_id'] != s.call:
            await reset_call(s, 'new invite while old call open')
        if not s.joined:
            s.video = bool((g.get('payload') or {}).get('video'))
            await asyncio.sleep(3)  # let it ring a bit
    await orig_on_sig(s, g)
    if g['kind'] == 'bye':
        if not s.pcs:
            s.joined = False
            STATE['joined'] = False
            TRACKS.clear()
            mlog('CALL ended, ready for next; peak rss %.1f MB' % PEAK[0])


Bot.on_sig = on_sig


async def outcall_watch(b):
    while True:
        await asyncio.sleep(1.5)
        if os.path.exists(REQ):
            try:
                req = json.load(open(REQ))
            except Exception:
                req = {}
            try:
                os.remove(REQ)
            except Exception:
                pass
            target = req.get('to') or DEFAULT_TO
            chat = req.get('chat') or DEFAULT_CHAT
            if not target or not chat:
                mlog('outcall skipped, no target/chat')
                continue
            b.chat = chat
            b.call = str(uuid.uuid4())
            b.joined = True
            b.others = [target]
            b.auto = True
            b.outbound = True
            INV[b.call] = time.time()
            STATE['joined'] = True
            STATE['calls'] += 1
            mlog('OUTCALL to', target[:6], 'call', b.call[:8])
            try:
                b.send(target, 'invite', {'group': False, 'video': False})
            except Exception as e:
                mlog('outcall send err', repr(e))


async def hangup_watch(b):
    while True:
        await asyncio.sleep(1)
        now = time.time()
        if b.joined and b.call and now - INV.get(b.call, now) > (75 if getattr(b, 'outbound', False) else 25):
            if not any(pc and pc.connectionState in ('connected', 'completed') for pc in b.pcs.values()):
                await reset_call(b, 'watchdog: no connection 25s after invite')
        for t in list(TRACKS):
            if t.ended and not getattr(t, 'bye_at', None):
                t.bye_at = now + END_DELAY
                mlog('CLIP done, ending call in %gs' % END_DELAY)
            if getattr(t, 'bye_at', None) and now >= t.bye_at:
                for peer in list(b.pcs.keys()):
                    try:
                        b.send(peer, 'bye')
                    except Exception as e:
                        mlog('bye err', repr(e))
                    pc = b.pcs.pop(peer, None)
                    if pc:
                        try:
                            await pc.close()
                        except Exception:
                            pass
                b.joined = False
                b.call = None
                STATE['joined'] = False
                mlog('CALL ended by misho after clip; peak rss %.1f MB' % PEAK[0])
                TRACKS.remove(t)


SEEN = set()


def chat_loop(b):
    """New users and incoming messages, with delivered/seen receipts."""
    start = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(time.time() - 5))
    greeted = set()
    booted = set()
    while True:
        try:
            ps = http('GET', '/rest/v1/profiles?select=id,username,display_name,created_at&order=created_at.desc&limit=20', tok=b.tok)
            for p in ps if isinstance(ps, list) else []:
                if p['id'] == b.uid or p['id'] in greeted or (IGNORE and p['username'].startswith(IGNORE)):
                    continue
                greeted.add(p['id'])
                if p['created_at'] >= start:  # only real new users, not the whole backlog
                    mlog('NEWUSER', p['username'], p['display_name'], p['created_at'])
            chats = http('GET', '/rest/v1/chat_members?select=chat_id&user_id=eq.' + b.uid, tok=b.tok)
            for c in chats if isinstance(chats, list) else []:
                cid = c['chat_id']
                ms = http('GET', '/rest/v1/messages?select=id,sender_id,kind,body,media_bytes,deleted,created_at&chat_id=eq.%s&order=created_at.desc&limit=15' % cid, tok=b.tok)
                if not isinstance(ms, list):
                    continue
                first = cid not in booted
                booted.add(cid)
                for m in reversed(ms):
                    if m['sender_id'] == b.uid or m['id'] in SEEN:
                        continue
                    SEEN.add(m['id'])
                    if first and m['created_at'] < start:
                        continue  # old backlog, mark seen silently
                    mlog('INCOMING', cid[:8], m['kind'], m['body'], m['media_bytes'], m['created_at'],
                         'now', time.strftime('%H:%M:%S', time.gmtime()))
                    http('POST', '/rest/v1/receipts', {'message_id': m['id'], 'user_id': b.uid, 'delivered_at': 'now()'},
                         tok=b.tok, hdr={'Prefer': 'resolution=merge-duplicates,return=minimal'})
                    time.sleep(1.5)
                    http('POST', '/rest/v1/receipts', {'message_id': m['id'], 'user_id': b.uid, 'delivered_at': 'now()', 'seen_at': 'now()'},
                         tok=b.tok, hdr={'Prefer': 'resolution=merge-duplicates,return=minimal'})
        except Exception as e:
            mlog('chat_loop err', repr(e))
        time.sleep(2.5)


def hb_loop(b):
    """Presence heartbeat so contacts see the bot as online."""
    while True:
        try:
            http('POST', '/rest/v1/rpc/touch_seen', {}, tok=b.tok)
        except Exception:
            pass
        time.sleep(30)


async def main():
    threading.Thread(target=health_server, daemon=True).start()
    threading.Thread(target=mem_watch, daemon=True).start()
    b = Bot(USER)
    STATE['uid'] = b.uid
    load_ice(b.tok)
    mlog('misho uid', b.uid, 'ice servers', len(ICE), 'rss %.1f MB' % rss_mb())
    threading.Thread(target=chat_loop, args=(b,), daemon=True).start()
    threading.Thread(target=hb_loop, args=(b,), daemon=True).start()
    asyncio.ensure_future(hangup_watch(b))
    asyncio.ensure_future(outcall_watch(b))
    await b.run(True, int(env('MISHO_RUN_SECS', str(6 * 3600))))


asyncio.run(main())
