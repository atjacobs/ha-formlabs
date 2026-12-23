# Formlabs (Local) for Home Assistant

Monitor and run Formlabs resin printers (Form 4, and others that speak the same
protocol) from Home Assistant, entirely on your local network. No Formlabs cloud
account is used.

- **Live status**: state, progress, layers, time remaining and end time, tank and
  cartridge material, resin left, problems.
- **Camera**: the printer's build-chamber camera as a Home Assistant camera, with a
  live view in the card.
- **Events**: print started, paused, resumed, finished, canceled, failed, printer
  errors and issues. Each event carries the job name, duration and thumbnail, ready
  for notifications.
- **Queue, history and archive**: `.form` files waiting to print, everything that
  printed, and the files that printed. Start a print from the queue, or reprint from
  the history, with one tap.
- **Thumbnails**: the render PreForm stores in the `.form` file (what the printer
  shows on its screen), for queued, current and past jobs. Files saved without one
  (desktop PreForm does this) get a render from PreFormServer instead.
- **Cards**: two Lovelace cards ship with the integration and register themselves:
  a current-print card and a queue/history card.

<p align="center"><i>Not affiliated with or endorsed by Formlabs Inc. "Formlabs" and "Form 4" are trademarks of Formlabs Inc.</i></p>

## How it works

```
                      TCP 35 (status, camera)
 Home Assistant  ───────────────────────────────►  Form 4
  formlabs_local                                      ▲
        │  HTTP + token (files, print)                │ TCP 35 (job upload)
        ▼                                             │
 formlabs-bridge ──── HTTP (loopback/docker) ──► PreFormServer
        └──────────── shared jobs folder ─────────────┘
```

* **Monitoring talks to the printer directly** on TCP port 35, the protocol PreForm
  itself uses, with read-only requests (`GET_INFORMATION`, `GET_STATUS` v1/v3/v4,
  `GET_SNAPSHOT`). That part needs nothing but the printer's IP address.
