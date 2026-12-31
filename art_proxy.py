#!/usr/bin/env python3
"""Experimental MP3 proxy with initial ID3/APIC and dynamic ICY StreamUrl."""
import base64
import json
import os
import re
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

PORT = int(os.environ.get('AIC_ART_PORT', '8001'))
SOURCE_PORT = int(os.environ.get('AIC_ICE_PORT', '8000'))
MOUNT = os.environ.get('AIC_MOUNT', '/musik.mp3')
STATE = Path('/run/aic/track.json')
INTERVAL = 65536


def snapshot():
    try:
        return json.loads(STATE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def cover_bytes(meta):
    try:
        data = base64.b64decode(meta.get('cover', ''), validate=True)
        return data if data.startswith(b'\xff\xd8') and len(data) <= 48000 else b''
    except ValueError:
        return b''


def syncsafe(n):
    return bytes(((n >> 21) & 127, (n >> 14) & 127, (n >> 7) & 127, n & 127))


def frame(name, data):
    return name.encode('ascii') + len(data).to_bytes(4, 'big') + b'\0\0' + data


def id3(meta):
    frames = []
    for key, tag in [('title', 'TIT2'), ('artist', 'TPE1'), ('album', 'TALB')]:
        if meta.get(key):
            frames.append(frame(tag, b'\x01\xff\xfe' + meta[key].encode('utf-16-le') + b'\0\0'))
    cover = cover_bytes(meta)
    if cover:
        frames.append(frame('APIC', b'\x00image/jpeg\x00\x03\x00' + cover))
    body = b''.join(frames)
    tag = b'ID3\x03\x00\x00' + syncsafe(len(body)) + body if body else b''
    if len(tag) >= INTERVAL:
        frames = [f for f in frames if not f.startswith(b'APIC')]
        body = b''.join(frames)
        tag = b'ID3\x03\x00\x00' + syncsafe(len(body)) + body if body else b''
        cover = b''
    return tag, len(cover)


def icy_block(meta, cover_url):
    title = ' - '.join(x for x in (meta.get('artist', ''), meta.get('title', '')) if x)
    def escape(text):
        return text.replace('\\', '\\\\').replace("'", "\\'").replace('\r', ' ').replace('\n', ' ')
    payload = f"StreamTitle='{escape(title)}';"
    if cover_url and cover_bytes(meta):
        payload += f"StreamUrl='{escape(cover_url)}';"
    raw = payload.encode('utf-8')[:4080]
    blocks = (len(raw) + 15) // 16
    return bytes([blocks]) + raw.ljust(blocks * 16, b'\0')


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'

    def cover_url(self, meta):
        # Only use a syntactically safe Host header, never arbitrary URL content.
        host = self.headers.get('Host', '').strip()
        if not re.fullmatch(r'[A-Za-z0-9.\-:\[\]]{1,255}', host):
            host = f'{self.server.server_address[0]}:{PORT}'
        return f'http://{host}/cover.jpg?v={meta.get("generation", 0)}'

    def do_GET(self):
        path = self.path.split('?', 1)[0]
        if path == '/cover.jpg':
            cover = cover_bytes(snapshot())
            if not cover:
                self.send_error(404, 'No artwork available')
                return
            self.send_response(200)
            self.send_header('Content-Type', 'image/jpeg')
            self.send_header('Content-Length', str(len(cover)))
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate')
            self.end_headers()
            self.wfile.write(cover)
            return
        if path != MOUNT:
            self.send_error(404)
            return
        want_icy = self.headers.get('Icy-MetaData', '0').strip() == '1'
        try:
            request = Request(f'http://127.0.0.1:{SOURCE_PORT}{MOUNT}', headers={'Icy-MetaData': '0'})
            with urlopen(request, timeout=15) as upstream:
                self.send_response(200)
                self.send_header('Content-Type', 'audio/mpeg')
                self.send_header('Cache-Control', 'no-store, no-transform')
                if want_icy:
                    self.send_header('icy-metaint', str(INTERVAL))
                self.send_header('Connection', 'close')
                self.end_headers()
                tag, cover_size = id3(snapshot())
                print(f'[art-proxy] Initial ID3: {len(tag)} bytes; APIC: {cover_size} bytes; ICY: {want_icy}', flush=True)
                if tag:
                    self.wfile.write(tag)
                count = len(tag) if want_icy else 0
                while True:
                    chunk = upstream.read(min(4096, INTERVAL - count) if want_icy else 4096)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    if want_icy:
                        count += len(chunk)
                        if count == INTERVAL:
                            meta = snapshot()
                            self.wfile.write(icy_block(meta, self.cover_url(meta)))
                            count = 0
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            print(f'[art-proxy] Stream error: {exc}', flush=True)

    def log_message(self, fmt, *args):
        print('[art-proxy] ' + fmt % args, flush=True)


if __name__ == '__main__':
    print(f'[art-proxy] Port {PORT}, source {SOURCE_PORT}{MOUNT}', flush=True)
    ThreadingHTTPServer(('0.0.0.0', PORT), Handler).serve_forever()
