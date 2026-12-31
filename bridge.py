#!/usr/bin/env python3
"""Metadata bridge: shairport-sync -> Icecast.

Reads the shairport-sync metadata pipe (title/artist/album) and
updates the current title through the Icecast admin endpoint
(/admin/metadata?mode=updinfo) for the mountpoint.

Pipe format (shairport-sync):
    <item><type>636f7265</type><code>6d696e6d</code><length>5</length>
    <data encoding="base64">...</data></item>
type/code are four ASCII characters encoded in hex ("core"/"minm" = title, etc.).
"""
import base64
import io
import json
from pathlib import Path
from PIL import Image
import os
import re
import select
import sys
import time
import urllib.parse
import urllib.request
import uuid

PIPE = os.environ.get("META_PIPE", "/tmp/aic/metadata")
HOST = os.environ.get("ICECAST_HOST", "127.0.0.1")
PORT = int(os.environ.get("ICECAST_PORT", "8000"))
MOUNT = os.environ.get("ICECAST_MOUNT", "/musik.mp3")
ADMIN_USER = os.environ.get("ICECAST_ADMIN_USER", "admin")
ADMIN_PASS = os.environ.get("ICECAST_ADMIN_PASSWORD", "")
IDLE_TEXT = os.environ.get("IDLE_TEXT", "")

ITEM = re.compile(
    r"<item><type>([0-9a-f]{8})</type><code>([0-9a-f]{8})</code>"
    r"<length>(\d+)</length>(?:\s*<data encoding=\"base64\">(.*?)</data>)?</item>",
    re.S,
)

# Hex-encoded four-character codes
CORE = "636f7265"  # core
SSNC = "73736e63"  # ssnc (from shairport-sync itself)
TITLE = "6d696e6d"  # minm
ARTIST = "61736172"  # asar
ALBUM = "6173616c"  # asal
MDST = "6d647374"  # mdst: metadata block begins
MDEN = "6d64656e"  # mden: metadata block ends
PBEG = "70626567"  # pbeg: playback starts
PICT = "50494354"  # Artwork from shairport-sync
PEND = "70656e64"  # pend: playback ends


def log(msg):
    print(f"[bridge] {msg}", flush=True)


def push(text):
    """Send the title to Icecast; raises on errors."""
    query = urllib.parse.urlencode(
        {"mode": "updinfo", "mount": MOUNT, "song": text, "charset": "UTF-8"}
    )
    req = urllib.request.Request(f"http://{HOST}:{PORT}/admin/metadata?{query}")
    token = base64.b64encode(f"{ADMIN_USER}:{ADMIN_PASS}".encode()).decode()
    req.add_header("Authorization", "Basic " + token)
    with urllib.request.urlopen(req, timeout=5) as resp:
        resp.read()


def format_song(artist, title):
    if artist and title:
        return f"{artist} - {title}"
    return title or artist or ""


class State:
    def __init__(self):
        self.artist = ""
        self.title = ""
        self.in_bundle = False
        self.album = ""
        self.cover = None
        self.generation = uuid.uuid4().hex
        self.publish()
        self.pending = None  # text pending delivery
        self.sent = None  # last successfully delivered text
        self.retry_at = 0.0

    def publish(self):
        data = {"generation": self.generation, "title": self.title,
                "artist": self.artist, "album": self.album,
                "cover": base64.b64encode(self.cover).decode() if self.cover else ""}
        temp = Path('/run/aic/track.tmp')
        temp.write_text(json.dumps(data), encoding='utf-8')
        temp.replace('/run/aic/track.json')

    def artwork(self, encoded):
        try:
            raw = base64.b64decode(''.join(encoded.split()), validate=True)
            if len(raw) > 4_000_000:
                raise ValueError('artwork exceeds 4 MB')
            with Image.open(io.BytesIO(raw)) as image:
                image.thumbnail((320, 320))
                image = image.convert('RGB')
                result = io.BytesIO()
                image.save(result, format='JPEG', quality=65, optimize=True)
                cover = result.getvalue()
            if len(cover) > 48000:
                raise ValueError('JPEG exceeds 48 KB')
            if cover != self.cover:
                self.cover = cover
                self.generation = uuid.uuid4().hex
            self.publish()
            log(f'Artwork received: JPEG {len(cover)} bytes')
        except (ValueError, OSError) as exc:
            log(f'Artwork rejected: {exc}')

    def want(self, text):
        if text != self.sent:
            self.pending = text
            self.retry_at = 0.0

    def handle(self, typ, code, data, encoded=None):
        if typ == CORE and code in (TITLE, ARTIST, ALBUM):
            if code == TITLE:
                self.title = data
            elif code == ARTIST:
                self.artist = data
            elif code == ALBUM:
                self.album = data
            self.publish()
            if not self.in_bundle:
                self.want(format_song(self.artist, self.title))
        elif typ == SSNC:
            if code == PICT:
                self.artwork(encoded or "")
            elif code == MDST:
                self.in_bundle = True
            elif code == MDEN:
                self.in_bundle = False
                self.want(format_song(self.artist, self.title))
            elif code == PBEG:
                self.artist = self.title = self.album = ""
                self.cover = None
                self.generation = uuid.uuid4().hex
                self.publish()
            elif code == PEND:
                self.artist = self.title = self.album = ""
                self.cover = None
                self.generation = uuid.uuid4().hex
                self.publish()
                self.want(IDLE_TEXT)

    def flush(self):
        if self.pending is None or time.monotonic() < self.retry_at:
            return
        text = self.pending
        try:
            push(text)
        except Exception as exc:  # Mount may not exist yet: retry later
            log(f"Icecast update failed ({exc}); retrying in 3 s")
            self.retry_at = time.monotonic() + 3
            return
        self.sent = text
        self.pending = None
        log(f"Title updated: {text!r}")


def decode(b64):
    if not b64:
        return ""
    try:
        return base64.b64decode(b64).decode("utf-8", errors="replace").strip()
    except Exception:
        return ""


def consume(buf, state):
    """Process complete items in the buffer and return the remainder."""
    last = 0
    for m in ITEM.finditer(buf):
        state.handle(m.group(1), m.group(2), decode(m.group(4)) if m.group(2) != PICT else "", m.group(4))
        last = m.end()
    rest = buf[last:]
    if len(rest) > 6_000_000:  # junk/cover art: avoid unbounded buffering
        rest = ""
    return rest


def main():
    state = State()
    log(f"Waiting for metadata pipe {PIPE}, target {HOST}:{PORT}{MOUNT}")
    while True:
        if not os.path.exists(PIPE):
            time.sleep(1)
            continue
        fd = os.open(PIPE, os.O_RDONLY | os.O_NONBLOCK)
        buf = ""
        try:
            while True:
                ready, _, _ = select.select([fd], [], [], 1.0)
                if ready:
                    chunk = os.read(fd, 65536)
                    if not chunk:  # writer disconnected (shairport-sync restarted)
                        time.sleep(0.5)
                        break
                    buf = consume(buf + chunk.decode("ascii", errors="ignore"), state)
                state.flush()
        finally:
            os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