* **Printing needs PreFormServer**, Formlabs' headless PreForm with its
  [Local API](https://formlabs.com/support/Formlabs-API-downloads-and-release-notes),
  which turns a `.form` file into layers and uploads them. On Linux, Formlabs
  publishes it as a Docker image,
  [`formlabs/preform-server`](https://hub.docker.com/r/formlabs/preform-server)
  (native, about 170 MB of memory). [preform-linux](https://github.com/mkebiclioglu/preform-linux)
  (Windows build under Wine) works too.
  PreFormServer has no authentication and only loads files from its own disk.
  **formlabs-bridge** (in [`bridge/`](bridge/)) is a small standard-library Python
  service that runs next to it and gives Home Assistant only what it needs, behind a
  token: list, upload, delete and move `.form` files in a `queue/` and an `archive/`
  folder, extract their thumbnails, analyze them (material, layers, volume, print
  time), and print one.

The bridge is optional. Without it you get every monitoring feature, events and the
current-print card. History is still recorded, but the queue and printing are not
available.

## Installation

### 1. The integration (HACS)

1. HACS → ⋮ → *Custom repositories* → add `https://github.com/atjacobs/ha-formlabs` as an *Integration*.
2. Install **Formlabs (Local)** and restart Home Assistant.
3. *Settings → Devices & services → Add integration → Formlabs (Local)*, and enter the
   printer's IP address. Give the printer a DHCP reservation so the address stays put.
   Printers that announce themselves over mDNS are discovered automatically.
4. On the second step, enter the bridge URL and token (see below), or leave them empty.

Manual install: copy `custom_components/formlabs_local` into your
`config/custom_components/` and restart.

### 2. The bridge (for the queue and printing)

**With Formlabs' image** (recommended): `bridge/docker-compose.official.yml` runs
PreFormServer and the bridge together; PreFormServer gets no published port.

```bash
cd bridge
cp .env.example .env
# BRIDGE_TOKEN: python3 -c "import secrets; print(secrets.token_urlsafe(32))"
# PREFORM_PRINTERS: your printers' IPs; BRIDGE_BIND: this machine's LAN address
docker compose -f docker-compose.official.yml up -d
curl http://<lan-ip>:44389/health
```

The bridge asks PreFormServer to look for each printer in `PREFORM_PRINTERS` at start
and every 10 minutes, because mDNS discovery rarely reaches a container. Telemetry is
turned off (`DISABLE_PREFORMSERVER_TELEMETRY=1`).

**With preform-linux**, on the machine that runs it:

```bash
cd bridge
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # put it in BRIDGE_TOKEN
# set PREFORM_JOBS_HOST_DIR to preform-linux's jobs directory, e.g. /opt/preform-linux/jobs
# set BRIDGE_BIND to this machine's LAN address
docker compose up -d
curl http://<lan-ip>:44389/health
```

The compose file joins preform-linux's Docker network (`preform-linux_preform`) and
reaches PreFormServer at `http://preform:44388`, so PreFormServer stays on loopback.
PreFormServer must know the printer: list it in preform-linux's `PREFORM_PRINTERS`.

Without Docker, run `BRIDGE_TOKEN=... PREFORM_URL=http://127.0.0.1:44388
JOBS_DIR=/path/to/jobs PREFORM_JOBS_DIR=Z:/path/to/jobs python3 formlabs_bridge.py`.
`PREFORM_JOBS_DIR` is the same folder as PreFormServer names it; under Wine that is
`Z:` plus the Linux path.

Put `.form` files in the queue in any of these ways:

- the **upload** button on the jobs card
- saving or copying them into `jobs/queue/` on the bridge host (for example from
  PreForm, over a network share)
- `PUT /api/files/queue/<name>.form` on the bridge

## Entities

| Entity | |
|---|---|
| `sensor.<printer>_status` | `ready`, `preprint`, `printing`, `paused`, `aborting`, `finished`, `error`, `offline`, … Attributes include the raw printer states and issues. |
| `sensor.<printer>_progress` | % complete (from layers when the printer reports them, otherwise from time). |
| `sensor.<printer>_time_remaining`, `_total_print_time` | Minutes. |
| `sensor.<printer>_start_time`, `_end_time` | Timestamps. |
| `sensor.<printer>_job` | Current job name. Attributes give the file it came from and whether it was started from Home Assistant. |
| `sensor.<printer>_current_layer`, `_total_layers` | When available. |
| `sensor.<printer>_tank_material`, `_cartridge_material`, `_cartridge_remaining` | Material names (from PreForm's material list) and mL left. |
| `sensor.<printer>_queue` | Number of files in the queue (bridge). |
| `sensor.<printer>_last_print` | Last job name; attributes give the result, start and end. |
| `binary_sensor.<printer>_printing`, `_problem`, `_ready_to_print`, `_online` | |
| `camera.<printer>_camera` | Build-chamber camera. Each frame is one photo from the printer (about one per second at most); Home Assistant streams them as MJPEG. |
| `image.<printer>_job_thumbnail` | Thumbnail of the current job, or of the last one. |
| `event.<printer>_print_event` | Fires on every event below. |
| `button.<printer>_print_next_in_queue` | Prints the oldest file in the queue (bridge). |
| `button.<printer>_preheat` | Starts the printer's resin preheat routine (the one PreForm starts before a print). |
| `binary_sensor.<printer>_heating` | On while the printer reports it is preheating. |

## Events

Every event is fired on the bus as `formlabs_local_event` and on the printer's event
entity. `type` is one of `print_started`, `print_paused`, `print_resumed`,
`print_finished`, `print_canceled`, `print_failed`, `printer_error`, `printer_issue`,
`printer_offline` or `printer_online`. The data includes `printer`, `device_id`,
`job_name`, `started`, `ended`, `duration_s`, `result`, `progress`, `material`,
`message`/`error` for problems, and `thumbnail` (a Home Assistant URL path).

The [notifications blueprint](#notifications-blueprint) covers the usual cases. To write your own automation:

```yaml
automation:
  - alias: Formlabs print notifications
    triggers:
      - trigger: event
        event_type: formlabs_local_event
        event_data:
          type: print_finished
        id: done
      - trigger: event
        event_type: formlabs_local_event
        event_data:
          type: print_failed
        id: problem
      - trigger: event
        event_type: formlabs_local_event
        event_data:
          type: printer_issue
        id: problem
      - trigger: event
        event_type: formlabs_local_event
        event_data:
          type: printer_error
        id: problem
    actions:
      - action: notify.mobile_app_my_phone
        data:
          title: >-
            {{ trigger.event.data.printer }}:
            {{ 'Print finished' if trigger.id == 'done' else 'Needs attention' }}
          message: >-
            {{ trigger.event.data.job_name | default('') }}
            {{ trigger.event.data.message | default(trigger.event.data.error) | default('') }}
            {% if trigger.event.data.duration_s is defined %}
            ({{ (trigger.event.data.duration_s / 3600) | round(1) }} h){% endif %}
          data:
            image: /api/image_proxy/image.steadfastwren_job_thumbnail
```

The same events can be used from the automation editor with a *State* trigger on
`event.<printer>_print_event` and the `event_type` attribute.

## Cards

The cards are registered as a dashboard resource automatically (storage-mode
dashboards). In YAML-mode dashboards, add `/formlabs_local_static/formlabs-cards.js`
as a JavaScript module resource. Both cards have a visual editor.

```yaml
type: custom:formlabs-print-card
device_id: <printer device id>     # pick it in the editor
default_view: auto                 # auto | model | camera | live
camera_refresh: 10                 # seconds between snapshots in the "camera" view
show_materials: true
```

The **print card** shows the job thumbnail, or the camera. *Camera* refreshes a
snapshot every few seconds; *Live* streams continuously, and the printer takes a photo
for every frame while it is open. The card also shows progress, layers, time left and
end time, materials and resin left, and any problems the printer reports. When the
printer is idle it shows the last print and how it ended.

```yaml
type: custom:formlabs-jobs-card
device_ids: [<printer device id>, ...]  # optional; default: every Formlabs printer
tabs: [queue, active, history, archive]
max_items: 25
confirm: true                      # ask before printing or deleting
```

The **jobs card** has four tabs:

- **Queue**: thumbnails, material, print time, layers and resin volume, with *print*
  and *delete* buttons, plus an upload button. A file whose resin differs from what
  is in the printer's tank is flagged.
- **Active**: what is printing on each printer, with progress, and jobs that were
  sent but have not started yet (waiting for preheat or confirmation on the printer).
- **History**: finished, failed and canceled prints with result, date, duration and
  *print again*.
- **Archive**: files that have printed, with *print*, *move back to queue* and
  *delete*.

With **more than one printer** the card shows a *Send to* list (printer, state and
the resin in its tank). Print, print again and upload use the printer chosen there;
History and Active list every printer. Printers that share one bridge share its
queue and archive. A single printer card (`device_id: ...`) from older versions
keeps working.

## Notifications blueprint

[![Import the blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/create-link/?redirect=blueprint_import&blueprint_url=https%3A%2F%2Fgithub.com%2Fatjacobs%2Fha-formlabs%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fformlabs_local%2Fprint_notifications.yaml)

`blueprints/automation/formlabs_local/print_notifications.yaml` sends companion-app
notifications with the job's thumbnail. Choose:

- **Phones**: one or more phones.
- **Printers**: leave empty for all printers.
- **Which events**: print finished, failed/canceled, printer errors and issues, and
  optionally print started and offline/online.
- **Open when tapped**: a dashboard path to open from the notification.

Problems are sent time-sensitive on iOS, and high priority on Android on a
*Formlabs problems* channel, so they get through Focus and Do Not Disturb. To try it,
go to *Developer tools → Events* and fire `formlabs_local_event` with data such as
`{"type": "print_finished", "printer": "Test", "job_name": "Cube", "duration_s": 3600}`.

## Services

| Service | |
|---|---|
| `formlabs_local.print_job` | `device_id`, `file`, `folder` (`queue`/`archive`), optional `job_name`, `keep_in_queue`. Returns the job id. |
| `formlabs_local.reprint` | `device_id`, `history_id`. |
| `formlabs_local.print_next` | Oldest file in the queue. |
| `formlabs_local.delete_file`, `formlabs_local.move_file` | Manage the bridge's files. |
| `formlabs_local.remove_history` | One entry (`history_id`) or `all: true`. |
| `formlabs_local.refresh_queue` | Reload the file lists now (they refresh every minute anyway). |
| `formlabs_local.preheat` | Same as the preheat button. |

**The queue is a staging area, not the printer's own queue.** The Form 4 keeps its
own list of uploaded jobs, but the local protocol has no way to read it. Files in the
bridge's queue have not reached the printer yet. *Print* uploads the job to the
printer, and the printer then reacts as it would to an upload from PreForm: it
preheats if that setting is on, and waits for you to confirm on its screen if remote
printing requires that. To warm the resin earlier, use **Preheat**. The printer can
decline that (`precondition` error), for example while it shows a warning such as
tank debris.

By default a file that is printed from the queue moves to the archive, so the queue
only holds what is still to print. You can change this in the integration options.

## Options

Bridge URL and token, whether printed files move to the archive, the status poll
interval (default 10 s), the camera frame interval (default 3 s) and how many history
entries to keep (default 100).

## Limitations and notes

- **History starts when you add the integration.** The printer does not expose its
  past prints over the local protocol, so the integration records each print as it
  happens. Prints started from PreForm or the printer's screen are recorded too. They
  get a thumbnail and *print again* when a file with the same name is in the bridge's
  queue or archive.
- **No temperature reading.** The local protocol reports whether the printer is
  preheating, not resin or tank temperature.
- **No pause or cancel from Home Assistant.** The protocol has `ABORT_JOB` and
  `RESUME_JOB`, but their parameters are not known, and guessing on a real printer is
  not worth the risk.
- **Status while printing.** Status v1 and v3 give the state, times and materials for
  sure. Job name and layer numbers come from status v4, whose fields while printing
  have not been captured yet, so they are looked up by likely names. If they stay
  empty on your printer, download the integration's diagnostics while a print is
  running and open an issue; the raw packets are in it.
- **"Printing" means "sent".** The printer may wait for you to confirm on its screen
  before starting, depending on its remote-print settings.
- **The bridge needs PreFormServer 3.64 or later**: it uses the v1 Local API
  (`/v1/scene/open/`, `/v1/scene/print/`, ...) and runs slow steps as asynchronous
  operations, so failures come back with PreFormServer's error code and message.
- A `.form` file holding several print jobs can't be printed from the queue; save
  each job as its own file.
- Tested with a Form 4 on firmware 1.17.1 with PreFormServer 3.66.1 (Formlabs' image)
  and 3.65.2 (preform-linux), and with the fake printer in `tests/`.

## Development

```bash
pip install pytest && pytest -q tests          # protocol and job-tracking tests, no HA needed
python3 tests/fake_printer.py --port 3535      # a Form 4 that prints (SIGUSR1 pause, SIGUSR2 error)
```

`tests/fake_printer.py` can also be discovered by PreFormServer
(`POST /v1/device/discover/ {"printer": "<ip>"}`, or `PREFORM_PRINTERS` on the bridge) and accepts real jobs. That makes the
whole path testable without resin: bridge → PreFormServer → printer → integration →
events → history.

Protocol notes: frames are a little-endian `uint32` JSON length, the JSON, a
little-endian `uint64` attachment length and the attachment. See
`custom_components/formlabs_local/protocol.py` and preform-linux's `research/` notes.
A `.form` file embeds a PNG render of the build platform; the bridge extracts it.

Contributions are welcome. The Formlabs cloud (Dashboard/Fleet Control) API could be
added as a second source, but this integration deliberately does not need it.

## License

MIT
