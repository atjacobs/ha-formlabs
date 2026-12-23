from datetime import datetime, timedelta, timezone

from conftest import state as S

T0 = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)

# Captured from a Form 4 (firmware 1.17.1) while idle.
V1_IDLE = {
    "buildPlatformContents_v2": "BUILD_PLATFORM_CONTENTS_NOT_SUPPORTED", "cartridgeEstimatedVolumeDispensed_mL": 195.86,
    "cartridgeId": "04d1cdfaeb2290", "cartridgeMaterialCode": "FLTO1502", "cartridgeOriginalVolume_mL": 5000,
    "estimatedPrintTimeRemaining_ms": 0, "estimatedTotalPrintTime_ms": 0, "isPrePrint": False, "isPrimed": True,
    "isPrinting": False, "isRemotePrintEnabled": True, "printerIssues": [], "readyToPrintNow_v2": "READY_TO_PRINT_READY",
    "tankId": "0484199af92190", "tankMaterialCode": "FLTO1502",
}
V3_IDLE = {
    "cameraStatus": "CAMERA_STATE_ENABLED",
    "cartridges": [{"cartridgeEstimatedVolumeDispensed_mL": 195.86, "cartridgeId": "04d1cdfaeb2290", "cartridgeLockedOut": False,
                    "cartridgeMaterialCode": "FLTO1502", "cartridgeMeasuredVolume_mL": 4804.14, "cartridgeOriginalVolume_mL": 5000}],
    "estimatedPrintTimeRemaining_ms": 0, "estimatedTotalPrintTime_ms": 0, "isRemotePrintEnabled": True,
    "printerState": "USER_STATE_READY", "pumpStatus": "PUMP_STATE_PRESENT", "readyToPrintNow": "READY_TO_PRINT_READY",
    "tankId": "0484199af92190", "tankMaterialCode": "FLTO1502",
}
V4_IDLE = {
    "last_status_update": "2026-12-23T17:48:53.430Z", "printer_error": 0,
    "state_idle": {"current_routine": "IDLE_ROUTINE_NONE", "flags": {"is_dispensing": False, "is_sleeping": False},
                   "substate_ready_to_print": {}},
    "user_facing_state": "USER_FACING_STATE_READY",
}


def printing(remaining_ms, total_ms=3_600_000, state="USER_STATE_PRINTING", v4=None, issues=None):
    v1 = {**V1_IDLE, "isPrinting": True, "printerIssues": issues or [],
          "estimatedPrintTimeRemaining_ms": remaining_ms, "estimatedTotalPrintTime_ms": total_ms}
    v3 = {**V3_IDLE, "printerState": state, "estimatedPrintTimeRemaining_ms": remaining_ms, "estimatedTotalPrintTime_ms": total_ms}
    return S.parse_status(v1, v3, v4 or {"printer_error": 0, "user_facing_state": "USER_FACING_STATE_PRINTING"})


def idle(state="USER_STATE_READY", issues=None):
    return S.parse_status({**V1_IDLE, "printerIssues": issues or []}, {**V3_IDLE, "printerState": state}, V4_IDLE)


def test_parse_idle():
    st = idle()
    assert st.online and st.state == "ready" and not st.active and not st.problem
    assert st.ready_to_print == "ready"
    assert st.tank_material == "FLTO1502"
    assert st.cartridges[0].remaining_ml == 4804.1
    assert st.phase == "idle" and st.substate == "ready_to_print" and st.routine is None
    assert st.camera_status == "enabled"
    assert st.progress is None


def test_parse_printing_progress_from_time():
    st = printing(remaining_ms=900_000)
    assert st.state == "printing" and st.active
    assert st.progress == 75.0


def test_parse_v4_layers_and_name():
    v4 = {"user_facing_state": "USER_FACING_STATE_PRINTING", "printer_error": 0,
          "state_printing": {"job": {"job_name": "Bracket", "job_guid": "{abc}", "current_layer": 50, "total_layers": 200}}}
    st = printing(1_000_000, v4=v4)
    assert st.job_name == "Bracket" and st.job_guid == "{abc}"
    assert (st.current_layer, st.total_layers) == (50, 200)
    assert st.progress == 25.0


def test_v1_only_fallback():
    st = S.parse_status({**V1_IDLE, "isPrinting": True}, None, None)
    assert st.state == "printing"


def feed_all(tracker, statuses, start=T0, step=10):
    events = []
    for n, st in enumerate(statuses):
        events += tracker.feed(st, start + timedelta(seconds=step * n))
    return events


def test_job_lifecycle_finished():
    t = S.JobTracker()
    events = feed_all(t, [idle(), printing(3_000_000), printing(1_000_000), printing(0), idle("USER_STATE_FINISHED"), idle()])
    types = [e.type for e in events]
    assert types == ["print_started", "print_finished"]
    done = events[-1].data["finished_job"]
    assert done["result"] == "finished" and done["progress"] == 100.0
    assert events[-1].data["duration_s"] == 30
    assert t.job is None


def test_pause_resume_cancel():
    t = S.JobTracker()
    events = feed_all(t, [
        idle(), printing(3_000_000), printing(2_900_000, state="USER_STATE_PAUSED"),
        printing(2_900_000, state="USER_STATE_PRINTING"), printing(2_800_000, state="USER_STATE_ABORTING"), idle(),
    ])
    assert [e.type for e in events] == ["print_started", "print_paused", "print_resumed", "print_canceled"]
    assert events[-1].data["finished_job"]["result"] == "canceled"


