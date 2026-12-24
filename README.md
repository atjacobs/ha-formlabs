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
                        TCP 35 (status, camera, preheat)
 Home Assistant  ─────────────────────────────────────────►  Form 4
  formlabs_local                                               ▲
        │ HTTP (Home Assistant's internal network)             │ TCP 35 (job upload)
        ▼                                                      │
 PreFormServer app ────────────────────────────────────────────┘
        └── reads /share/formlabs ◄── the integration keeps queue/ and archive/ there
```

* **Monitoring talks to the printer directly** on TCP port 35, the protocol PreForm
  itself uses (`GET_INFORMATION`, `GET_STATUS` v1/v3/v4, `GET_SNAPSHOT`, plus
  `START_IDLE_ROUTINE` for preheat). That part needs nothing but the printer's IP address.
* **Printing needs PreFormServer**, Formlabs' headless PreForm with its
  [Local API](https://developer.formlabs.com/api-reference/). The printer only accepts
  jobs already sliced into layers, and only PreForm can slice a `.form` file. It is a
  native x86-64 Linux program, so it can't run inside Home Assistant itself; it runs as
  an **app** next to it ([`preformserver/`](preformserver/) in this repository), built
  from Formlabs' official image
  [`formlabs/preform-server`](https://hub.docker.com/r/formlabs/preform-server).
* **Jobs are files.** Queued and archived `.form` files live in `/share/formlabs/queue`
  and `/share/formlabs/archive`, which both Home Assistant and the app can read.
  Uploads go through Home Assistant's own file upload. The integration finds the app by
  itself; PreFormServer is reachable only on Home Assistant's internal network.
* **History is kept by the integration** in Home Assistant's `.storage`, like Home
  Assistant's own Local Calendar and Local To-do keep theirs. It does not depend on the
  recorder, so it is not purged after 10 days, and it is included in backups.

Without the app you get every monitoring feature, events, history and the
current-print card; only the queue's *print* buttons need PreFormServer.

## Installation

### 1. The integration (HACS)

1. HACS → ⋮ → *Custom repositories* → add `https://github.com/atjacobs/ha-formlabs` as an *Integration*.
2. Install **Formlabs (Local)** and restart Home Assistant.
3. *Settings → Devices & services → Add integration → Formlabs (Local)*, and enter the
   printer's IP address. Give the printer a DHCP reservation so the address stays put.
   Printers that announce themselves over mDNS are discovered automatically.

Manual install: copy `custom_components/formlabs_local` into your
`config/custom_components/` and restart.

### 2. The PreFormServer app (for printing)

[![Add repository](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fatjacobs%2Fha-formlabs)

1. *Settings → Apps → App store → ⋮ → Repositories*, add
   `https://github.com/atjacobs/ha-formlabs`.
2. Install **PreFormServer** and start it. Home Assistant builds it from Formlabs' image
   the first time, which takes a few minutes.
3. That's it: the integration finds the app. Telemetry is turned off.

Supported on **amd64** (x86-64: Intel and AMD machines, most mini PCs). The **aarch64**
build (Raspberry Pi 4/5, Home Assistant Green and Yellow) is **experimental**: Formlabs
only publishes PreFormServer for x86-64, so on ARM it runs through the
[Box64](https://github.com/ptitSeb/box64) translator. See
[`preformserver/DOCS.md`](preformserver/DOCS.md).

### Without Home Assistant OS

On Home Assistant Container or Core, run PreFormServer yourself and share a folder
between it and Home Assistant. [`preformserver/docker-compose.yml`](preformserver/docker-compose.yml)
runs Formlabs' image; then set, in the integration's options:

- **PreFormServer URL**, for example `http://192.168.1.10:44388`
- **Jobs folder**: the folder as Home Assistant sees it, for example `/config/formlabs`
- **Jobs folder as PreFormServer sees it**, if it is mounted at a different path, for
  example `/jobs`

PreFormServer has no authentication; publish its port only to Home Assistant's address.

### Adding jobs

- the **upload** button on the jobs card
- the `formlabs_local.add_file` action (with a file picker)
- copying `.form` files into `/share/formlabs/queue/`, for example over the Samba app
  (the folder is rescanned every 30 seconds)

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
| `sensor.<printer>_queue` | Number of files in the queue. |
| `sensor.<printer>_last_print` | Last job name; attributes give the result, start and end. |
| `binary_sensor.<printer>_printing`, `_problem`, `_ready_to_print`, `_online` | |
| `camera.<printer>_camera` | Build-chamber camera. Each frame is one photo from the printer (about one per second at most); Home Assistant streams them as MJPEG. |
| `image.<printer>_job_thumbnail` | Thumbnail of the current job, or of the last one. |
| `event.<printer>_print_event` | Fires on every event below. |
| `button.<printer>_print_next_in_queue` | Prints the oldest file in the queue (needs PreFormServer). |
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
History and Active list every printer. All printers share one queue and archive. A single printer card (`device_id: ...`) from older versions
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
| `formlabs_local.add_file` | `device_id` (any printer), `upload` (a file picked in the action form), optional `folder`. |
| `formlabs_local.delete_file`, `formlabs_local.move_file` | Manage files in the jobs folder. |
| `formlabs_local.remove_history` | One entry (`history_id`) or `all: true`. |
| `formlabs_local.refresh_queue` | Rescan the jobs folder now (it is rescanned every 30 seconds anyway). |
| `formlabs_local.preheat` | Same as the preheat button. |

**The queue is a staging area, not the printer's own queue.** The Form 4 keeps its
own list of uploaded jobs, but the local protocol has no way to read it. Files in the
queue have not reached the printer yet. *Print* uploads the job to the
printer, and the printer then reacts as it would to an upload from PreForm: it
preheats if that setting is on, and waits for you to confirm on its screen if remote
printing requires that. To warm the resin earlier, use **Preheat**. The printer can
decline that (`precondition` error), for example while it shows a warning such as
tank debris.

By default a file that is printed from the queue moves to the archive, so the queue
only holds what is still to print. You can change this in the integration options.

## Options

PreFormServer URL (empty: the app), the jobs folder and its path as PreFormServer sees
it (empty: the defaults), whether printed files move to the archive, the status poll
interval (default 10 s), the camera frame interval (default 3 s) and how many history
entries to keep (default 0, meaning all of them).

## Limitations and notes

- **History starts when you add the integration.** The printer does not expose its
  past prints over the local protocol, so the integration records each print as it
  happens. Prints started from PreForm or the printer's screen are recorded too. They
  get a thumbnail and *print again* when a file with the same name is in the queue or
  archive.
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
- **PreFormServer 3.64 or later** is needed: the integration uses the v1 Local API
  (`/v1/scene/open/`, `/v1/scene/print/`, ...) and runs slow steps as asynchronous
  operations, so failures come back with PreFormServer's error code and message.
- **Upgrading from 0.4 (formlabs-bridge):** the bridge is gone. Install the app, then
  move your `.form` files from the bridge's `jobs/queue` and `jobs/archive` into
  `/share/formlabs/queue` and `/share/formlabs/archive`. The bridge's
  `.formlabs-bridge-cache.json` can be copied to `/share/formlabs/.meta.json` and its
  `.thumbs/` folder along with it, to skip re-analyzing the files.
- A `.form` file holding several print jobs can't be printed from the queue; save
  each job as its own file.
- Tested with a Form 4 on firmware 1.17.1 and PreFormServer 3.66.1 (the app on
  Home Assistant OS 18.4, amd64), and with the fake printer in `tests/`.

## Development

```bash
pip install pytest && pytest -q tests          # protocol and job-tracking tests, no HA needed
python3 tests/fake_printer.py --port 3535      # a Form 4 that prints (SIGUSR1 pause, SIGUSR2 error)
```

`tests/fake_printer.py` can also be discovered by PreFormServer
(`POST /v1/device/discover/ {"printer": "<ip>"}`; the integration does this by itself
before printing) and accepts real jobs. That makes the whole path testable without
resin: integration → PreFormServer → printer → integration → events → history.

Protocol notes: frames are a little-endian `uint32` JSON length, the JSON, a
little-endian `uint64` attachment length and the attachment. See
`custom_components/formlabs_local/protocol.py` and preform-linux's `research/` notes.
A `.form` file saved by PreFormServer or recent PreForm embeds a PNG render of the build
platform; the integration extracts it, and has PreFormServer render one otherwise.

Contributions are welcome. The Formlabs cloud (Dashboard/Fleet Control) API could be
added as a second source, but this integration deliberately does not need it.

## License

MIT
