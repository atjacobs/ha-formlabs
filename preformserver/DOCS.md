# PreFormServer

This app runs Formlabs' **PreFormServer**, the headless version of PreForm, built from
Formlabs' official Docker image
[`formlabs/preform-server`](https://hub.docker.com/r/formlabs/preform-server). The
[Formlabs (Local)](https://github.com/atjacobs/ha-formlabs) integration uses it to turn
`.form` files into print jobs and upload them to your printer.

Not affiliated with or endorsed by Formlabs Inc.

## Setup

1. Install and start the app. The first install builds it from Formlabs' image and
   takes a few minutes.
2. Install the Formlabs (Local) integration. It finds this app on its own; there is
   nothing to configure here.

## How it works

- The integration keeps queued and archived jobs in `/share/formlabs/queue` and
  `/share/formlabs/archive`. This app reads them from the same folder, and writes
  thumbnails it renders to `/share/formlabs/.thumbs`.
- Home Assistant reaches the app on its internal network. PreFormServer has no
  authentication, so its port is **not** published. To use it from another computer,
  set a host port under *Network* in the app's configuration, and keep that port off
  untrusted networks.
- Telemetry to Formlabs is turned off (`DISABLE_PREFORMSERVER_TELEMETRY=1`).
- The integration introduces each printer to PreFormServer by its IP address before
  printing, because network discovery (mDNS) doesn't reach the app's container.

## Raspberry Pi and other ARM64 systems (experimental)

Formlabs only publishes PreFormServer for x86-64. On aarch64 this app runs the same
x86-64 program through [Box64](https://github.com/ptitSeb/box64), which translates
x86-64 code into ARM64 code. What is known:

- It was tested only under emulation on an x86-64 machine (Box64 inside QEMU), never on
  a real Raspberry Pi. There it opened, rendered, timed and sliced a 579-layer Form 4 job
  and uploaded it to a (simulated) printer.
- About one start in three crashed while PreFormServer was starting up. The app starts
  it again automatically until it is up.
- Expect it to be slow: on the test machine, slicing and uploading that job took 39 s
  instead of 2 s. A Raspberry Pi 4 or 5 is a different machine and may be faster or
  slower; reports are welcome.
- It needs memory: allow 1 GB or more free while slicing.

If it doesn't work on your machine, the integration still monitors the printer, keeps
history and sends notifications; only printing from Home Assistant needs this app.
