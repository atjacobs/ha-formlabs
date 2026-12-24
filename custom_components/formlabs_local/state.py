"""Turn raw printer status packets into one normalized status and detect job events.

No Home Assistant imports: the coordinator feeds snapshots in and gets events out,
and the tests drive it with recorded/synthetic packets.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

STATES = [
    "offline",
    "unknown",
    "initializing",
    "ready",
    "not_ready",
    "preparing",
    "preheating",
    "preprint",
    "printing",
    "pausing",
    "paused",
    "aborting",
    "finished",
    "cooling",
    "door_open",
    "maintenance",
    "updating",
    "error",
]
ACTIVE_STATES = {"preparing", "preheating", "preprint", "printing", "pausing", "paused", "aborting"}
# The printer reports these after a job until the platform is cleared.
DONE_STATES = {"finished"}

EVENT_PRINT_STARTED = "print_started"
EVENT_PRINT_PAUSED = "print_paused"
EVENT_PRINT_RESUMED = "print_resumed"
EVENT_PRINT_FINISHED = "print_finished"
EVENT_PRINT_CANCELED = "print_canceled"
EVENT_PRINT_FAILED = "print_failed"
EVENT_PRINTER_ERROR = "printer_error"
EVENT_PRINTER_ISSUE = "printer_issue"
EVENT_PRINTER_OFFLINE = "printer_offline"
EVENT_PRINTER_ONLINE = "printer_online"
EVENT_TYPES = [
    EVENT_PRINT_STARTED,
    EVENT_PRINT_PAUSED,
    EVENT_PRINT_RESUMED,
    EVENT_PRINT_FINISHED,
    EVENT_PRINT_CANCELED,
    EVENT_PRINT_FAILED,
    EVENT_PRINTER_ERROR,
    EVENT_PRINTER_ISSUE,
    EVENT_PRINTER_OFFLINE,
    EVENT_PRINTER_ONLINE,
]


def _norm_key(key: str) -> str:
    return key.replace("_", "").replace("-", "").lower()


def _state_from(value: Any, prefix: str) -> str | None:
    if not isinstance(value, str) or not value.startswith(prefix):
        return None
    state = value[len(prefix):].lower()
    if state in ("unknown", ""):
        return None
    return state


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# Keys looked for anywhere in the v4 status tree (normalized: no underscores, lowercase).
_V4_LAYER = ("currentlayer", "currentlayerindex", "printinglayer", "layer", "layersprinted", "layernumber")
_V4_TOTAL = ("totallayers", "layercount", "numlayers", "totallayercount", "numberoflayers")
_V4_PROGRESS = ("progress", "progresspercent", "percentcomplete", "printprogress")
_V4_REMAINING = ("estimatedprinttimeremainingms", "timeremainingms", "remainingtimems", "printtimeremainingms")
_V4_TOTAL_TIME = ("estimatedtotalprinttimems", "totalprinttimems", "estimatedprinttimems")
_V4_NAME = ("jobname", "printname", "printjobname")
_V4_GUID = ("jobguid", "printguid", "guid", "jobid")


def _walk(tree: Any, path: tuple[str, ...] = ()):
    if isinstance(tree, dict):
        for key, value in tree.items():
            yield path, key, value
            yield from _walk(value, path + (key,))
    elif isinstance(tree, list):
        for index, value in enumerate(tree):
            yield from _walk(value, path + (str(index),))


def _find(tree: Any, keys: tuple[str, ...], kind: type | tuple[type, ...], job_scope: bool = False):
    for wanted in keys:
        for path, key, value in _walk(tree):
            if _norm_key(key) != wanted or not isinstance(value, kind) or isinstance(value, bool):
                continue
            if job_scope and not any("job" in p.lower() or "print" in p.lower() for p in path + (key,)):
                continue
            return value
    return None


@dataclass
class Cartridge:
    material_code: str | None
    remaining_ml: float | None
    original_ml: float | None
    cartridge_id: str | None = None
    locked_out: bool | None = None


@dataclass
class PrinterStatus:
    """Everything the entities show, normalized across status versions."""

    online: bool = False
    state: str = "offline"
    printer_state: str | None = None  # v3 printerState
    user_facing_state: str | None = None  # v4
    phase: str | None = None  # v4 "state_*" key, e.g. "printing"
    substate: str | None = None  # v4 "substate_*" key
    routine: str | None = None  # v4 current_routine
    is_printing: bool = False
    ready_to_print: str | None = None
    remote_print_enabled: bool | None = None
    build_platform: str | None = None
    total_ms: float | None = None
    remaining_ms: float | None = None
    current_layer: int | None = None
    total_layers: int | None = None
    progress: float | None = None
    job_name: str | None = None
    job_guid: str | None = None
    tank_material: str | None = None
    tank_id: str | None = None
    cartridges: list[Cartridge] = field(default_factory=list)
    camera_status: str | None = None
    pump_status: str | None = None
    issues: list[Any] = field(default_factory=list)
    printer_error: int | None = None
    flags: dict[str, bool] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.online and (self.state in ACTIVE_STATES or self.is_printing)

    @property
    def activity(self) -> list[str]:
        """What the printer is busy with besides printing: heating, mixing, dispensing, sleeping."""
        if not self.online:
            return []
        routine = self.routine or ""
        out = []
        if self.flags.get("is_preheating") or "heat" in routine or self.state == "preheating":
            out.append("heating")
        if self.flags.get("is_mixing") or "mix" in routine:
            out.append("mixing")
        if self.flags.get("is_dispensing") or "dispens" in routine:
            out.append("dispensing")
        if self.flags.get("is_sleeping"):
            out.append("sleeping")
        return out

    @property
    def heating(self) -> bool:
        return "heating" in self.activity

    @property
    def problem(self) -> bool:
        return self.online and (self.state == "error" or bool(self.issues) or bool(self.printer_error))


def parse_status(v1: dict | None, v3: dict | None, v4: dict | None) -> PrinterStatus:
    """Merge GET_STATUS v1 (shared), v3 (Form 4 family) and v4 (structured) replies."""
    v1, v3, v4 = v1 or {}, v3 or {}, v4 or {}
    st = PrinterStatus(online=True, raw={"v1": v1, "v3": v3, "v4": v4})

    st.printer_state = v3.get("printerState") or v1.get("printerState")
    st.user_facing_state = v4.get("user_facing_state")
    for key, value in v4.items():
        if key.startswith("state_") and isinstance(value, dict):
            st.phase = key[len("state_"):]
            for sub_key, sub_value in value.items():
                if sub_key.startswith("substate_"):
                    st.substate = sub_key[len("substate_"):]
                elif sub_key == "current_routine" and isinstance(sub_value, str):
                    routine = sub_value.removeprefix("IDLE_ROUTINE_").lower()
                    st.routine = None if routine == "none" else routine
                elif sub_key == "flags" and isinstance(sub_value, dict):
                    st.flags = {k: v for k, v in sub_value.items() if isinstance(v, bool)}
    st.printer_error = int(v4["printer_error"]) if isinstance(v4.get("printer_error"), (int, float)) else None

    state = _state_from(st.printer_state, "USER_STATE_") or _state_from(st.user_facing_state, "USER_FACING_STATE_")
    st.is_printing = bool(v1.get("isPrinting")) or (st.phase in ("printing", "print"))
    if state is None:
        if st.is_printing:
            state = "printing"
        elif v1.get("isPrePrint"):
            state = "preprint"
        elif v1:
            state = "ready" if v1.get("readyToPrintNow_v2") == "READY_TO_PRINT_READY" else "not_ready"
        else:
            state = "unknown"
    if state == "primed":
        state = "ready"
    if state not in STATES:
        state = "unknown"
    st.state = state

    st.ready_to_print = (v3.get("readyToPrintNow") or v1.get("readyToPrintNow_v2") or "").removeprefix("READY_TO_PRINT_").lower() or None
    remote = v3.get("isRemotePrintEnabled", v1.get("isRemotePrintEnabled"))
    st.remote_print_enabled = remote if isinstance(remote, bool) else None
    st.build_platform = (v1.get("buildPlatformContents_v2") or "").removeprefix("BUILD_PLATFORM_CONTENTS_").lower() or None

    total = _num(v3.get("estimatedTotalPrintTime_ms", v1.get("estimatedTotalPrintTime_ms")))
    remaining = _num(v3.get("estimatedPrintTimeRemaining_ms", v1.get("estimatedPrintTimeRemaining_ms")))
    if not total:
        total = _num(_find(v4, _V4_TOTAL_TIME, (int, float)))
    if remaining is None or (not remaining and st.active):
        found = _num(_find(v4, _V4_REMAINING, (int, float)))
        remaining = found if found is not None else remaining
    st.total_ms = total if total and total > 0 else None
    st.remaining_ms = remaining if remaining is not None and remaining >= 0 else None

    layer = _find(v4, _V4_LAYER, (int, float), job_scope=False)
    layers = _find(v4, _V4_TOTAL, (int, float), job_scope=False)
    st.current_layer = int(layer) if layer is not None and layer >= 0 else None
    st.total_layers = int(layers) if layers and layers > 0 else None
    name = _find(v4, _V4_NAME, str) or _find(v4, ("name",), str, job_scope=True)
    st.job_name = name or None
    guid = _find(v4, _V4_GUID, str, job_scope=True)
    st.job_guid = guid if guid and guid.strip("{}0-") else None

    progress = _num(_find(v4, _V4_PROGRESS, (int, float)))
    if progress is not None:
        st.progress = progress * 100 if progress <= 1.0 and not st.current_layer else progress
    elif st.current_layer is not None and st.total_layers:
        st.progress = 100.0 * st.current_layer / st.total_layers
    elif st.active and st.total_ms and st.remaining_ms is not None:
        st.progress = 100.0 * (st.total_ms - st.remaining_ms) / st.total_ms
    elif st.state == "finished":
        st.progress = 100.0
    if st.progress is not None:
        st.progress = round(min(100.0, max(0.0, st.progress)), 1)

    st.tank_material = v3.get("tankMaterialCode") or v1.get("tankMaterialCode") or None
    st.tank_id = v3.get("tankId") or v1.get("tankId") or None
    carts = v3.get("cartridges")
    if isinstance(carts, list) and carts:
        for cart in carts:
            if not isinstance(cart, dict):
                continue
            original = _num(cart.get("cartridgeOriginalVolume_mL"))
            measured = _num(cart.get("cartridgeMeasuredVolume_mL"))
            dispensed = _num(cart.get("cartridgeEstimatedVolumeDispensed_mL"))
            remaining_ml = measured if measured is not None and measured >= 0 else (
                original - dispensed if original and dispensed is not None else None)
            st.cartridges.append(Cartridge(
                material_code=cart.get("cartridgeMaterialCode") or None,
                remaining_ml=round(remaining_ml, 1) if remaining_ml is not None else None,
                original_ml=original if original and original > 0 else None,
                cartridge_id=cart.get("cartridgeId") or None,
                locked_out=cart.get("cartridgeLockedOut"),
            ))
    elif v1.get("cartridgeMaterialCode"):
        original = _num(v1.get("cartridgeOriginalVolume_mL"))
        dispensed = _num(v1.get("cartridgeEstimatedVolumeDispensed_mL"))
        st.cartridges.append(Cartridge(
            material_code=v1.get("cartridgeMaterialCode"),
            remaining_ml=round(original - dispensed, 1) if original and dispensed is not None else None,
            original_ml=original if original and original > 0 else None,
            cartridge_id=v1.get("cartridgeId") or None,
        ))
    st.camera_status = (v3.get("cameraStatus") or "").removeprefix("CAMERA_STATE_").lower() or None
    st.pump_status = (v3.get("pumpStatus") or "").removeprefix("PUMP_STATE_").lower() or None
    issues = v1.get("printerIssues")
    st.issues = issues if isinstance(issues, list) else []
    return st


def issue_text(issue: Any) -> str:
    """A short human-readable description of one printerIssues entry."""
    if isinstance(issue, str):
        return issue
    if isinstance(issue, dict):
        for key in ("title", "message", "description", "displayName", "name", "type", "code", "id"):
            value = issue.get(key)
            if isinstance(value, (str, int)) and value != "":
                return str(value)
    return json.dumps(issue, sort_keys=True, default=str)[:200]


def same_guid(a: str | None, b: str | None) -> bool:
    """Job ids come as {UUID} from the printer and bare UUIDs from PreFormServer's v1 API."""
    norm = lambda g: (g or "").strip().strip("{}").lower()  # noqa: E731
    return bool(a and b) and norm(a) == norm(b)


