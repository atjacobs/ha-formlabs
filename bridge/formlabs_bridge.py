#!/usr/bin/env python3
"""formlabs-bridge: a small authenticated file and print service next to PreFormServer.

Home Assistant cannot see PreFormServer's filesystem, and PreFormServer only loads
.form files from paths it can read. This service runs beside it (sharing the jobs
directory) and gives the Home Assistant integration exactly what it needs:

  GET    /health                                 liveness, no auth
  GET    /api/info                               bridge + PreFormServer version, folders
  GET    /api/devices                            real (non-virtual) printers PreFormServer knows
  GET    /api/files/<folder>                     .form files in queue/ or archive/, with metadata
  PUT    /api/files/<folder>/<name>              upload a .form (request body is the file)
  DELETE /api/files/<folder>/<name>              delete it
  POST   /api/files/<folder>/<name>/move         {"to": "archive"} move between folders
  GET    /api/files/<folder>/<name>/thumbnail    the PNG PreForm embeds in the .form
  POST   /api/print                              {"folder","name","printer","job_name","archive"}

Every /api/ call needs "Authorization: Bearer $BRIDGE_TOKEN". Standard library only.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import queue
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

VERSION = "0.4.0"

TOKEN = os.environ.get("BRIDGE_TOKEN", "")
PREFORM_URL = os.environ.get("PREFORM_URL", "http://preform:44388").rstrip("/")
JOBS_DIR = os.environ.get("JOBS_DIR", "/jobs")
PREFORM_JOBS_DIR = os.environ.get("PREFORM_JOBS_DIR", "Z:/jobs").rstrip("/")
FOLDERS = {
    "queue": os.environ.get("QUEUE_SUBDIR", "queue"),
    "archive": os.environ.get("ARCHIVE_SUBDIR", "archive"),
}
PORT = int(os.environ.get("PORT", "44389"))
BIND = os.environ.get("BIND", "0.0.0.0")
# Printers to (re)discover by IP: PreFormServer in Docker can't see mDNS from another subnet.
PRINTERS = [p.strip() for p in os.environ.get("PREFORM_PRINTERS", "").split(",") if p.strip()]
DISCOVER_EVERY_S = int(os.environ.get("DISCOVER_EVERY_S", "600"))
MAX_UPLOAD = int(os.environ.get("MAX_UPLOAD_MB", "1024")) * 1024 * 1024
CACHE_FILE = os.path.join(JOBS_DIR, ".formlabs-bridge-cache.json")
# Renders for .form files that carry no thumbnail of their own (e.g. saved by desktop PreForm).
THUMB_DIR = os.path.join(JOBS_DIR, ".thumbs")

FORM_MAGIC = b"Formlabs Form"
PNG_START = b"\x89PNG\r\n\x1a\n"
PNG_END = b"IEND\xaeB`\x82"
NAME_RE = re.compile(r"^[^/\\\x00]{1,200}\.form$", re.IGNORECASE)

log = logging.getLogger("formlabs-bridge")

# PreFormServer keeps scenes in memory and is single-tenant; one heavy call at a time.
_preform_lock = threading.Lock()
_cache_lock = threading.Lock()
_meta_queue: "queue.Queue[tuple[str, str]]" = queue.Queue()
_meta_pending: set[str] = set()


class BridgeError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# --- PreFormServer -----------------------------------------------------------------

# PreFormServer's v1 Local API (PreForm 3.64 and later):
# https://developer.formlabs.com/api-reference/
OPERATION_POLL_S = 0.5


def _error_text(path: str, envelope: object, fallback: str) -> str:
    """'<code>: <message>' from a v1 error envelope {"error": {"code", "message"}}."""
    error = envelope.get("error") if isinstance(envelope, dict) else None
    if isinstance(error, dict) and (error.get("code") or error.get("message")):
        code, message = error.get("code"), error.get("message")
        return f"PreFormServer {path}: {message or code}" + (f" ({code})" if code and message else "")
    return f"PreFormServer {path}: {fallback}"


def preform_raw(method: str, path: str, body: dict | None = None, timeout: float = 120) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(PREFORM_URL + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", "replace")[:2000]
        try:
            envelope = json.loads(detail)
        except ValueError:
            envelope = None
        raise BridgeError(HTTPStatus.BAD_GATEWAY, _error_text(path.split("?")[0], envelope, detail[:500] or str(err))) from err
    except (urllib.error.URLError, OSError) as err:
        raise BridgeError(HTTPStatus.BAD_GATEWAY, f"PreFormServer unreachable: {err}") from err
    if not raw:
        return status, {}
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, {}


def preform(method: str, path: str, body: dict | None = None, timeout: float = 120) -> dict:
    return preform_raw(method, path, body, timeout)[1]


def preform_op(path: str, body: dict, timeout: float) -> dict:
    """Run a long call as an asynchronous operation and wait for its result.

    Avoids the server's 600 s limit on synchronous calls and returns the
    operation's error envelope (code and message) when it fails.
    """
    status, reply = preform_raw("POST", f"{path}?async=true", body, timeout=60)
    operation_id = reply.get("operation_id")
    if status != HTTPStatus.ACCEPTED or not operation_id:
        return reply  # finished synchronously
    deadline = time.monotonic() + timeout
    while True:
        op = preform("GET", f"/v1/operation/get/?operation_id={operation_id}&mode=oneshot", timeout=30)
        state = op.get("status")
        if state == "SUCCEEDED":
            return op.get("result") or {}
        if state in ("FAILED", "CANCELED"):
            raise BridgeError(HTTPStatus.BAD_GATEWAY, _error_text(path, op.get("result"), state.lower()))
        if state != "IN_PROGRESS":
            raise BridgeError(HTTPStatus.BAD_GATEWAY, f"PreFormServer {path}: unexpected operation status {state!r}")
        if time.monotonic() > deadline:
            try:  # don't leave it running; not every operation can be canceled
                preform("POST", "/v1/operation/cancel/", {"operation_id": operation_id}, timeout=30)
            except BridgeError:
                pass
            raise BridgeError(HTTPStatus.GATEWAY_TIMEOUT, f"PreFormServer {path}: no result after {timeout:.0f} s")
        time.sleep(OPERATION_POLL_S)


def load_scene(folder: str, name: str) -> dict:
    """Open a .form file; return its (first) scene's full state plus ``scene_count``.

    A .form file can hold several print jobs, each opened as its own scene. All
    but the first are deleted right away; ``scene_count`` tells the caller.
    """
    opened = preform_op("/v1/scene/open/", {"file": preform_path(folder, name)}, timeout=600)
    scene_ids = [s.get("scene_id") for s in opened.get("scenes") or [] if s.get("scene_id")]
    if not scene_ids:
        raise BridgeError(HTTPStatus.UNPROCESSABLE_ENTITY, f"{name} holds no print job")
    for extra in scene_ids[1:]:
        delete_scene(extra)
    try:
        scene = preform("POST", "/v1/scene/get/", {"scene_id": scene_ids[0]}, timeout=120)
    except BridgeError:
        delete_scene(scene_ids[0])
        raise
    scene.setdefault("id", scene_ids[0])
    scene["scene_count"] = len(scene_ids)
    return scene


def delete_scene(scene_id: str) -> None:
    try:
        preform("DELETE", "/v1/scene/delete/", {"scene_id": scene_id}, timeout=60)
    except BridgeError as err:
        log.warning("could not delete scene %s: %s", scene_id, err.message)


# --- files ---------------------------------------------------------------------------

def folder_dir(folder: str) -> str:
    if folder not in FOLDERS:
        raise BridgeError(HTTPStatus.NOT_FOUND, f"unknown folder {folder!r}")
    path = os.path.join(JOBS_DIR, FOLDERS[folder])
    os.makedirs(path, exist_ok=True)
    return path


def check_name(name: str) -> str:
    if not NAME_RE.match(name) or name.startswith(".") or name in (".", ".."):
        raise BridgeError(HTTPStatus.BAD_REQUEST, "file name must be a plain name ending in .form")
    return name


def file_path(folder: str, name: str) -> str:
    return os.path.join(folder_dir(folder), check_name(name))


def preform_path(folder: str, name: str) -> str:
    return f"{PREFORM_JOBS_DIR}/{FOLDERS[folder]}/{check_name(name)}"


def existing(folder: str, name: str) -> str:
    path = file_path(folder, name)
    if not os.path.isfile(path):
        raise BridgeError(HTTPStatus.NOT_FOUND, f"{folder}/{name} not found")
    return path


def unique_target(directory: str, name: str) -> str:
    target = os.path.join(directory, name)
    if not os.path.exists(target):
        return target
    stem = name[: -len(".form")]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    n = 0
    while True:
        candidate = os.path.join(directory, f"{stem} ({stamp}{'-' + str(n) if n else ''}).form")
        if not os.path.exists(candidate):
            return candidate
        n += 1


def extract_thumbnail(path: str) -> bytes | None:
    """PreForm stores a PNG render of the build platform inside every .form file."""
    with open(path, "rb") as handle:
        head = handle.read(8 * 1024 * 1024)
        start = head.find(PNG_START)
        if start < 0:
            return None
        end = head.find(PNG_END, start)
        if end < 0:
            handle.seek(start)
            data = handle.read(64 * 1024 * 1024)
            end = data.find(PNG_END)
            return data[: end + len(PNG_END)] if end >= 0 else None
        return head[start : end + len(PNG_END)]


def render_path(folder: str, name: str) -> str:
    return os.path.join(THUMB_DIR, folder, name + ".png")


def fresh_render(folder: str, name: str, source: str) -> bytes | None:
    path = render_path(folder, name)
    try:
        if os.path.getmtime(path) >= os.path.getmtime(source):
            with open(path, "rb") as handle:
                return handle.read()
    except OSError:
        pass
    return None


def render_scene(scene_id: str, folder: str, name: str) -> None:
    """Have PreFormServer render the loaded scene into THUMB_DIR. Caller holds _preform_lock."""
    os.makedirs(os.path.join(THUMB_DIR, folder), exist_ok=True)
    target = f"{PREFORM_JOBS_DIR}/.thumbs/{folder}/{name}.png"
    preform_op("/v1/scene/render/", {"scene_id": scene_id, "file": target, "image_size_px": 512}, timeout=300)


def thumbnail(folder: str, name: str) -> bytes | None:
    """The PNG embedded in the file, else a cached render, else render one now."""
    path = existing(folder, name)
    png = extract_thumbnail(path)
    if png:
        return png
    png = fresh_render(folder, name, path)
    if png:
        return png
    with _preform_lock:
        png = fresh_render(folder, name, path)  # another request may have rendered it meanwhile
        if png:
            return png
        scene_id = load_scene(folder, name).get("id")
        try:
            render_scene(scene_id, folder, name)
        finally:
            if scene_id:
                delete_scene(scene_id)
    return fresh_render(folder, name, path)


def move_render(folder: str, name: str, to_folder: str | None, to_name: str | None) -> None:
    src = render_path(folder, name)
    if not os.path.exists(src):
        return
    if to_folder is None:
        os.remove(src)
        return
    os.makedirs(os.path.join(THUMB_DIR, to_folder), exist_ok=True)
    os.replace(src, render_path(to_folder, to_name))
    os.utime(render_path(to_folder, to_name))


# --- metadata cache --------------------------------------------------------------------

def _load_cache() -> dict:
    try:
        with open(CACHE_FILE, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


_cache: dict = {}


def _save_cache() -> None:
    tmp = CACHE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(_cache, handle)
    os.replace(tmp, CACHE_FILE)


def _fingerprint(path: str) -> str:
    st = os.stat(path)
    return f"{st.st_size}:{int(st.st_mtime)}"


def cached_meta(folder: str, name: str, path: str) -> dict | None:
    key = f"{folder}/{name}"
    fp = _fingerprint(path)
    with _cache_lock:
        entry = _cache.get(key)
        if entry and entry.get("fp") == fp:
            return entry.get("meta")
        if key not in _meta_pending:
            _meta_pending.add(key)
            _meta_queue.put((folder, name))
    return None


def compute_meta(folder: str, name: str) -> dict:
    path = existing(folder, name)
    needs_render = extract_thumbnail(path) is None and fresh_render(folder, name, path) is None
    with _preform_lock:
        scene = load_scene(folder, name)
        scene_id = scene.get("id")
        try:
            if needs_render:
                try:
                    render_scene(scene_id, folder, name)
                except BridgeError as err:
                    log.info("no render for %s: %s", name, err.message)
            estimate = {}
            # The full calculation works for every machine; the fast estimate doesn't
            # support some (Form 4), so it is only the fallback.
            for path, call in (
                ("calculate", lambda: preform_op("/v1/scene/calculate-print-time/", {"scene_id": scene_id}, timeout=900)),
                ("estimate", lambda: preform("POST", "/v1/scene/estimate-print-time/", {"scene_id": scene_id}, timeout=600)),
            ):
                try:
                    estimate = call()
                    break
                except BridgeError as err:
                    log.info("no print time for %s (%s): %s", name, path, err.message)
        finally:
            if scene_id:
                delete_scene(scene_id)
    settings = scene.get("scene_settings") or {}
    usage = scene.get("material_usage") or {}
    thickness = settings.get("layer_thickness_mm")
    try:
        thickness = float(thickness) if thickness is not None else None
    except (TypeError, ValueError):
        thickness = None
    return {
        "machine_type": settings.get("machine_type"),
        "material_code": settings.get("material_code"),
        "layer_thickness_mm": thickness,
        "print_setting": settings.get("print_setting"),
        "layer_count": scene.get("layer_count"),
        "volume_ml": usage.get("volume_ml"),
        "model_count": len(scene.get("models") or []),
        "print_time_s": estimate.get("total_print_time_s"),
        "preprint_time_s": estimate.get("preprint_time_s"),
        "job_count": scene.get("scene_count", 1),
    }


def meta_worker() -> None:
    while True:
        folder, name = _meta_queue.get()
        key = f"{folder}/{name}"
        path = os.path.join(JOBS_DIR, FOLDERS.get(folder, ""), name)
        try:
            path = existing(folder, name)
            fp = _fingerprint(path)
            meta = compute_meta(folder, name)
            with _cache_lock:
                _cache[key] = {"fp": fp, "meta": meta}
                _save_cache()
            log.info("metadata for %s: %s", key, meta)
        except BridgeError as err:
            log.warning("metadata for %s failed: %s", key, err.message)
            with _cache_lock:
                _cache[key] = {"fp": _fingerprint(path) if os.path.exists(path) else "", "meta": {"error": err.message}}
                _save_cache()
        except Exception:  # noqa: BLE001 - keep the worker alive
            log.exception("metadata for %s failed", key)
        finally:
            with _cache_lock:
                _meta_pending.discard(key)


def list_folder(folder: str) -> list[dict]:
    directory = folder_dir(folder)
    items = []
    for entry in os.scandir(directory):
        if not entry.is_file() or not NAME_RE.match(entry.name) or entry.name.startswith("."):
            continue
        st = entry.stat()
        items.append({
            "name": entry.name,
            "folder": folder,
            "size": st.st_size,
            "modified": st.st_mtime,
            "meta": cached_meta(folder, entry.name, entry.path),
        })
    items.sort(key=lambda item: item["modified"], reverse=(folder == "archive"))
    return items


# --- actions -------------------------------------------------------------------------

def do_print(body: dict) -> dict:
    folder = body.get("folder", "queue")
    name = check_name(str(body.get("name", "")))
    printer = str(body.get("printer") or "").strip()
    if not printer:
        raise BridgeError(HTTPStatus.BAD_REQUEST, "printer is required")
    job_name = str(body.get("job_name") or name[: -len(".form")])[:120]
    path = existing(folder, name)
    with _preform_lock:
        scene = load_scene(folder, name)
        scene_id = scene.get("id")
        try:
            if scene.get("scene_count", 1) > 1:
                raise BridgeError(
                    HTTPStatus.UNPROCESSABLE_ENTITY,
                    f"{name} holds {scene['scene_count']} print jobs; save each as its own .form file to print it",
                )
            result = preform_op(
                "/v1/scene/print/", {"scene_id": scene_id, "printer": printer, "job_name": job_name}, timeout=1800
            )
        finally:
            if scene_id:
                delete_scene(scene_id)
    moved_to = None
    if body.get("archive") and folder != "archive" and os.path.exists(path):
        moved_to = move_file(folder, name, "archive")
    log.info("printed %s/%s on %s as %r: %s", folder, name, printer, job_name, result)
    return {
        "job_id": result.get("job_id"),
        "job_name": job_name,
        "printer": printer,
        "file": {"folder": folder, "name": name},
        "moved_to": moved_to,
        "layer_count": scene.get("layer_count"),
        "material_code": (scene.get("scene_settings") or {}).get("material_code"),
    }


def move_file(folder: str, name: str, target_folder: str) -> dict:
    """Move a file between folders, keeping its cached metadata."""
    path = existing(folder, name)
    target = unique_target(folder_dir(target_folder), name)
    shutil.move(path, target)
    new_name = os.path.basename(target)
    move_render(folder, name, target_folder, new_name)
    with _cache_lock:
        entry = _cache.pop(f"{folder}/{name}", None)
        if entry and entry.get("meta") and "error" not in entry["meta"]:
            entry["fp"] = _fingerprint(target)
            _cache[f"{target_folder}/{new_name}"] = entry
        _save_cache()
    return {"folder": target_folder, "name": new_name}


def do_move(folder: str, name: str, body: dict) -> dict:
    return move_file(folder, name, str(body.get("to")))


# --- HTTP ----------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = f"formlabs-bridge/{VERSION}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # route through logging
        log.debug("%s %s", self.address_string(), fmt % args)

    def _send(self, status: int, payload, content_type: str = "application/json") -> None:
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if self.close_connection:
            # Say so, or a client may reuse the socket and see "server disconnected".
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        supplied = header[7:] if header.startswith("Bearer ") else ""
        return bool(TOKEN) and hmac.compare_digest(supplied.encode(), TOKEN.encode())

    def _json_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 1024 * 1024:
            raise BridgeError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body too large")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except ValueError as err:
            raise BridgeError(HTTPStatus.BAD_REQUEST, "body must be JSON") from err
        if not isinstance(body, dict):
            raise BridgeError(HTTPStatus.BAD_REQUEST, "body must be a JSON object")
        return body

    def _route(self, method: str) -> None:
        parts = [unquote(p) for p in urlsplit(self.path).path.strip("/").split("/") if p]
        try:
            if parts == ["health"] and method == "GET":
                return self._send(200, {"ok": True, "version": VERSION})
            if not parts or parts[0] != "api":
                raise BridgeError(HTTPStatus.NOT_FOUND, "not found")
            if not self._authorized():
                raise BridgeError(HTTPStatus.UNAUTHORIZED, "missing or wrong bearer token")
            self._api(method, parts[1:])
        except BridgeError as err:
            # The body may be unread; close rather than desync the connection.
            self.close_connection = True
            self._send(err.status, {"error": err.message})
        except Exception as err:  # noqa: BLE001
            log.exception("%s %s failed", method, self.path)
            self.close_connection = True
            self._send(500, {"error": str(err)})

    def _api(self, method: str, parts: list[str]) -> None:
        if parts == ["info"] and method == "GET":
            try:
                pfs = preform("GET", "/v1/", timeout=10).get("version")
            except BridgeError:
                pfs = None
            return self._send(200, {"version": VERSION, "preform_version": pfs, "folders": list(FOLDERS)})
        if parts == ["devices"] and method == "GET":
            devices = preform("GET", "/v1/device/list/", timeout=60).get("devices", [])
            return self._send(200, [d for d in devices if d.get("connection_type") != "VIRTUAL"])
        if parts == ["print"] and method == "POST":
            return self._send(200, do_print(self._json_body()))
        if parts and parts[0] == "files":
            if len(parts) == 2 and method == "GET":
                return self._send(200, list_folder(parts[1]))
            if len(parts) == 3:
                folder, name = parts[1], parts[2]
                if method == "PUT":
                    return self._send(201, self._upload(folder, name))
                if method == "DELETE":
                    os.remove(existing(folder, name))
                    move_render(folder, name, None, None)
                    with _cache_lock:
                        if _cache.pop(f"{folder}/{name}", None):
                            _save_cache()
                    return self._send(200, {"deleted": f"{folder}/{name}"})
            if len(parts) == 4:
                folder, name, action = parts[1], parts[2], parts[3]
                if action == "thumbnail" and method == "GET":
                    png = thumbnail(folder, name)
                    if png is None:
                        raise BridgeError(HTTPStatus.NOT_FOUND, "no thumbnail in this file")
                    return self._send(200, png, "image/png")
                if action == "move" and method == "POST":
                    return self._send(200, do_move(folder, name, self._json_body()))
        raise BridgeError(HTTPStatus.NOT_FOUND, "not found")

    def _upload(self, folder: str, name: str) -> dict:
        target = file_path(folder, name)
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            raise BridgeError(HTTPStatus.LENGTH_REQUIRED, "Content-Length required")
        if length > MAX_UPLOAD:
            raise BridgeError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "file too large")
        tmp = target + ".part"
        received = 0
        first = b""
        with open(tmp, "wb") as handle:
            while received < length:
                chunk = self.rfile.read(min(1024 * 1024, length - received))
                if not chunk:
                    break
                if not first:
                    first = chunk[:64]
                handle.write(chunk)
                received += len(chunk)
        if received != length or FORM_MAGIC not in first:
            os.remove(tmp)
            raise BridgeError(HTTPStatus.BAD_REQUEST, "not a complete PreForm .form file")
        os.replace(tmp, target)
        st = os.stat(target)
        cached_meta(folder, name, target)
        return {"name": name, "folder": folder, "size": st.st_size, "modified": st.st_mtime}

    def do_GET(self):
        self._route("GET")

    def do_PUT(self):
        self._route("PUT")

    def do_POST(self):
        self._route("POST")

    def do_DELETE(self):
        self._route("DELETE")


def discover_worker() -> None:
    """Keep PreFormServer aware of printers given by IP (it forgets them on restart)."""
    while True:
        for ip in PRINTERS:
            try:
                found = preform("POST", "/v1/device/discover/", {"timeout_seconds": 20, "printer": ip}, timeout=60)
                names = [d.get("id") for d in found.get("devices", []) if d.get("ip_address") == ip]
                log.debug("discover %s: %s", ip, names or "not found")
                if not names:
                    log.warning("printer %s not found by PreFormServer", ip)
            except BridgeError as err:
                log.warning("discover %s failed: %s", ip, err.message)
        time.sleep(DISCOVER_EVERY_S)


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    if len(TOKEN) < 16:
        raise SystemExit("BRIDGE_TOKEN must be set (at least 16 characters)")
    global _cache
    _cache = _load_cache()
    for folder in FOLDERS:
        folder_dir(folder)
    threading.Thread(target=meta_worker, daemon=True).start()
    if PRINTERS:
        threading.Thread(target=discover_worker, daemon=True).start()
    for folder in FOLDERS:  # warm the metadata cache
        list_folder(folder)
    server = ThreadingHTTPServer((BIND, PORT), Handler)
    server.daemon_threads = True
    log.info("formlabs-bridge %s on %s:%s, PreFormServer %s, jobs %s (%s)", VERSION, BIND, PORT, PREFORM_URL, JOBS_DIR, PREFORM_JOBS_DIR)
    server.serve_forever()


if __name__ == "__main__":
    main()
