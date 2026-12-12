# SPDX-License-Identifier: GPL-3.0-or-later
"""Two-video, multi-resolution cache fed by the playback transfer itself.

Only the server owns producers. FFmpeg copies the selected upstream tracks to
one growing Matroska file; VLC reads that same file via an unguessable loopback
URL. No separate cache download, re-encoding, external service or new dependency.
"""

import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
KEY = re.compile(r"^[a-f0-9]{64}$")
RESOLUTION = re.compile(r"^[1-9][0-9]{0,4}x[1-9][0-9]{0,4}$")


def video_id(source):
    try:
        url = urlsplit(source)
        host = (url.hostname or "").lower()
        if host in ("youtu.be", "www.youtu.be"):
            candidate = url.path.strip("/").split("/")[0]
        elif host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
            candidate = parse_qs(url.query).get("v", [""])[0]
            if not candidate and url.path.startswith(("/shorts/", "/embed/", "/live/")):
                candidate = url.path.split("/")[2]
        else:
            return None
        return candidate if ID.fullmatch(candidate) else None
    except (TypeError, ValueError, IndexError):
        return None


def source_key(source):
    identifier = video_id(source)
    return hashlib.sha256(identifier.encode()).hexdigest() if identifier else None


def validate_input(url):
    """Only resolved public HTTPS YouTube media, never arbitrary pasted URLs."""
    from apricus.utils import public_http_url

    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        trusted = host.endswith(".googlevideo.com") or host.endswith(".youtube.com")
        return parts.scheme == "https" and trusted and public_http_url(url) is not None
    except (TypeError, ValueError):
        return False


class DiskCache:
    def __init__(self, root):
        self.root = Path(root).absolute()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.root.is_symlink():
            raise ValueError("Invalid cache directory")
        if self.root.stat().st_uid != os.getuid():
            raise ValueError("Cache is not owned by current user")
        os.chmod(self.root, 0o700)
        self._mutex = threading.RLock()
        self.active = set()
        self.pending = set()
        self.usage = {}
        # Discard orphan partials only when no producer still owns their lock.
        for partial in self.root.glob("*/*.mkv.part"):
            if (
                not KEY.fullmatch(partial.parent.name)
                or partial.parent.is_symlink()
                or partial.is_symlink()
            ):
                continue
            try:
                with partial.with_suffix(".lock").open("a+b") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    partial.unlink(missing_ok=True)
            except (OSError, BlockingIOError):
                pass

    @contextmanager
    def index(self):
        with self._mutex, (self.root / "index.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                path = self.root / "index.json"
                data = (
                    json.loads(path.read_text())
                    if path.exists() and path.stat().st_size < 262144
                    else {}
                )
                data = {
                    k: v
                    for k, v in data.items()
                    if KEY.fullmatch(k)
                    and isinstance(v, dict)
                    and isinstance(v.get("variants"), dict)
                    and isinstance(v.get("used", 0), (int, float))
                }
            except (OSError, ValueError, TypeError):
                data = {}
            try:
                yield data
            finally:
                temporary = self.root / ("index." + secrets.token_hex(8) + ".tmp")
                with temporary.open("x", encoding="utf-8") as output:
                    os.chmod(temporary, 0o600)
                    json.dump(data, output)
                    output.flush()
                    os.fsync(output.fileno())
                temporary.replace(self.root / "index.json")
                fcntl.flock(lock, fcntl.LOCK_UN)

    def file(self, key, resolution):
        if not KEY.fullmatch(key) or not RESOLUTION.fullmatch(resolution):
            raise ValueError("Invalid cache key")
        directory = self.root / key
        if directory.is_symlink():
            raise ValueError("Invalid cache directory")
        return directory / (resolution + ".mkv")

    def lookup(self, source, quality, target):
        key = source_key(source)
        if key is None:
            return None
        with self.index() as data:
            entry = data.get(key, {})
            available = []
            has_best = any(
                isinstance(v, dict) and v.get("quality") == "best"
                for v in entry.get("variants", {}).values()
            )
            for resolution, record in entry.get("variants", {}).items():
                if not RESOLUTION.fullmatch(resolution) or not isinstance(record, dict):
                    continue
                path = self.file(key, resolution)
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or path.stat().st_size != record.get("size")
                ):
                    continue
                width, height = map(int, resolution.split("x"))
                # Do not let a cached SD choice suppress an attempt at native HD.
                wanted = int(quality) if quality in ("720", "1080") else target
                if quality == "best":
                    if not has_best:
                        continue
                elif height != wanted:
                    continue
                available.append((height, width, path))
            if not available:
                return None
            height, width, path = max(available)
            entry["used"] = time.time()
            return {"uri": path.as_uri(), "width": width, "height": height, "cached": True}

    def exact(self, key, resolution):
        with self.index() as data:
            record = data.get(key, {}).get("variants", {}).get(resolution, {})
            path = self.file(key, resolution)
            return (
                path
                if path.is_file()
                and not path.is_symlink()
                and path.stat().st_size == record.get("size", -1)
                else None
            )

    def _prune(self, data):
        # Allow a short third-video transition, never evict the playing file.
        if self.pending:
            return
        for key in sorted(data, key=lambda k: data[k].get("used", 0)):
            if len(data) <= 2:
                break
            if key in self.active:
                continue
            directory = self.root / key
            if not directory.is_symlink():
                shutil.rmtree(directory, ignore_errors=True)
            data.pop(key, None)

    def activate(self, sources):
        with self._mutex:
            self.active = {key for source in sources if (key := source_key(source))}
            self.pending.clear()
            now = time.time()
            for key in self.active:
                self.usage[key] = now
            with self.index() as data:
                for key in self.active:
                    if key in data:
                        data[key]["used"] = now
                self._prune(data)

    def commit(self, key, resolution, partial, quality):
        with self.index() as data:
            destination = self.file(key, resolution)
            partial.replace(destination)
            entry = data.setdefault(key, {"variants": {}})
            entry["used"] = self.usage.get(key, entry.get("used", 0))
            entry["variants"][resolution] = {"size": destination.stat().st_size, "quality": quality}
            self._prune(data)
            return destination


