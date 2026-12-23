#!/usr/bin/env python3
"""A fake Form 4 on TCP port 35 that goes through a whole print, for end-to-end tests.

PreFormServer can discover it by IP and send it real jobs (it accepts the upload and
throws the layers away); the integration then sees preprint -> printing -> finished,
with progress, pauses (send SIGUSR1) and errors (SIGUSR2).

    python3 fake_printer.py --bind 0.0.0.0 --print-seconds 60

Packet shapes follow preform-linux's sim/printer-sim.py (MIT) and captures of a real
Form 4 on firmware 1.17.1. The v4 status while printing is a guess: a real capture of
that is still wanted (download the integration's diagnostics during a print).
"""
from __future__ import annotations

import argparse
import json
import signal
import socket
import struct
import sys
import threading
import time
import uuid

JPEG = bytes.fromhex(  # 1x1 grey JPEG
    "ffd8ffe000104a46494600010100000100010000ffdb004300080606070605080707070909080a0c140d0c0b0b0c1912130f141d1a1f1e1d1a1c1c"
    "20242e2720222c231c1c2837292c30313434341f27393d38323c2e333432ffc0000b080001000101011100ffc4001f00000105010101010101000000"
    "00000000000102030405060708090a0bffc400b5100002010303020403050504040000017d01020300041105122131410613516107227114328191a1"
    "082342b1c11552d1f02433627282090a161718191a25262728292a3435363738393a434445464748494a535455565758595a636465666768696a7374"
    "75767778797a838485868788898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9da"
    "e1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faffda0008010100003f00fbd3ffd9"
)


class Printer:
    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.job = None  # dict(name, guid, layers, started, duration)
        self.state = "USER_STATE_READY"
        self.paused_at = None
        self.issues: list = []

    # -- state machine ---------------------------------------------------------------
    def tick(self):
        with self.lock:
            job = self.job
            if not job or self.state in ("USER_STATE_FINISHED", "USER_STATE_ERROR", "USER_STATE_PAUSED"):
                return
            elapsed = time.time() - job["started"] - job["paused_total"]
            if elapsed < self.args.preprint_seconds:
                self.state = "USER_STATE_PREPRINT"
            elif elapsed < self.args.preprint_seconds + job["duration"]:
                self.state = "USER_STATE_PRINTING"
            else:
                self.state = "USER_STATE_FINISHED"
                log(f"job {job['name']!r} finished")

    def remaining_ms(self):
        job = self.job
        if not job:
            return 0.0
        elapsed = time.time() - job["started"] - job["paused_total"]
        if self.paused_at:
            elapsed -= time.time() - self.paused_at
        total = self.args.preprint_seconds + job["duration"]
        return max(0.0, (total - elapsed) * 1000)

    def toggle_pause(self, *_):
        with self.lock:
            if self.state == "USER_STATE_PAUSED" and self.job:
                self.job["paused_total"] += time.time() - self.paused_at
                self.paused_at = None
                self.state = "USER_STATE_PRINTING"
            elif self.job and self.state == "USER_STATE_PRINTING":
                self.paused_at = time.time()
                self.state = "USER_STATE_PAUSED"
        log(f"pause toggled -> {self.state}")

    def fail(self, *_):
        with self.lock:
            self.state = "USER_STATE_ERROR"
            self.issues = [{"title": "Simulated resin tank error", "code": 4242}]
        log("simulated error")

    # -- packets -----------------------------------------------------------------------
    def information(self):
        a = self.args
        build = {"num": 99999, "name": a.firmware, "compatible": 1, "type": "release",
                 "compatible_machine_type_ids": ["FORM-4-0"]}
        return {
            "connectionInterface": "PROTOCOL_INTERFACE_ETHERNET",
            "version": {
                "PF_printing": {"compatible": [1, 2, 3, 4], "formule": {"compatible": [1, 2, 3, 4, 5, 6, 7, 8]},
                                "flx": {"compatible": list(range(1, 13))}, "build": build},
                "PF_updating": {"compatible": [1, 2, 3]},
                "PF_log_download": {"formule": {"logDownload": {"compatible": 1}}},
                "build": build, "compatible": 1, "flx": {"compatible": 6}, "formule": {"compatible": 4},
            },
            "printerID": a.serial,
            "printer": {"Serial": a.serial, "DeviceAlias": a.alias, "MachineTypeId": "FORM-4-0", "FactoryMACAddress": ""},
            "ipAddresses": [a.bind],
            "capabilities": ["DieselGetStatusV3", "DieselGetStatusV4"],
        }

    def status(self, version):
        self.tick()
        with self.lock:
            state, job = self.state, self.job
            remaining = self.remaining_ms() if job and state != "USER_STATE_FINISHED" else 0.0
            total = (self.args.preprint_seconds + job["duration"]) * 1000.0 if job else 0.0
            printing = state in ("USER_STATE_PREPRINT", "USER_STATE_PRINTING", "USER_STATE_PAUSED")
            issues = list(self.issues)
        cart = {"cartridgeMaterialCode": "FLGPGR05", "cartridgeOriginalVolume_mL": 1000.0, "cartridgeId": "CART-SIM",
                "cartridgeEstimatedVolumeDispensed_mL": 250.0, "cartridgeMeasuredVolume_mL": 750.0, "cartridgeLockedOut": False}
        if version == 3:
            return {"printerState": state, "readyToPrintNow": "READY_TO_PRINT_NOT_READY" if printing else "READY_TO_PRINT_READY",
                    "estimatedTotalPrintTime_ms": total, "estimatedPrintTimeRemaining_ms": remaining,
                    "isRemotePrintEnabled": True, "isDashboardRegistrationAllowed": False, "cartridges": [cart],
                    "tankMaterialCode": "FLGPGR05", "tankId": "TANK-SIM", "tankTypeString": "", "tankVersionMajor": 0.0,
                    "tankVersionMinor": 0.0, "cameraStatus": "CAMERA_STATE_ENABLED", "pumpStatus": "PUMP_STATE_PRESENT"}
        if version == 4:
            if printing and job:
                layer = int(job["layers"] * (1 - remaining / total)) if total else 0
                return {"printer_error": 4242 if issues else 0, "user_facing_state": "USER_FACING_STATE_PRINTING",
                        "state_printing": {"job": {"job_name": job["name"], "job_guid": job["guid"],
                                                    "current_layer": layer, "total_layers": job["layers"]}}}
            facing = {"USER_STATE_FINISHED": "FINISHED", "USER_STATE_ERROR": "ERROR"}.get(state, "READY")
            return {"printer_error": 4242 if issues else 0, "user_facing_state": f"USER_FACING_STATE_{facing}",
                    "state_idle": {"current_routine": "IDLE_ROUTINE_NONE", "flags": {}, "substate_ready_to_print": {}}}
        return {"isPrinting": printing, "isOpenMode": False, "isPrimed": True, "isRemotePrintEnabled": True,
                "readyToPrintNow_v2": "READY_TO_PRINT_NOT_READY" if printing else "READY_TO_PRINT_READY",
                "buildPlatformContents_v2": "BUILD_PLATFORM_CONTENTS_NOT_SUPPORTED", "buildPlatformType": "BUILD_PLATFORM_TYPE_UNKNOWN",
                "estimatedTotalPrintTime_ms": total, "estimatedPrintTimeRemaining_ms": remaining, "isPrePrint": state == "USER_STATE_PREPRINT",
                "isDashboardRegistrationAllowed": False, "printerIssues": issues, "tankMaterialCode": "FLGPGR05", "tankId": "TANK-SIM",
                "cartridgeMaterialCode": "FLGPGR05", "cartridgeOriginalVolume_mL": 1000.0, "cartridgeId": "CART-SIM",
                "cartridgeEstimatedVolumeDispensed_mL": 250.0}

    def start_job(self, params):
        with self.lock:
            self.job = {"name": params.get("Name") or "job", "guid": params.get("Guid") or "{%s}" % uuid.uuid4(),
                        "layers": int(params.get("LayerCount") or 100), "started": time.time(),
                        "duration": self.args.print_seconds, "paused_total": 0.0}
            self.state = "USER_STATE_PREPRINT"
            self.issues = []
            self.paused_at = None
        log(f"START_JOB {self.job['name']!r} ({self.job['layers']} layers)")

    def reply(self, msg):
        method, version = msg.get("Method", ""), msg.get("Version", 1)
        params, ok, attachment = {}, True, b""
        if method == "PROTOCOL_METHOD_GET_INFORMATION":
            params = self.information()
        elif method == "PROTOCOL_METHOD_GET_STATUS":
            params = self.status(version)
        elif method == "PROTOCOL_METHOD_START_JOB":
            self.start_job(msg.get("Parameters") or {})
        elif method == "PROTOCOL_METHOD_GET_SNAPSHOT":
            params, attachment = {"requestState": "UPLOADING"}, JPEG
        elif method in ("PROTOCOL_METHOD_HEARTBEAT", "PROTOCOL_METHOD_UPLOAD_FILE", "PROTOCOL_METHOD_UPLOAD_LAYER"):
            pass
        else:
            ok = False
        out = {"Id": msg.get("Id"), "ReplyToMethod": method, "Version": version, "Success": ok, "Parameters": params}
        if not ok:
            out["Error"] = "PROTOCOL_ERROR_NO_HANDLER"
        return out, attachment