@dataclass
class Job:
    """One print, as seen by the integration (current or in history)."""

    id: str
    name: str
    started: str  # ISO 8601
    ended: str | None = None
    result: str | None = None  # finished | canceled | failed
    guid: str | None = None
    total_layers: int | None = None
    current_layer: int | None = None
    progress: float | None = None
    estimated_total_s: float | None = None
    material_code: str | None = None
    file: dict[str, str] | None = None  # {"folder": ..., "name": ...} in the job library
    has_thumbnail: bool = False
    source: str = "printer"  # "home_assistant" when started from here
    paused_s: float = 0.0
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Job":
        known = {f for f in cls.__dataclass_fields__}  # noqa: SIM118
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class Event:
    type: str
    data: dict[str, Any]


class JobTracker:
    """Detect job transitions from successive PrinterStatus snapshots."""

    # A sent job may wait on the printer (preheat, confirmation on its screen) before it starts.
    PENDING_TTL = timedelta(hours=3)

    def __init__(self) -> None:
        self.job: Job | None = None
        self.prev_state: str | None = None
        self.prev_online: bool | None = None
        self.seen_issues: set[str] = set()
        self.prev_error: int | None = None
        self.saw_abort = False
        self.pending: dict[str, Any] | None = None
        self._last_active_status: PrinterStatus | None = None

    # -- persistence ---------------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "job": self.job.as_dict() if self.job else None,
            "saw_abort": self.saw_abort,
            "pending": self.pending,
            "prev_state": self.prev_state,
        }

    def load(self, data: dict[str, Any] | None) -> None:
        if not data:
            return
        self.job = Job.from_dict(data["job"]) if data.get("job") else None
        self.saw_abort = bool(data.get("saw_abort"))
        self.pending = data.get("pending")
        self.prev_state = data.get("prev_state")

    # -- jobs started from Home Assistant ------------------------------------------
    def expect(self, now: datetime, **job_info: Any) -> None:
        """Remember what was just sent so the next job start is attributed to it."""
        self.pending = {**job_info, "at": now.isoformat()}

    def pending_job(self, now: datetime) -> dict[str, Any] | None:
        """The job sent from Home Assistant that the printer has not started yet."""
        pending = self.pending
        if not pending:
            return None
        try:
            return pending if now - datetime.fromisoformat(pending["at"]) <= self.PENDING_TTL else None
        except (KeyError, ValueError):
            return None

    def _take_pending(self, now: datetime) -> dict[str, Any] | None:
        pending, self.pending = self.pending, None
        if not pending:
            return None
        try:
            at = datetime.fromisoformat(pending["at"])
        except (KeyError, ValueError):
            return None
        return pending if now - at <= self.PENDING_TTL else None

    # -- main entry point ----------------------------------------------------------
    def feed(self, status: PrinterStatus, now: datetime) -> list[Event]:
        events: list[Event] = []
        base = {"state": status.state}

        if not status.online:
            if self.prev_online:
                events.append(Event(EVENT_PRINTER_OFFLINE, {**base, **self._job_data()}))
            self.prev_online = False
            return events
        if self.prev_online is False:
            events.append(Event(EVENT_PRINTER_ONLINE, base))
        self.prev_online = True

        state = status.state
        prev = self.prev_state
        # First look after setup with nothing restored: adopt a running job quietly.
        first_seen = prev is None

        if status.active:
            if self.job and status.job_guid and self.job.guid and not same_guid(status.job_guid, self.job.guid):
                events.append(self._finish(now, "finished"))
            if self.job is None:
                self.job = self._new_job(status, now)
                self.saw_abort = False
                if not first_seen:
                    events.append(Event(EVENT_PRINT_STARTED, self._job_data()))
            self._update_job(status)
            if state == "aborting":
                self.saw_abort = True
            if state == "paused" and prev not in ("paused", None):
                events.append(Event(EVENT_PRINT_PAUSED, self._job_data()))
            elif prev in ("paused", "pausing") and state in ("printing", "preprint"):
                events.append(Event(EVENT_PRINT_RESUMED, self._job_data()))
            self._last_active_status = status
        elif self.job is not None:
            if state == "error":
                events.append(self._finish(now, "failed", error=self._issue_summary(status)))
            elif state in DONE_STATES:
                events.append(self._finish(now, "canceled" if self.saw_abort else "finished"))
            elif state in ("unknown", "initializing"):
                pass  # wait for a definite state
            else:
                last = self._last_active_status
                near_end = bool(
                    (self.job.progress is not None and self.job.progress >= 99)
                    or (last and last.remaining_ms is not None and last.remaining_ms <= 120_000 and last.state == "printing")
                )
                events.append(self._finish(now, "finished" if near_end and not self.saw_abort else "canceled"))

        if state == "error" and prev != "error" and not any(e.type == EVENT_PRINT_FAILED for e in events):
            events.append(Event(EVENT_PRINTER_ERROR, {**base, "message": self._issue_summary(status)}))

        current = {json.dumps(i, sort_keys=True, default=str) for i in status.issues}
        for issue in status.issues:
            key = json.dumps(issue, sort_keys=True, default=str)
            if key not in self.seen_issues:
                events.append(Event(EVENT_PRINTER_ISSUE, {**base, "message": issue_text(issue), "issue": issue, **self._job_data()}))
        self.seen_issues = current

        if status.printer_error and status.printer_error != self.prev_error and not any(
            e.type in (EVENT_PRINT_FAILED, EVENT_PRINTER_ISSUE, EVENT_PRINTER_ERROR) for e in events
        ):
            events.append(Event(EVENT_PRINTER_ERROR, {
                **base, "code": status.printer_error,
                "message": self._issue_summary(status) or f"printer error {status.printer_error}", **self._job_data(),
            }))
        self.prev_error = status.printer_error

        self.prev_state = state
        return events

    # -- helpers --------------------------------------------------------------------
    def _new_job(self, status: PrinterStatus, now: datetime) -> Job:
        pending = self._take_pending(now) or {}
        name = status.job_name or pending.get("job_name") or "Print"
        return Job(
            id=uuid.uuid4().hex,
            name=name,
            started=now.isoformat(),
            guid=status.job_guid or pending.get("job_id"),
            estimated_total_s=(status.total_ms / 1000) if status.total_ms else pending.get("print_time_s"),
            total_layers=status.total_layers or pending.get("layer_count"),
            material_code=pending.get("material_code") or status.tank_material,
            file=pending.get("file"),
            has_thumbnail=bool(pending.get("has_thumbnail")),
            source="home_assistant" if pending else "printer",
        )

    def _update_job(self, status: PrinterStatus) -> None:
        job = self.job
        assert job is not None
        if status.job_name and job.name in ("Print", None):
            job.name = status.job_name
        if status.job_guid and not job.guid:
            job.guid = status.job_guid
        if status.total_layers:
            job.total_layers = status.total_layers
        if status.current_layer is not None:
            job.current_layer = status.current_layer
        if status.progress is not None:
            job.progress = status.progress
        if status.total_ms:
            job.estimated_total_s = status.total_ms / 1000

    def _finish(self, now: datetime, result: str, error: str | None = None) -> Event:
        job = self.job
        assert job is not None
        job.ended = now.isoformat()
        job.result = result
        job.error = error
        if result == "finished":
            job.progress = 100.0
            if job.total_layers:
                job.current_layer = job.total_layers
        self.job = None
        self.saw_abort = False
        self._last_active_status = None
        event_type = {"finished": EVENT_PRINT_FINISHED, "canceled": EVENT_PRINT_CANCELED}.get(result, EVENT_PRINT_FAILED)
        data = self._job_data(job)
        data["finished_job"] = job.as_dict()
        return Event(event_type, data)

    def _job_data(self, job: Job | None = None) -> dict[str, Any]:
        job = job or self.job
        if job is None:
            return {}
        data: dict[str, Any] = {"job_name": job.name, "job_id": job.id, "started": job.started}
        if job.ended:
            data["ended"] = job.ended
            data["result"] = job.result
            try:
                data["duration_s"] = round(
                    (datetime.fromisoformat(job.ended) - datetime.fromisoformat(job.started)).total_seconds()
                )
            except ValueError:
                pass
        if job.progress is not None:
            data["progress"] = job.progress
        if job.error:
            data["error"] = job.error
        return data

    @staticmethod
    def _issue_summary(status: PrinterStatus) -> str | None:
        if status.issues:
            return "; ".join(issue_text(i) for i in status.issues)
        if status.printer_error:
            return f"printer error {status.printer_error}"
        return None


_REASON_KEYS = ("reason", "cause", "abort", "error", "message", "issue", "fault", "description")
_BORING = {"", "none", "unknown", "0", "false", "printer_error_none", "abort_reason_none", "no_error"}


def find_reasons(raw: Any, path: str = "") -> list[str]:
    """Pull anything that looks like an explanation out of a raw printer status.

    The printer does not document why it aborts a print. When the status has a
    reason-like field (``abort_reason``, ``error_message``, an issue list) it shows up
    here as ``key: value``.
    """
    out: list[str] = []
    if isinstance(raw, dict):
        for key, value in raw.items():
            here = f"{path}.{key}" if path else str(key)
            if isinstance(value, (dict, list)):
                out += find_reasons(value, here)
            elif any(k in str(key).lower() for k in _REASON_KEYS) and str(value).strip().lower() not in _BORING:
                out.append(f"{here}: {value}")
    elif isinstance(raw, list):
        for index, value in enumerate(raw):
            out += find_reasons(value, f"{path}[{index}]")
    return out
