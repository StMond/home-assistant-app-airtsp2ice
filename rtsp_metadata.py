#!/usr/bin/env python3
"""RTSP2Ice standard ICY metadata and JPEG endpoints."""
import io,json,os,time,threading,uuid,re
from datetime import datetime
from urllib.request import Request,urlopen
from urllib.parse import quote
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from PIL import Image
PORT=int(os.environ.get('RTSP_ART_PORT','8002'))
ICE=int(os.environ.get('ICE_PORT','8000'))
TOKEN=os.environ.get('SUPERVISOR_TOKEN','')
lock=threading.RLock()
items={}
def get(url,auth=False):
    headers={'Accept':'image/*'}
    if auth: headers['Authorization']='Bearer '+TOKEN
    with urlopen(Request(url,headers=headers),timeout=8) as r:
        raw=r.read(4000001)
    if len(raw)>4000000: raise ValueError('snapshot too large')
    return raw
def convert(raw, resolution=320, quality=75, max_kb=48):
    """Stretch the full image to a square and honor the JPEG size limit."""
    resolution = max(128, min(1280, int(resolution)))
    quality = max(20, min(95, int(quality)))
    limit = max(16, min(1024, int(max_kb))) * 1024
    with Image.open(io.BytesIO(raw)) as image:
        image = image.convert('RGB').resize(
            (resolution, resolution), Image.Resampling.LANCZOS)
        # Start at the requested quality. Lower it only if necessary to
        # satisfy the configured maximum file size.
        for q in [quality] + list(range(quality - 5, 14, -5)):
            out = io.BytesIO()
            image.save(out, format='JPEG', quality=q, optimize=True)
            if out.tell() <= limit:
                return out.getvalue()
    raise ValueError(f'JPEG exceeds {max_kb} KB even at reduced quality')
def poll():
    while True:
        now=time.monotonic()
        for path,item in list(items.items()):
            entity=item['entity']
            if entity and now>=item['sensor_due']:
                try:
                    obj=json.loads(get('http://supervisor/core/api/states/'+quote(entity,safe=''),True))
                    dt=datetime.fromisoformat(obj['last_changed'].replace('Z','+00:00')).astimezone()
                    with lock:item['title']=f"{item['name']} | {obj['state']} | {dt:%d.%m.%Y %H:%M:%S}"
                except Exception as e:print(f'[rtsp-meta] {path}: sensor: {e}',flush=True)
                item['sensor_due']=now+2
            if (item['url'] or item['camera']) and now>=item['cover_due']:
                try:
                    url=item['url'] or ('http://supervisor/core/api/camera_proxy/'+quote(item['camera'],safe=''))
                    jpg=convert(get(url,not bool(item['url'])),
                        item['resolution'], item['quality'], item['max_kb'])
                    with lock:
                        if jpg!=item['cover']:
                            item['cover']=jpg;item['uuid']=uuid.uuid4().hex
                except Exception as e:print(f'[rtsp-meta] {path}: cover: {e}',flush=True)
                item['cover_due']=now+item['interval']
        time.sleep(.5)
def block(title,url):
    def esc(s):return s.replace('\\','\\\\').replace("'","\\'").replace('\r',' ').replace('\n',' ')
    text=f"StreamTitle='{esc(title)}';"+(f"StreamUrl='{esc(url)}';" if url else '')
    raw=text.encode('utf-8')[:4080];n=(len(raw)+15)//16
    return bytes([n])+raw.ljust(n*16,b'\0')
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path=self.path.split('?',1)[0]
        item=items.get(path)
        is_jpg=False
        if not item:
            item=next((i for i in items.values() if i['jpgpath']==path),None)
            is_jpg=bool(item)
        if not item:self.send_error(404);return
        if is_jpg:
            with lock:jpg=item['cover']
            if not jpg:self.send_error(404);return
            self.send_response(200);self.send_header('Content-Type','image/jpeg');self.send_header('Content-Length',str(len(jpg)));self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(jpg);return
        icy=self.headers.get('Icy-MetaData','0').strip()=='1'
        try:
            with urlopen(Request(f'http://127.0.0.1:{ICE}{path}',headers={'Icy-MetaData':'0'}),timeout=15) as upstream:
                self.send_response(200);self.send_header('Content-Type','audio/mpeg');self.send_header('Cache-Control','no-store');
                self.send_header('icy-name',item['name']);self.send_header('icy-description',item['description']);
                if icy:self.send_header('icy-metaint','65536')
                self.end_headers();count=0
                while True:
                    data=upstream.read(min(4096,65536-count) if icy else 4096)
                    if not data:break
                    self.wfile.write(data)
                    if icy:
                        count+=len(data)
                        if count==65536:
                            with lock:title=item['title'];token=item['uuid'] if item['cover'] else ''
                            host=self.headers.get('Host','')
                            if not re.fullmatch(r'[A-Za-z0-9.\-:\[\]]{1,255}',host):host=f'127.0.0.1:{PORT}'
                            url=f'http://{host}{item["jpgpath"]}?v={token}' if token else ''
                            self.wfile.write(block(title,url));count=0
        except (BrokenPipeError,ConnectionResetError):pass
        except Exception as e:print(f'[rtsp-meta] stream {path}: {e}',flush=True)
    def log_message(self,fmt,*args):print('[rtsp-meta] '+fmt%args,flush=True)
def main():
    with open('/run/aic/rtsp-options.json') as f:opts=json.load(f)
    for r in opts['relays']:
        if not r.get('enabled'):continue
        path='/'+r['mount'].lstrip('/')
        if not path.endswith('.mp3'):print('[rtsp-meta] only MP3 ICY proxy supported:',path,flush=True);continue
        stem=path.rsplit('.',1)[0]
        name=r.get('server_name') or r.get('name') or stem
        description=r.get('server_description') or name
        entity=r.get('sensor_entity') or ''
        # A sensor is optional: cover polling and static metadata are independent.
        items[path]=dict(name=name,description=description,
            title=name if entity else description,entity=entity,
            camera=r.get('cover_camera') or '',url=r.get('cover_url') or '',
            interval=max(2,int(r.get('cover_interval') or 10)),
            resolution=int(r.get('cover_resolution') or 320),
            quality=int(r.get('cover_quality') or 75),
            max_kb=int(r.get('cover_max_kb') or 48),cover=None,
            uuid=uuid.uuid4().hex,jpgpath=stem+'.jpg',sensor_due=0,cover_due=0)
    threading.Thread(target=poll,daemon=True).start()
    print('[rtsp-meta] listening:',PORT,'mounts:',list(items),flush=True)
    ThreadingHTTPServer(('0.0.0.0',PORT),Handler).serve_forever()
if __name__=='__main__':main()
