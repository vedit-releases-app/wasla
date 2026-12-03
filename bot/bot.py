"""Scripted Wasla peer: signs in as a real Wasla account and talks the same call protocol as the app (aiortc)."""
import asyncio, json, sys, time, math, fractions, urllib.request, uuid, os
import numpy as np, av
from aiortc import RTCPeerConnection, RTCSessionDescription, RTCConfiguration, RTCIceServer, RTCIceCandidate, MediaStreamTrack
from aiortc.mediastreams import AudioStreamTrack, VideoStreamTrack
from aiortc.sdp import candidate_from_sdp
U=os.environ.get('SUPABASE_URL','').rstrip('/')
A=os.environ.get('SUPABASE_ANON_KEY','')
if not U or not A:
    raise SystemExit('set SUPABASE_URL and SUPABASE_ANON_KEY')
def http(method,path,body=None,tok=None,hdr=None):
    h={'apikey':A,'Authorization':'Bearer '+(tok or A),'Content-Type':'application/json'}; h.update(hdr or {})
    r=urllib.request.Request(U+path,data=None if body is None else json.dumps(body).encode(),headers=h,method=method)
    try:
        x=urllib.request.urlopen(r,timeout=20).read(); return json.loads(x) if x else None
    except urllib.error.HTTPError as e: return {'ERR':e.code,'body':e.read().decode()[:200]}
def login(user,pw='testpass1'):
    r=http('POST','/auth/v1/token?grant_type=password',{'email':user+'@wasla.chat','password':pw})
    if 'access_token' not in r:
        r=http('POST','/auth/v1/signup',{'email':user+'@wasla.chat','password':pw,'data':{'username':user,'display_name':user.title()}})
    return r['access_token'],r['user']['id']
class Tone(AudioStreamTrack):
    def __init__(s): super().__init__(); s.t=0
    async def recv(s):
        from aiortc.mediastreams import MediaStreamError, AUDIO_PTIME
        if s.readyState!='live': raise MediaStreamError
        n=int(AUDIO_PTIME*48000)
        if hasattr(s,'_timestamp'):
            s._timestamp+=n; w=s._start+(s._timestamp/48000)-time.time()
            if w>0: await asyncio.sleep(w)
        else: s._start=time.time(); s._timestamp=0
        x=(np.sin(2*math.pi*440*(s.t+np.arange(n))/48000)*8000).astype(np.int16); s.t+=n
        f=av.AudioFrame.from_ndarray(np.stack([x,x],axis=1).reshape(1,-1),format='s16',layout='stereo'); f.sample_rate=48000; f.pts=s._timestamp; f.time_base=fractions.Fraction(1,48000); return f
class Bars(VideoStreamTrack):
    async def recv(s):
        from aiortc.mediastreams import MediaStreamError
        if s.readyState!='live': raise MediaStreamError
        if hasattr(s,'_timestamp'):
            s._timestamp+=1; w=s._start+(s._timestamp/30)-time.time()
            if w>0: await asyncio.sleep(w)
        else: s._start=time.time(); s._timestamp=0
        k=int(time.time()*2)%3
        img=np.zeros((360,480,3),np.uint8); img[:,:,k]=200; img[:,:,(k+1)%3]=60
        f=av.VideoFrame.from_ndarray(img,format='rgb24'); f.pts=s._timestamp; f.time_base=fractions.Fraction(1,30); return f
_bl=os.environ.get('BOTLOG')
LOG=open(_bl,'a') if _bl else None
def log(*a):
    s=time.strftime('%H:%M:%S ')+' '.join(str(x) for x in a); print(s,flush=True)
    if LOG: LOG.write(s+'\n'); LOG.flush()