class Transfer:
    def __init__(self, manager, key, resolution, video, audio, quality, headers=None, hls=False):
        self.manager = manager
        # HLS input: ffmpeg 6.1 cannot remux it into Matroska ("unknown timestamp").
        self.hls = bool(hls)
        self.key, self.resolution = key, resolution
        self.video, self.audio, self.quality = video, audio, quality
        self.headers = headers or [{}, {}]
        self.path = manager.store.file(key, resolution).with_suffix(".mkv.part")
        self.ready = threading.Event()
        self.done = threading.Event()
        self.error = False
        self.process = None
        self.abort = threading.Event()
        self.token = secrets.token_urlsafe(32)
        self.failure = None

    def run(self):
        self.path.parent.mkdir(mode=0o700, exist_ok=True)
        errors = tempfile.TemporaryFile()
        lock_path = self.path.with_suffix(".lock")
        try:
            with lock_path.open("a+b") as lock:
                # Cross-player/process single flight: never launch a second producer.
                while True:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if self.manager.closed.wait(0.1) or self.abort.is_set():
                            raise RuntimeError("Closed") from None
                existing = self.manager.store.exact(self.key, self.resolution)
                if existing:
                    self.path = existing
                    self.ready.set()
                    return
                if self.manager.closed.is_set():
                    raise RuntimeError("Closed")
                command = self.command()
                self.process = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=errors,
                    pass_fds=(lock.fileno(),),
                )
                while self.process.poll() is None:
                    if self.manager.closed.wait(0.05) or self.abort.is_set():
                        self.process.terminate()
                        break
                    if shutil.disk_usage(self.path.parent).free < 64 * 1024 * 1024:
                        self.process.terminate()
                        raise RuntimeError("Insufficient disk space")
                    if self.path.exists() and self.path.stat().st_size >= 4096:
                        self.ready.set()
                try:
                    code = self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
                    raise RuntimeError("Transfer stopped") from None
                if (
                    code
                    or self.abort.is_set()
                    or self.manager.closed.is_set()
                    or not self.validate()
                ):
                    raise RuntimeError("Incomplete media")
                self.path = self.manager.store.commit(
                    self.key, self.resolution, self.path, self.quality
                )
                self.ready.set()
        except Exception as error:  # Never publish partial media as a cache hit.
            self.error = True
            errors.seek(0, os.SEEK_END)
            errors.seek(max(0, errors.tell() - 8192))
            diagnostic = errors.read().lower()
            # Never put signed media URLs or raw FFmpeg output in the journal.
            self.failure = type(error).__name__
            for marker, category in (
                (b"403", "HTTP403"),
                (b"certificate", "TLSCertificate"),
                (b"timed out", "InputTimeout"),
                (b"invalid data", "InvalidMedia"),
                (b"not in whitelist", "ProtocolRejected"),
            ):
                if marker in diagnostic:
                    self.failure = category
                    break
            logging.getLogger(__name__).warning("[StreamCache] Transfer failed: %s", self.failure)
            if self.process and self.process.poll() is None:
                self.process.kill()
                self.process.wait()
            if self.path.suffix == ".part":
                self.path.unlink(missing_ok=True)
        finally:
            errors.close()
            self.video = self.audio = None
            self.process = None
            self.done.set()
            self.ready.set()

    def command(self):
        command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
        urls = [self.video] + ([self.audio] if self.audio and self.audio != self.video else [])
        for index, url in enumerate(urls):
            headers = self.headers[index]
            if headers:
                command += [
                    "-headers",
                    "".join(f"{key}: {value}\r\n" for key, value in headers.items()),
                ]
            command += [
                "-protocol_whitelist",
                "https,tls,tcp,crypto",
                "-rw_timeout",
                "5000000",
                "-tls_verify",
                "1",
                "-verifyhost",
                urlsplit(url).hostname,
                "-i",
                url,
            ]
        command += [
            "-map",
            "0:v:0",
            "-map",
            "1:a:0" if len(urls) > 1 else "0:a?",
            "-c",
            "copy",
        ]
        if self.hls:
            command += ["-f", "mpegts"]
        else:
            command += ["-f", "matroska", "-cluster_time_limit", "1000"]
        command += ["-flush_packets", "1", str(self.path)]
        return command

    def validate(self):
        try:
            result = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_type,width,height",
                    "-of",
                    "json",
                    str(self.path),
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            )
            dimensions = [
                f"{s.get('width')}x{s.get('height')}"
                for s in json.loads(result.stdout).get("streams", [])
                if s.get("codec_type") == "video"
            ]
            return self.resolution in dimensions
        except (OSError, ValueError, subprocess.SubprocessError):
            return False