def test_error_during_print():
    t = S.JobTracker()
    issue = {"title": "Resin tank not detected", "code": 123}
    events = feed_all(t, [idle(), printing(3_000_000), idle("USER_STATE_ERROR", issues=[issue])])
    types = [e.type for e in events]
    assert types == ["print_started", "print_failed", "printer_issue"]
    assert events[1].data["error"] == "Resin tank not detected"
    assert events[2].data["message"] == "Resin tank not detected"


def test_issue_reported_once_and_error_when_idle():
    t = S.JobTracker()
    issue = {"message": "Low resin"}
    events = feed_all(t, [idle(), idle(issues=[issue]), idle(issues=[issue]), idle(), idle("USER_STATE_ERROR")])
    assert [e.type for e in events] == ["printer_issue", "printer_error"]


def test_offline_online_keeps_job():
    t = S.JobTracker()
    off = S.PrinterStatus(online=False, state="offline")
    events = feed_all(t, [idle(), printing(3_000_000), off, off, printing(2_000_000), printing(0), idle("USER_STATE_FINISHED")])
    assert [e.type for e in events] == ["print_started", "printer_offline", "printer_online", "print_finished"]


def test_ha_started_job_gets_pending_info():
    t = S.JobTracker()
    feed_all(t, [idle()])
    t.expect(T0, job_name="Widget", file={"folder": "archive", "name": "Widget.form"}, material_code="FLGPGR05",
             layer_count=321, print_time_s=4000)
    t.feed(printing(3_000_000), T0 + timedelta(seconds=30))
    assert t.job.name == "Widget" and t.job.source == "home_assistant"
    assert t.job.file == {"folder": "archive", "name": "Widget.form"} and t.job.total_layers == 321


def test_pending_expires():
    t = S.JobTracker()
    feed_all(t, [idle()])
    t.expect(T0, job_name="Old")
    t.feed(printing(3_000_000), T0 + timedelta(hours=4))
    assert t.job.name == "Print" and t.job.source == "printer"


def test_adopt_running_job_quietly_and_persist():
    t = S.JobTracker()
    assert t.feed(printing(1_000_000), T0) == []
    assert t.job is not None
    t2 = S.JobTracker()
    t2.load(t.to_dict())
    events = feed_all(t2, [printing(500_000), idle("USER_STATE_FINISHED")], start=T0 + timedelta(minutes=5))
    assert [e.type for e in events] == ["print_finished"]
    assert events[0].data["finished_job"]["id"] == t.job.id if t.job else True


def test_stopped_without_finish_state_near_end_counts_as_finished():
    t = S.JobTracker()
    events = feed_all(t, [idle(), printing(3_000_000), printing(60_000), idle()])
    assert events[-1].type == "print_finished"


def test_error_code_with_issue_is_one_event():
    t = S.JobTracker()
    issue = {"title": "Resin low"}
    v4 = {**V4_IDLE, "printer_error": 77}
    st = S.parse_status({**V1_IDLE, "printerIssues": [issue]}, V3_IDLE, v4)
    events = feed_all(t, [idle(), st])
    assert [e.type for e in events] == ["printer_issue"]


def test_error_code_alone_has_message():
    t = S.JobTracker()
    st = S.parse_status(V1_IDLE, V3_IDLE, {**V4_IDLE, "printer_error": 77})
    events = feed_all(t, [idle(), st, st])
    assert [e.type for e in events] == ["printer_error"]
    assert events[0].data["message"] == "printer error 77" and events[0].data["code"] == 77


def test_preheating_activity():
    v4 = {**V4_IDLE, "state_idle": {"current_routine": "IDLE_ROUTINE_NONE",
                                    "flags": {"is_preheating": True, "is_mixing": False, "is_sleeping": False},
                                    "substate_ready_to_print": {}}}
    st = S.parse_status(V1_IDLE, V3_IDLE, v4)
    assert st.state == "ready" and st.heating and st.activity == ["heating"]
    st = S.parse_status(V1_IDLE, V3_IDLE, {**V4_IDLE, "state_idle": {"current_routine": "IDLE_ROUTINE_PREHEAT_PRINTER"}})
    assert st.heating
    assert not idle().heating and idle().activity == []


def test_find_reasons():
    raw = {"v1": {"printerIssues": []}, "v4": {"printer_error": 0, "state_print": {"substate_aborting": {
        "abort_reason": "ABORT_REASON_TANK_DEBRIS", "detail": {"message": "Debris detected"}}}},
        "v3": {"printerState": "USER_STATE_ABORTING"}}
    assert S.find_reasons(raw) == [
        "v4.state_print.substate_aborting.abort_reason: ABORT_REASON_TANK_DEBRIS",
        "v4.state_print.substate_aborting.detail.message: Debris detected",
    ]
    assert S.find_reasons({"v4": {"printer_error": 0, "abort_reason": "ABORT_REASON_NONE"}}) == []


def test_same_guid():
    assert S.same_guid("{394DB0BD-0971-4ccf-b640-f13b5e7b744c}", "394db0bd-0971-4ccf-b640-f13b5e7b744c")
    assert not S.same_guid("{394db0bd-0971-4ccf-b640-f13b5e7b744c}", "{11111111-0971-4ccf-b640-f13b5e7b744c}")
    assert not S.same_guid(None, "394db0bd-0971-4ccf-b640-f13b5e7b744c")