def log(*parts):
    print("[fake-printer]", *parts, file=sys.stderr, flush=True)


def read_exact(conn, n):
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(min(1 << 20, n - len(buf)))
        if not chunk:
            return None
        buf += chunk
    return buf


def serve(conn, printer):
    try:
        while True:
            head = read_exact(conn, 4)
            if head is None:
                return
            body = read_exact(conn, struct.unpack("<I", head)[0])
            alen = struct.unpack("<Q", read_exact(conn, 8))[0]
            remaining = alen
            while remaining:  # discard uploaded layers
                chunk = conn.recv(min(1 << 20, remaining))
                if not chunk:
                    return
                remaining -= len(chunk)
            reply, attachment = printer.reply(json.loads(body))
            data = json.dumps(reply).encode()
            conn.sendall(struct.pack("<I", len(data)) + data + struct.pack("<Q", len(attachment)) + attachment)
    except (OSError, ValueError):
        pass
    finally:
        conn.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--bind", default="0.0.0.0")
    p.add_argument("--port", type=int, default=35)
    p.add_argument("--serial", default="Form4-FakeHeron")
    p.add_argument("--alias", default="FakeHeron")
    p.add_argument("--firmware", default="1.17.1-3085")
    p.add_argument("--preprint-seconds", type=float, default=10)
    p.add_argument("--print-seconds", type=float, default=60)
    args = p.parse_args()
    printer = Printer(args)
    signal.signal(signal.SIGUSR1, printer.toggle_pause)
    signal.signal(signal.SIGUSR2, printer.fail)
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((args.bind, args.port))
    sock.listen(8)
    log(f"listening on {args.bind}:{args.port} as {args.serial}")
    while True:
        conn, _ = sock.accept()
        threading.Thread(target=serve, args=(conn, printer), daemon=True).start()


if __name__ == "__main__":
    main()