class CacheManager:
    def __init__(self, root=None, *, start_server=True):
        root = (
            root
            or Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "apricus" / "videos"
        )
        self.store = DiskCache(root)
        self.jobs = {}
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="apricus-cache")
        self.http = None
        if start_server:
            self.http = ThreadingHTTPServer(("127.0.0.1", 0), CacheHandler)
            self.http.daemon_threads = True
            self.http.manager = self
            threading.Thread(
                target=self.http.serve_forever, daemon=True, name="apricus-cache-http"
            ).start()

    def prepare(self, request):
        source = request.get("source", "")
        key = source_key(source)
        width, height = request.get("width"), request.get("height")
        if key is None or not all(
            isinstance(n, int) and not isinstance(n, bool) and 0 < n < 32768
            for n in (width, height)
        ):
            raise ValueError("Invalid source or resolution")
        quality = request.get("quality", "auto")
        if quality not in {"auto", "720", "1080", "best"}:
            raise ValueError("Invalid quality")
        headers = []
        for field in ("video_headers", "audio_headers"):
            values = request.get(field, {})
            if not isinstance(values, dict):
                raise ValueError("Invalid headers")
            allowed = {}
            for name, value in values.items():
                if name not in {"User-Agent", "Referer", "Origin"}:
                    continue
                if (
                    not isinstance(value, str)
                    or len(value) > 2048
                    or any(c in value for c in "\r\n")
                ):
                    raise ValueError("Invalid headers")
                allowed[name] = value
            headers.append(allowed)
        resolution = f"{width}x{height}"
        existing = self.store.exact(key, resolution)
        if existing:
            if quality == "best":
                with self.store.index() as data:
                    data[key]["variants"][resolution]["quality"] = "best"
            return {"uri": existing.as_uri(), "width": width, "height": height, "cached": True}
        video, audio = request.get("video"), request.get("audio")
        if not validate_input(video) or (audio and not validate_input(audio)):
            raise ValueError("Invalid resolved media")
        with self.lock:
            identity = (key, resolution)
            job = self.jobs.get(identity)
            if job is not None and request.get("retry") is True and not job.done.is_set():
                # An alternative input must not silently reuse a stalled producer.
                # Its replacement waits on the same file lock before opening media.
                job.abort.set()
                job = None
            if job is None or job.error:
                live_keys = {j.key for j in self.jobs.values() if not j.done.is_set()}
                if len(live_keys | {key}) > 2:
                    stale = [
                        j
                        for j in self.jobs.values()
                        if not j.done.is_set() and j.key not in self.store.active and j.key != key
                    ]
                    for old in stale:
                        old.abort.set()
                job = Transfer(
                    self,
                    key,
                    resolution,
                    video,
                    audio,
                    quality,
                    headers,
                    hls=request.get("hls") is True,
                )
                self.jobs[identity] = job
                self.store.pending.add(key)
                self.pool.submit(job.run)
            if self.http is None:
                raise RuntimeError("Local streaming server unavailable")
            uri = f"http://127.0.0.1:{self.http.server_port}/{job.token}"
            return {"uri": uri, "width": width, "height": height, "cached": False}

    def activate(self, sources):
        self.store.activate(sources)
        with self.lock:
            self.jobs = {
                identity: job
                for identity, job in self.jobs.items()
                if not job.done.is_set() or job.path.is_file()
            }

    def close(self):
        self.closed.set()
        if self.http:
            self.http.shutdown()
            self.http.server_close()
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.store.activate([])


class CacheHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass  # Never log signed URLs, local tokens or paths.

    def do_HEAD(self):
        self.serve(head=True)

    def do_GET(self):
        self.serve(head=False)

    def serve(self, *, head):
        manager = self.server.manager
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}" or self.headers.get(
            "Origin"
        ):
            self.send_error(403)
            return
        token = self.path.removeprefix("/")
        with manager.lock:
            job = next(
                (job for job in manager.jobs.values() if secrets.compare_digest(job.token, token)),
                None,
            )
        if job is None:
            self.send_error(404)
            return
        if not job.ready.wait(4) or job.error:
            self.send_error(503)
            return
        # Open before sending headers: promotion renames the growing file.
        # An open descriptor remains valid across that rename.
        source = None
        for _ in range(10):
            try:
                source = job.path.open("rb")
                break
            except FileNotFoundError:
                job.done.wait(0.01)
        if source is None:
            self.send_error(503)
            return
        complete = job.done.is_set()
        size = os.fstat(source.fileno()).st_size
        try:
            start, end = 0, size - 1
            range_ = self.headers.get("Range") if complete else None
            if range_:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_)
                if not match or not any(match.groups()):
                    self.send_error(416)
                    return
                left, right = match.groups()
                if left:
                    start = int(left)
                    end = min(int(right), end) if right else end
                else:
                    start = max(0, size - int(right))
                if start > end:
                    self.send_error(416)
                    return
            self.send_response(206 if range_ else 200)
            self.send_header("Content-Type", "video/x-matroska")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Accept-Ranges", "bytes" if complete else "none")
            if complete:
                self.send_header("Content-Length", str(end - start + 1))
                if range_:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            if head:
                return
            try:
                with source:
                    source.seek(start)
                    remaining = end - start + 1 if complete else None
                    while not manager.closed.is_set():
                        data = source.read(
                            min(65536, remaining) if remaining is not None else 65536
                        )
                        if data:
                            if not complete:
                                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                            else:
                                self.wfile.write(data)
                                remaining -= len(data)
                                if remaining <= 0:
                                    break
                        elif job.done.is_set():
                            # Bytes may have arrived between read(EOF) and done.
                            if source.tell() < os.fstat(source.fileno()).st_size:
                                continue
                            break
                        else:
                            job.done.wait(0.05)
                    if not complete:
                        if job.error:
                            self.close_connection = True
                        else:
                            self.wfile.write(b"0\r\n\r\n")
            except (OSError, ValueError):
                self.close_connection = True
        finally:
            source.close()
