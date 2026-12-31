# Using Ward

[← back to the README](../README.md)

Two ways to drive Ward: the **app** (a native window) or the **command line**. They're the same
thing — the app runs the matching `ward …` command for every action and streams its output into a
console pane, so they can never disagree, and everything works headless.

- [The app](#the-app)
- [Everyday tasks](#everyday-tasks)
- [Headless / SSH](#headless--ssh)
- [Command reference](#command-reference)

## The app

Open **Ward** from your applications, or run `ward`. It runs as **you**; anything that changes the
system (register a face, enable PAM, the keyring) asks for the admin password through the standard
prompt. Five pages:

- **Overview** — an on/off switch for face unlock; then each place you use it (login and lock screen,
  `sudo`, admin prompts) with its last unlock, its last failure and why, and how many of your recent
  attempts worked, or that only your password works there; a *Test unlock* button; what would make it better; and every health check. On first
  run it leads with **Set up Ward → Start setup**.
- **People** — pick yourself or anyone else who can unlock this login and see everything about them:
  their looks (add one for glasses, a hat, a headset…), what Ward learned from unlocks, how often they
  unlocked, and a button to delete it all. *Register again* also clears that person's added looks and
  learned views; Ward asks first.
- **Reliability** — your last 50 attempts at a glance; why some failed, most common first, with what
  helps, a button that fixes it when there is one, and when it happened; success by light and by place.
  **All attempts** lists each one by day. Times Ward did not look because a setting said so (a
  password-only place, the first login) are listed there but never counted as failures.
- **Settings** — one question first, *How careful should Ward be?* (convenience, balanced, strict, each
  described for the cameras you have), then the exceptions (*Always strict for administrator actions*,
  *Choose for each place*) and the everyday switches. Every change saves at once and offers **Undo**; the
  admin password is remembered for a few minutes. Picking a level never changes an exception, and
  lowering `sudo` or system prompts below strict asks first. Programs not listed under *Choose for each
  place* use the main level.
- **Advanced** — each part of Ward (cameras, infrared light, face recogniser, extra check against
  photos) with its state; open one to test or change it. Below: the full check, all settings, the lab,
  and running setup again.

**Setup** has three stages. *Prepare* checks the cameras, the infrared light and the recogniser by
itself while you sit still; *Your face* registers you; *Turn on* offers the keyring and switches face
unlock on, then you can test it. An infrared light Ward cannot switch or test does not stop it. If no
recogniser is installed, it asks before downloading ArcFace (non-commercial use). You can leave between
steps and come back, and running it again keeps what is already there, your face included.

Registering and calibrating happen **inside** the window — the camera view and the ring are drawn
right there, no separate pop-up.

## Everyday tasks

Each of these is a button in the app *and* a command. The commands:

**Register your face** — about half a minute, and it also measures your recognition threshold. Press
Start, look at the camera, turn your head slowly in a circle twice (either way round, no stops), then
lean in and back:
```bash
sudo ward enroll --fresh
sudo ward enroll --fresh --style ring    # hold each direction instead; --style guided: the older poses
```
A tick on the ring turns green only once a picture from that angle was really used. If one direction
stays empty, turn there; one you cannot reach is left out after a while and named at the end.

Your face is saved before the finished page appears. From there, **Test unlock** tries it at once and
says on the same page whether it worked and, if not, what to change (it counts as a real attempt in the
log). In a terminal the button is *Finish and test*, and the result is printed after the window closes.

**Add another person** to this login (any registered face unlocks; the log records `who=`):
```bash
sudo ward enroll --identity "Alex"
```

**Glasses, a headset, the dark** — a short extra sweep that adds the condition without touching the
rest of your models. For glasses, **Add glasses** on the finished page does the same:
```bash
sudo ward enroll --add glasses
ward models                              # list identities and conditions
sudo ward models --remove-condition glasses
```

**Unlock your keyring** after a face login (GNOME Keyring / KWallet), by sealing your login password:
```bash
sudo ward keyring enable                 # host key on an encrypted disk, or TPM2
```

**Faster unlocks** — the resident engine keeps the models loaded:
```bash
sudo ward daemon enable                  # on by default; `disable` loads per-attempt instead
```

**Tighten or loosen security** — presets only ever *tighten* your measured gate:
```bash
sudo ward tune policy convenience|balanced|strict
# per service: security.policy_sudo / policy_polkit / policy_login / policy_unlock  ("off" = password only there)
```
`balanced` makes the colour camera agree whenever it sees you well. `strict` requires a strong
liveness voter (shadow / anti-spoof CNN / active IR) and turns learning off. **Elevation defaults to
`strict`:** `sudo` and polkit prompts require that strong voter — tighter against a flat photo, since a
printed photo *can* pass `balanced`. The login and lock screens stay `balanced`. Relax a service with,
e.g., `sudo ward tune security.policy_sudo balanced` (empty `=` restores the default). A spoof
**lockout is available but off by default** (a lockout
only creates denial-of-service, since the password always works): turn it on with
`sudo ward tune security.lockout_failures N` to pause face unlock after N suspected-spoof failures
within `security.lockout_minutes` (default 15).

**See what's happening:**
```bash
ward log -n 10            # every attempt: distances, liveness votes, time, why it fell back
ward log --summary        # accept rate, median/p90 time, reasons with what helps, per service
ward doctor               # the full health check, with a fix for each issue
```

## Headless / SSH

Everything works without a display. The camera must be on the machine you're setting up (Ward reads
`/dev/video*` locally), but you can drive it over SSH.

```bash
sudo ward setup                 # the full chain in the terminal; registration falls back to a text
                                # pose flow automatically when there's no display
sudo ward enroll --fresh --guided   # or force the text pose flow directly
sudo ward calibrate --text          # thresholds in the terminal
sudo ward lab --text                # the reliability bench, text mode
```

Running bare `ward` on a headless box tries the app, finds no GTK, and prints the CLI commands to use.

## IPU6 / MIPI cameras (experimental)

Many 2023+ laptops (recent XPS, ThinkPad X1, Meteor/Lunar Lake machines) wire the webcam through
Intel's IPU6 over MIPI, which exposes **no plain `/dev/video*` capture node** — so the normal V4L2
path can't see it and `ward doctor` reports the sensor as unusable. Ward ships an **experimental**
libcamera backend for these. It needs the libcamera stack (`ward doctor` lists the packages for your
distro — e.g. `python3-libcamera`, `pipewire`, the GStreamer libcamera plugin; note `python3-libcamera`
is only packaged on Ubuntu 23.10+ / recent Debian) and a running PipeWire session.

To use it, set the camera to a `libcamera:<id>` device id in `/etc/ward/config.toml` (list ids with
`cam-ctrl --list-cameras` from the libcamera tools). This path is **unverified on real hardware** — if
the preview is blank or the colours look swapped, please open an issue with your camera model; the
pixel-format handling is the most likely thing to need a per-device tweak.

## Reliability corpus (replay regression)

Ward can replay recorded camera frames through the full engine instead of a live camera, so you can
build a **regression corpus** — day, night, glasses, a phone/print spoof, a stranger — and re-check
reliability after any change, with no camera and no flakiness.

```bash
# 1. record a few seconds per condition (one directory each):
sudo ward lab --record-frames ~/ward-corpus/night      # then sit in the dark; Ctrl-C when done
sudo ward lab --record-frames ~/ward-corpus/glasses    # with glasses on, normal light
sudo ward lab --record-frames ~/ward-corpus/print      # hold a printed photo of your face to the camera
#    …repeat for day, stranger (a friend), etc.

# 2. label each recording — drop an expect.json next to its index.json:
echo '{"expect":"accept","label":"night"}'  > ~/ward-corpus/night/expect.json
echo '{"expect":"accept","label":"glasses"}'> ~/ward-corpus/glasses/expect.json
echo '{"expect":"reject","label":"print"}'  > ~/ward-corpus/print/expect.json

# 3. score the whole corpus against your enrolled models:
ward benchmark replay ~/ward-corpus --user "$USER"
```

`expect` is `accept` (a genuine unlock that must succeed) or `reject` (a stranger/spoof that must
fail); optional `label` groups the row, `user` overrides the default, `note` is free text. The report
prints a per-recording ✔/✘ line plus **FRR** (genuine recordings rejected) and **FAR** (spoof/stranger
recordings accepted); the command exits non-zero if any recording disagrees with its label, so you can
wire it into a pre-commit hook or your own CI. `--json` emits the raw numbers.

**Privacy:** recorded frames are your face — keep the corpus directory local. Names ending in `corpus/`
are git-ignored by default; never commit a corpus to a shared repo. (The project's own CI runs this
harness only on synthetic, faceless frames.)

## Command reference

`*` = root needed for the action but not for `status`.

| Command | Root | What it does |
|---|---|---|
| `ward` / `ward app` | no | The manager window (runs as you; changes go through the admin prompt). |
| `ward doctor` | no | Full health check: cameras, live lighting, emitter, engine, models, resident engine, PAM. Exit 1 if anything needs fixing. |
| `ward setup` | yes | The guided chain: cameras → emitter → recogniser → register → keyring → PAM. |
| `ward enroll [--identity N] [--add C]` | yes | One guided sweep that registers AND sets the gate. `--identity` adds a person; `--add glasses` adds a condition; `--style sweep\|ring\|guided` chooses the window (default `sweep`); `--guided` text flow; `--classic` old coverage-map. |
| `ward calibrate [session\|refresh\|pose]` | yes | Re-measure the gate from guided passes (`session`), from recent unlocks (`refresh`), or rebuild your 3D face model (`pose`). `--text` for the terminal. |
| `ward models [--remove-identity N \| --remove-condition C \| --forget-learned \| --json]` | yes | List or remove identities, conditions and learned models. |
| `ward pam enable\|disable\|status` | yes | The PAM line, with backup/restore; offers to retire `pam_howdy`. |
| `ward keyring status\|enable\|disable\|repair` | yes* | Seal your login password so a face login unlocks the keyring; `repair` restores keyring PAM lines an old experiment disabled. |
| `ward daemon status\|enable\|disable` | yes* | The resident engine (`ward.service`) that keeps the models loaded for faster unlocks. |
| `ward emitter probe\|toggle-bench\|check` | yes | Find the IR LED control by measurement, benchmark its switch (enables the shadow liveness test), or view IR/RGB side by side. |
| `ward recogniser status\|install [mbf\|r50\|sface]\|use dlib\|arcface\|sface` | yes* | The embedding network: dlib (distro), ArcFace or SFace (downloaded, pinned by checksum). |
| `ward recogniser compare [NAME] [--forget]` | yes | Compares the installed recognisers on your own cameras. Run it with your name, then with another person's: about a minute each, three people or more tell the most. Without a name it shows the results. Saves measurements of the face, never pictures; changes neither the registered faces nor the settings. |
| `ward antispoof status\|on\|off\|test DIR` | yes* | The anti-spoof CNN voter (bundled MiniFASNetV2); `test` scores a folder of frames. |
| `ward tune [section.key VALUE \| policy LEVEL]` | yes | Show or change the config (validated); set the security preset. |
| `ward log [--summary\|--follow\|--json]` | no* | Recent attempts; summary rates and latency; live follow. |
| `ward lab` | yes | Live evaluation window: distances, votes and three policies side by side; record subjects to CSV. `--text` for the terminal. |
| `ward bench` | no | Time the detectors on a live frame. |
| `ward benchmark lfw\|spoof\|ir\|redteam` | no | Offline accuracy on external datasets (LFW, CelebA-Spoof, CASIA-SURF/WMCA) and a red-team of digital attacks on your own frames. Datasets are research-only, never bundled. |
| `ward update` | no | Check GitHub for a newer release (explicit; never runs during an unlock). |

Add `--help` to any command for its full options.
