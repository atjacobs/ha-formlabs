"""The job library: queued and archived .form files in a folder PreFormServer can read.

Home Assistant and PreFormServer share one folder (by default /share/formlabs, which
the PreFormServer app maps). Files live in ``queue/`` and ``archive/``; renders for
files without an embedded thumbnail go in ``.thumbs/`` and print information in
``.meta.json``. All printers share one library.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    CONF_JOBS_DIR,
    CONF_PREFORM_URL,
    CONF_SERVER_JOBS_DIR,
    DOMAIN,
    FOLDER_ARCHIVE,
    FOLDER_QUEUE,
    default_jobs_dir,
)
from .preform import APP_PORT, APP_SLUG, PreFormClient, PreFormError, PreFormUnavailable

_LOGGER = logging.getLogger(__name__)

FOLDERS = (FOLDER_QUEUE, FOLDER_ARCHIVE)
FORM_MAGIC = b"Formlabs Form"
PNG_START = b"\x89PNG\r\n\x1a\n"
PNG_END = b"IEND\xaeB`\x82"
NAME_RE = re.compile(r"^[^/\\\x00]{1,200}\.form$", re.IGNORECASE)
SCAN_INTERVAL = timedelta(seconds=30)
DISCOVER_RETRY_S = 60
DATA_LIBRARIES = f"{DOMAIN}_libraries"


class LibraryError(HomeAssistantError):
    """A file operation was refused."""


@dataclass(frozen=True)
class LibraryConfig:
    jobs_dir: str
    server_jobs_dir: str
    preform_url: str  # "" = find the PreFormServer app

    @classmethod
    def from_entry(cls, hass: HomeAssistant, options: dict[str, Any]) -> LibraryConfig:
        jobs_dir = (options.get(CONF_JOBS_DIR) or default_jobs_dir(hass)).rstrip("/")
        server = (options.get(CONF_SERVER_JOBS_DIR) or jobs_dir).rstrip("/")
        return cls(jobs_dir, server, (options.get(CONF_PREFORM_URL) or "").strip().rstrip("/"))


def check_name(name: str) -> str:
    if not NAME_RE.match(name) or name.startswith("."):
        raise LibraryError("File name must be a plain name ending in .form")
    return name


def extract_thumbnail(path: Path) -> bytes | None:
    """PreFormServer and newer PreForm store a PNG of the build platform inside the .form file."""
    with path.open("rb") as handle:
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


def _fingerprint(path: Path) -> str:
    st = path.stat()
    return f"{st.st_size}:{int(st.st_mtime)}"


def _unique_target(directory: Path, name: str) -> Path:
    target = directory / name
    if not target.exists():
        return target
    stem = name[: -len(".form")]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    n = 0
    while True:
        candidate = directory / f"{stem} ({stamp}{'-' + str(n) if n else ''}).form"
        if not candidate.exists():
            return candidate
        n += 1


class JobLibrary:
    """One folder of jobs, shared by every printer configured with it."""

    def __init__(self, hass: HomeAssistant, config: LibraryConfig) -> None:
        self.hass = hass
        self.config = config
        self.root = Path(config.jobs_dir)
        self.files: dict[str, list[dict[str, Any]]] = {f: [] for f in FOLDERS}
        self.error: str | None = None  # why files or printing are unavailable
        self.preform_version: str | None = None
        self._client: PreFormClient | None = None
        self._resolved_at = 0.0
        self._meta: dict[str, Any] = {}
        self._meta_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self._meta_pending: set[str] = set()
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[CALLBACK_TYPE] = []
        self._worker: asyncio.Task | None = None
        self._thumb_cache: dict[tuple[str, str, str], bytes] = {}
        self.users = 0

    # -- lifecycle ----------------------------------------------------------------------
    async def async_start(self) -> None:
        def prepare() -> dict[str, Any]:
            for folder in FOLDERS:
                (self.root / folder).mkdir(parents=True, exist_ok=True)
            try:
                return json.loads((self.root / ".meta.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}

        try:
            self._meta = await self.hass.async_add_executor_job(prepare)
        except OSError as err:
            self.error = f"Jobs folder {self.root} is not usable: {err}"
            _LOGGER.warning(self.error)
        self._worker = self.hass.async_create_background_task(self._meta_worker(), f"{DOMAIN} job metadata")
        self._unsubs.append(
            async_track_time_interval(self.hass, self._async_tick, SCAN_INTERVAL, name=f"{DOMAIN} jobs folder")
        )
        await self.async_refresh()

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._worker:
            self._worker.cancel()
            self._worker = None

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(listener)

        @callback
        def remove() -> None:
            self._listeners.remove(listener)

        return remove

    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    # -- PreFormServer --------------------------------------------------------------------
    @property
    def has_preform(self) -> bool:
        return self._client is not None

    def _find_app_url(self) -> str | None:
        """URL of the PreFormServer app when running on Home Assistant OS."""
        from homeassistant.helpers.hassio import is_hassio

        if not is_hassio(self.hass):
            return None
        try:
            from homeassistant.components import hassio

            lister = getattr(hassio, "get_apps_list", None) or getattr(hassio, "get_addons_list", None)
            apps = lister(self.hass) if lister else []
        except Exception as err:  # noqa: BLE001 - Supervisor not ready yet, or a changed API
            _LOGGER.debug("Could not list apps: %s", err)
            return None
        for app in apps or []:
            slug = str(app.get("slug") or "")
            if slug == APP_SLUG or slug.endswith(f"_{APP_SLUG}"):
                return f"http://{slug.replace('_', '-')}:{APP_PORT}"
        return None

    async def async_client(self, force: bool = False) -> PreFormClient:
        """The PreFormServer client, finding the app if no URL is configured."""
        if self._client and not force:
            return self._client
        url = self.config.preform_url
        if not url:
            if not force and time.monotonic() - self._resolved_at < DISCOVER_RETRY_S and self._resolved_at:
                raise PreFormUnavailable(self.error or "PreFormServer not found")
            self._resolved_at = time.monotonic()
            url = self._find_app_url() or ""
        if not url:
            raise PreFormUnavailable(
                "No PreFormServer: install the PreFormServer app, or set its URL in the integration's options"
            )
        client = PreFormClient(async_get_clientsession(self.hass), url)
        self.preform_version = await client.version()
        self._client = client
        _LOGGER.info("Using PreFormServer %s at %s", self.preform_version, url)
        return client

    async def _async_check_preform(self) -> None:
        try:
            await self.async_client(force=self._client is None)
        except PreFormError as err:
            self._client = None
            self._set_error(str(err))
        else:
            self._set_error(None)

    def _set_error(self, error: str | None) -> None:
        if error != self.error:
            if error:
                _LOGGER.warning("Formlabs jobs: %s", error)
            self.error = error
            self._notify()

    def server_path(self, folder: str, name: str) -> str:
        return f"{self.config.server_jobs_dir}/{folder}/{check_name(name)}"

    # -- files ------------------------------------------------------------------------------
    def path(self, folder: str, name: str) -> Path:
        if folder not in FOLDERS:
            raise LibraryError(f"Unknown folder {folder!r}")
        return self.root / folder / check_name(name)

    def _existing(self, folder: str, name: str) -> Path:
        path = self.path(folder, name)
        if not path.is_file():
            raise LibraryError(f"{folder}/{name} not found")
        return path

    def item(self, folder: str, name: str) -> dict[str, Any] | None:
        return next((f for f in self.files.get(folder, []) if f["name"] == name), None)

    async def _async_tick(self, _now: Any) -> None:
        await self.async_refresh()

    async def async_refresh(self) -> None:
        if self._client is None or self.error:
            await self._async_check_preform()

        def scan() -> dict[str, list[dict[str, Any]]]:
            result: dict[str, list[dict[str, Any]]] = {}
            for folder in FOLDERS:
                items = []
                directory = self.root / folder
                directory.mkdir(parents=True, exist_ok=True)
                for entry in os.scandir(directory):
                    if not entry.is_file() or entry.name.startswith(".") or not NAME_RE.match(entry.name):
                        continue
                    st = entry.stat()
                    items.append({"name": entry.name, "folder": folder, "size": st.st_size, "modified": st.st_mtime,
                                  "fp": f"{st.st_size}:{int(st.st_mtime)}"})
                items.sort(key=lambda i: i["modified"], reverse=folder == FOLDER_ARCHIVE)
                result[folder] = items
            return result

        try:
            files = await self.hass.async_add_executor_job(scan)
        except OSError as err:
            self._set_error(f"Jobs folder {self.root} is not usable: {err}")
            return
        for items in files.values():
            for item in items:
                item["meta"] = self._cached_meta(item["folder"], item["name"], item.pop("fp"))
        if files != self.files:
            self.files = files
            self._notify()

    def _cached_meta(self, folder: str, name: str, fp: str) -> dict[str, Any] | None:
        key = f"{folder}/{name}"
        entry = self._meta.get(key)
        if entry and entry.get("fp") == fp:
            return entry.get("meta")
        if key not in self._meta_pending and self._client is not None:
            self._meta_pending.add(key)
            self._meta_queue.put_nowait((folder, name))
        return None

    async def _save_meta(self) -> None:
        data = json.dumps(self._meta)

        def write() -> None:
            tmp = self.root / ".meta.json.tmp"
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, self.root / ".meta.json")

        await self.hass.async_add_executor_job(write)

    async def _meta_worker(self) -> None:
        while True:
            folder, name = await self._meta_queue.get()
            key = f"{folder}/{name}"
            try:
                path = self._existing(folder, name)
                fp = await self.hass.async_add_executor_job(_fingerprint, path)
                meta = await self._compute_meta(folder, name, path)
                self._meta[key] = {"fp": fp, "meta": meta}
                _LOGGER.debug("Print information for %s: %s", key, meta)
            except PreFormUnavailable as err:
                self._set_error(str(err))
                self._client = None
                continue
            except (PreFormError, LibraryError, OSError) as err:
                _LOGGER.warning("Print information for %s failed: %s", key, err)
                self._meta[key] = {"fp": "", "meta": {"error": str(err)}}
            except Exception:  # noqa: BLE001 - keep the worker alive
                _LOGGER.exception("Print information for %s failed", key)
                continue
            finally:
                self._meta_pending.discard(key)
            await self._save_meta()
            item = self.item(folder, name)
            if item is not None:
                item["meta"] = self._meta[key]["meta"]
                self._notify()

    async def _compute_meta(self, folder: str, name: str, path: Path) -> dict[str, Any]:
        client = await self.async_client()
        needs_render = await self.hass.async_add_executor_job(self._needs_render, folder, name, path)
        async with client.lock:
            scene = await client.open_scene(self.server_path(folder, name))
            scene_id = scene["id"]
            try:
                if needs_render:
                    try:
                        await self._render(client, scene_id, folder, name)
                    except PreFormError as err:
                        _LOGGER.info("No render for %s: %s", name, err)
                try:
                    estimate = await client.print_time(scene_id)
                except PreFormUnavailable:
                    raise
                except PreFormError as err:
                    _LOGGER.info("No print time for %s: %s", name, err)
                    estimate = {}
            finally:
                await client.close_scene(scene_id)
        settings = scene.get("scene_settings") or {}
        usage = scene.get("material_usage") or {}
        try:
            thickness = float(settings["layer_thickness_mm"]) if settings.get("layer_thickness_mm") is not None else None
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

    # -- thumbnails --------------------------------------------------------------------------
    def _render_path(self, folder: str, name: str) -> Path:
        return self.root / ".thumbs" / folder / f"{name}.png"

    def _fresh_render(self, folder: str, name: str, source: Path) -> bytes | None:
        render = self._render_path(folder, name)
        try:
            if render.stat().st_mtime >= source.stat().st_mtime:
                return render.read_bytes()
        except OSError:
            pass
        return None

    def _needs_render(self, folder: str, name: str, path: Path) -> bool:
        return extract_thumbnail(path) is None and self._fresh_render(folder, name, path) is None

    async def _render(self, client: PreFormClient, scene_id: str, folder: str, name: str) -> None:
        """Have PreFormServer render the open scene into .thumbs/. Caller holds the client lock."""
        await self.hass.async_add_executor_job(
            lambda: self._render_path(folder, name).parent.mkdir(parents=True, exist_ok=True)
        )
        target = f"{self.config.server_jobs_dir}/.thumbs/{folder}/{name}.png"
        await client.render(scene_id, target)

    async def async_thumbnail(self, folder: str, name: str) -> bytes | None:
        """The PNG embedded in the file, else a render (made now if needed)."""
        try:
            path = self._existing(folder, name)
        except LibraryError:
            return None

        def local() -> tuple[str, bytes | None]:
            fp = _fingerprint(path)
            return fp, extract_thumbnail(path) or self._fresh_render(folder, name, path)

        fp, png = await self.hass.async_add_executor_job(local)
        key = (folder, name, fp)
        if png:
            return png
        if key in self._thumb_cache:
            return self._thumb_cache[key]
        try:
            client = await self.async_client()
            async with client.lock:
                png = await self.hass.async_add_executor_job(self._fresh_render, folder, name, path)
                if png is None:
                    scene = await client.open_scene(self.server_path(folder, name))
                    try:
                        await self._render(client, scene["id"], folder, name)
                    finally:
                        await client.close_scene(scene["id"])
                    png = await self.hass.async_add_executor_job(self._fresh_render, folder, name, path)
        except PreFormError as err:
            _LOGGER.debug("No thumbnail for %s/%s: %s", folder, name, err)
            return None
        if png:
            if len(self._thumb_cache) > 100:
                self._thumb_cache.clear()
            self._thumb_cache[key] = png
        return png

    # -- changes ------------------------------------------------------------------------------
    async def async_add(self, source: Path, name: str, folder: str = FOLDER_QUEUE, move: bool = True) -> dict[str, Any]:
        """Add a .form file (an upload) to a folder; a taken name gets a timestamp."""
        name = check_name(Path(name).name)
        if folder not in FOLDERS:
            raise LibraryError(f"Unknown folder {folder!r}")

        def add() -> dict[str, Any]:
            with source.open("rb") as handle:
                if FORM_MAGIC not in handle.read(64):
                    raise LibraryError(f"{name} is not a PreForm .form file")
            directory = self.root / folder
            directory.mkdir(parents=True, exist_ok=True)
            target = _unique_target(directory, name)
            if move:
                shutil.move(source, target)
            else:
                shutil.copyfile(source, target)
            os.chmod(target, 0o644)
            return {"folder": folder, "name": target.name, "size": target.stat().st_size}

        result = await self.hass.async_add_executor_job(add)
        await self.async_refresh()
        return result

    async def async_delete(self, folder: str, name: str) -> None:
        path = self._existing(folder, name)

        def delete() -> None:
            path.unlink()
            self._render_path(folder, name).unlink(missing_ok=True)

        await self.hass.async_add_executor_job(delete)
        if self._meta.pop(f"{folder}/{name}", None):
            await self._save_meta()
        await self.async_refresh()

    async def async_move(self, folder: str, name: str, to: str) -> dict[str, str]:
        """Move a file between folders, keeping its print information and render."""
        path = self._existing(folder, name)
        if to not in FOLDERS:
            raise LibraryError(f"Unknown folder {to!r}")
        if to == folder:
            return {"folder": folder, "name": name}

        def move() -> Path:
            target = _unique_target(self.root / to, name)
            shutil.move(path, target)
            render = self._render_path(folder, name)
            if render.exists():
                new_render = self._render_path(to, target.name)
                new_render.parent.mkdir(parents=True, exist_ok=True)
                os.replace(render, new_render)
                os.utime(new_render)
            return target

        target = await self.hass.async_add_executor_job(move)
        entry = self._meta.pop(f"{folder}/{name}", None)
        if entry and entry.get("meta") and "error" not in entry["meta"]:
            entry["fp"] = await self.hass.async_add_executor_job(_fingerprint, target)
            self._meta[f"{to}/{target.name}"] = entry
        await self._save_meta()
        await self.async_refresh()
        return {"folder": to, "name": target.name}

    async def _async_find_printer(self, client: PreFormClient, printer: str, host: str | None) -> None:
        """PreFormServer in a container can't see mDNS; introduce the printer by IP if needed."""
        devices = await client.devices()
        if any(d.get("id") == printer for d in devices):
            return
        if host:
            _LOGGER.debug("PreFormServer doesn't know %s yet; discovering %s", printer, host)
            found = await client.discover(host)
            if any(d.get("id") == printer for d in found):
                return
            if any(d.get("id") == printer for d in await client.devices()):
                return
        raise LibraryError(f"PreFormServer can't find printer {printer}" + (f" at {host}" if host else ""))

    async def async_print(
        self, folder: str, name: str, printer: str, host: str | None, job_name: str, archive: bool
    ) -> dict[str, Any]:
        """Slice a file and upload it to the printer (it may ask for confirmation on its screen)."""
        self._existing(folder, name)
        client = await self.async_client()
        await self._async_find_printer(client, printer, host)
        job_name = job_name[:120]
        async with client.lock:
            scene = await client.open_scene(self.server_path(folder, name))
            scene_id = scene["id"]
            try:
                if scene.get("scene_count", 1) > 1:
                    raise LibraryError(
                        f"{name} holds {scene['scene_count']} print jobs; save each as its own .form file to print it"
                    )
                result = await client.print_scene(scene_id, printer, job_name)
            finally:
                await client.close_scene(scene_id)
        moved_to = None
        if archive and folder != FOLDER_ARCHIVE:
            try:
                moved_to = await self.async_move(folder, name, FOLDER_ARCHIVE)
            except (LibraryError, OSError) as err:
                _LOGGER.warning("Printed %s but could not archive it: %s", name, err)
        _LOGGER.info("Sent %s/%s to %s as %r: %s", folder, name, printer, job_name, result)
        return {
            "job_id": result.get("job_id"),
            "job_name": job_name,
            "printer": printer,
            "file": {"folder": folder, "name": name},
            "moved_to": moved_to,
            "layer_count": scene.get("layer_count"),
            "material_code": (scene.get("scene_settings") or {}).get("material_code"),
        }


async def async_get_library(hass: HomeAssistant, options: dict[str, Any]) -> JobLibrary:
    """The shared library for these options, started on first use."""
    config = LibraryConfig.from_entry(hass, options)
    libraries: dict[LibraryConfig, JobLibrary] = hass.data.setdefault(DATA_LIBRARIES, {})
    library = libraries.get(config)
    if library is None:
        library = libraries[config] = JobLibrary(hass, config)
        await library.async_start()
    library.users += 1
    return library


async def async_release_library(hass: HomeAssistant, library: JobLibrary) -> None:
    library.users -= 1
    if library.users <= 0:
        await library.async_stop()
        hass.data.get(DATA_LIBRARIES, {}).pop(library.config, None)