class Bot:
    def __init__(s,user,video=True):
        s.user=user; s.tok,s.uid=login(user); s.video=video; s.pcs={}; s.call=None; s.chat=None; s.others=[]; s.joined=False; s.stats={}
        s.q={}; s.remote={}
    def send(s,to,kind,payload=None):
        r=http('POST','/rest/v1/call_signals',{'chat_id':s.chat,'call_id':s.call,'from_user':s.uid,'to_user':to,'kind':kind,'payload':payload},tok=s.tok,hdr={'Prefer':'return=minimal'})
        if r: log('send err',r)
    def members(s):
        return [m['user_id'] for m in http('GET','/rest/v1/chat_members?select=user_id&chat_id=eq.'+s.chat,tok=s.tok) if m['user_id']!=s.uid]
    def mkpc(s,peer):
        ice=[RTCIceServer('stun:stun.l.google.com:19302')]
        pc=RTCPeerConnection(RTCConfiguration(ice)); s.pcs[peer]=pc; s.q[peer]=[]; s.stats[peer]={'audio':0,'video':0,'state':''}
        pc.addTrack(Tone())
        if s.video: pc.addTrack(Bars())
        @pc.on('connectionstatechange')
        async def _():
            s.stats[peer]['state']=pc.connectionState; log('conn',peer[:6],pc.connectionState)
        @pc.on('track')
        def _(t):
            async def count():
                try:
                    while True:
                        await t.recv(); s.stats[peer][t.kind]+=1
                except Exception as e: log("track end",t.kind,repr(e))
            asyncio.ensure_future(count()); log('got remote track',t.kind)
        return pc
    async def offer(s,peer):
        pc=s.mkpc(peer); await pc.setLocalDescription(await pc.createOffer())
        s.send(peer,'offer',{'sdp':pc.localDescription.sdp})
    async def on_sig(s,g):
        k=g['kind']; f=g['from_user']; p=g.get('payload') or {}
        log('signal',k,'from',f[:6])
        if k=='invite' and not s.joined and s.auto:
            if time.time()-time.mktime(time.strptime(g['created_at'][:19],'%Y-%m-%dT%H:%M:%S'))+time.timezone>60 and False: return
            s.call=g['call_id']; s.chat=g['chat_id']; s.others=s.members(); s.joined=True
            await asyncio.sleep(1.0)
            for o in s.others: s.send(o,'join')
            return
        if g['call_id']!=s.call or not s.joined: return
        if k in('join','here'):
            if f in s.pcs: return
            if s.uid<f: await s.offer(f)
            elif k=='join': s.send(f,'here')
        elif k=='offer':
            pc=s.mkpc(f); await pc.setRemoteDescription(RTCSessionDescription(p['sdp'],'offer')); await pc.setLocalDescription(await pc.createAnswer())
            s.send(f,'answer',{'sdp':pc.localDescription.sdp})
            for c in s.q[f]: await pc.addIceCandidate(c)
            s.q[f]=[]; s.remote[f]=True
        elif k=='answer':
            await s.pcs[f].setRemoteDescription(RTCSessionDescription(p['sdp'],'answer')); s.remote[f]=True
            for c in s.q[f]: await s.pcs[f].addIceCandidate(c)
            s.q[f]=[]
        elif k=='ice':
            c=candidate_from_sdp(p['candidate'].replace('candidate:','',1)); c.sdpMid=p['sdpMid']; c.sdpMLineIndex=p['sdpMLineIndex']
            if f not in s.pcs: s.q.setdefault(f,[]).append(c); s.pcs.setdefault(f,None)
            elif s.remote.get(f): await s.pcs[f].addIceCandidate(c)
            else: s.q[f].append(c)
        elif k=='bye':
            pc=s.pcs.pop(f,None)
            if pc: await pc.close()
            log('peer left',f[:6])
    async def run(s,auto=True,secs=600):
        s.auto=auto
        last=http('GET','/rest/v1/call_signals?select=id&to_user=eq.'+s.uid+'&order=id.desc&limit=1',tok=s.tok); lastid=last[0]['id'] if last else 0
        log('bot',s.user,s.uid,'ready'); end=time.time()+secs
        while time.time()<end:
            r=http('GET','/rest/v1/call_signals?select=*&to_user=eq.%s&id=gt.%d&order=id.asc'%(s.uid,lastid),tok=s.tok)
            if isinstance(r,list):
                for g in r:
                    lastid=g['id']
                    try: await s.on_sig(g)
                    except Exception as e: log('sig err',repr(e))
            if int(time.time())%5==0:
                for pr,pc in list(s.pcs.items()):
                    if pc is not None: st=s.stats.get(pr,{}); log('stats',pr[:6],st)
            await asyncio.sleep(0.8)
if __name__=='__main__':
    b=Bot(sys.argv[1]); asyncio.run(b.run(True,int(sys.argv[2]) if len(sys.argv)>2 else 600))
