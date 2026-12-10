# Ward

### Secure, open-source face unlock for Linux.

[![tests](https://github.com/0ctave/ward/actions/workflows/tests.yml/badge.svg)](https://github.com/0ctave/ward/actions/workflows/tests.yml)
[![CodeQL](https://github.com/0ctave/ward/actions/workflows/codeql.yml/badge.svg)](https://github.com/0ctave/ward/actions/workflows/codeql.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![python: 3.10–3.13](https://img.shields.io/badge/python-3.10–3.13-blue.svg)
![platform: Linux](https://img.shields.io/badge/platform-Linux-informational.svg)

Ward logs you into **login, `sudo` and system prompts with your face** — using your laptop's
infrared + colour cameras, backed by real liveness checks, on native Wayland. It's built on your
distro's own Python (no pip), and it **always falls back to your password**. Free and open source.

**[Install](docs/install.md)** · **[Usage](docs/usage.md)** · **[How it works](docs/how-it-works.md)** · **[Security](SECURITY.md)** · **[Roadmap](docs/ROADMAP.md)**

<p align="center">
  <img src="docs/demo.gif" width="640" alt="Ward unlocking a sudo prompt by face — a face-free terminal screencast">
</p>

<p align="center">
  <img src="docs/assets/app-overview.png" width="420" alt="Ward app — Overview">
  <img src="docs/assets/app-reliability.png" width="420" alt="Ward app — Reliability">
</p>

---

## Why Ward

[Howdy](https://github.com/boltgolt/howdy) brought Windows-Hello-style face login to Linux, but out
of the box it's unreliable — and the reasons have nothing to do with face recognition. It opens the
wrong camera, never switches on the infrared emitter, treats one enrolled pose as one working head
angle, and ships defaults from a 2018 webcam. The result is "works sometimes," which for
authentication is the worst outcome.

Ward ships **its own engine** (on the same proven pieces — dlib, OpenCV, V4L2) and fixes the setup
instead of the algorithm: it finds and lights the IR emitter, enrolls many poses in one guided
sweep, measures the match threshold from *your* face, adds liveness, and tells you exactly what it's
doing. And it never locks you out — every failure falls through to the password.

### Ward vs Howdy

Howdy is pleasant when it works and is widely packaged; its weak spots are setup and security, which
it's [honest about](https://github.com/boltgolt/howdy). Ward targets exactly those. Each cell is
factual; see **[Migrating from Howdy](docs/migrating-from-howdy.md)** to move across without losing
your password fallback.

| | Ward | Howdy |
|---|---|---|
| **Right camera** | auto-detected by probing the stream's pixel format | manual `device_path`; wrong `/dev/videoN` is a top failure |
| **IR emitter** | lit by measurement, re-applied at boot/resume | offloaded to a separate tool; often never fires in the dark |
| **Poses per enrollment** | many, in one guided sweep | one still capture (users add models by hand per lighting) |
| **Match threshold** | measured from held-out frames of *your* face | one fixed default (`certainty`) |
| **Liveness** | IR cross-spectrum + anti-spoof CNN + motion + optional emitter shadow | none — face matching only; a printed photo can defeat it |
| **Fail-open** | every failure falls to the password, with a SIGALRM hard-timeout backstop | falls to the password too (PAM) |
| **Wayland / greeter** | native GTK 4 app; PAM text shown on GDM/SDDM/KDE | works, but greeter + PAM setup is a recurring rough edge |
| **Dependencies** | distro Python, **zero pip** | dlib via pip (`--break-system-packages`) on distros where it isn't packaged |
| **Maintenance** | active | low-activity; 3.0 rewrite in beta since late 2023, stable line is the older 2.x |

## Features

- 🌙 **Works in the dark.** Uses the infrared camera and turns on its emitter, so it sees you at
  midnight the same as at noon.
- 🛡️ **Real liveness, honest about it.** A phone or monitor emits no infrared, so a replayed face is
  absent from the IR frame and rejected; an anti-spoof CNN and a motion check back that up. It's
  strong convenience — [not Face ID](docs/how-it-works.md#honest-limits), and it says so.
- 🎯 **Thresholds measured, not guessed.** One guided enrollment captures several poses *and* sets
  the recognition gate from held-out frames of your own face.
- 🖥️ **A real app, or a real CLI.** A native GTK 4 / libadwaita window for setup, people and
  reliability — or do everything from the terminal, including headless over SSH.
- ⚡ **Fast.** A sandboxed resident engine keeps the models loaded, so an unlock starts ~1 s sooner.
- 🔓 **Unlocks your keyring**, logs **every attempt**, supports **several people per login**, and
  adapts to **glasses / headset / night**.
- 🐧 **Distro Python, zero pip deps.** Tested on Debian, Ubuntu, Fedora, Arch and openSUSE.

## Quick start

**Install from your distro** (pulls in its own dependencies):

```bash
# Ubuntu 24.04 & derivatives
sudo add-apt-repository ppa:0ctave/ward && sudo apt update && sudo apt install ward

# Fedora
sudo dnf copr enable 0ctave/ward && sudo dnf install ward
```

(The PPA targets **Ubuntu 24.04+**; Arch is **coming to the AUR** — for now use source.) Or grab the
`.deb` from [Releases](https://github.com/0ctave/ward/releases/latest), or install **from source** on
any distro:

```bash
sudo apt install python3-opencv python3-gi python3-gi-cairo gir1.2-adw-1 gcc libc6-dev  # Debian/Ubuntu deps
git clone https://github.com/0ctave/ward && cd ward && sudo ./install.sh
```

Then **set it up** — open "Ward" from your apps (or run `ward`) and follow the guided wizard:

```bash
ward
```

That's it: the app walks you through cameras → infrared → registering your face → turning it on, all
in one window. Prefer the terminal (or on a server)? `sudo ward setup` does the same thing, and it
works headless. Full details, per-distro dependencies, the dlib-vs-ArcFace choice and troubleshooting
are in the **[Install guide](docs/install.md)**.

> [!NOTE]
> Ward is at its best on a laptop with a **Windows Hello infrared camera** (most 2019+
> business/premium models), including modules that share one USB bus between IR and colour. A plain
> colour webcam works too, just without infrared liveness and night unlock. Newer MIPI/IPU6 webcams
> (recent XPS, ThinkPad X1, Meteor/Lunar Lake) with no `/dev/video` node have an **experimental,
> unverified** libcamera backend — see [Usage → IPU6 / MIPI cameras](docs/usage.md#ipu6--mipi-cameras-experimental).

## Documentation

| Guide | What's in it |
|---|---|
| **[Install](docs/install.md)** | Prerequisites, per-distro dependencies, the recogniser choice, distro packages, headless, uninstall, troubleshooting. |
| **[Usage](docs/usage.md)** | The app, everyday tasks (people, glasses, keyring, policy, speed), headless/SSH, and the full command reference. |
| **[How it works](docs/how-it-works.md)** | Why Linux face unlock is unreliable and how Ward fixes each part — IR, emitter, poses, measured thresholds, liveness, and the honest limits. |
| **[Migrating from Howdy](docs/migrating-from-howdy.md)** | Install alongside Howdy, let Ward retire it, verify, fully remove it, and roll back. |
| **[Security](SECURITY.md)** | Threat model, what's in and out of scope, the fail-open guarantee, and how to report a vulnerability. |
| **[FAQ](docs/faq.md)** | Quick answers: security vs Face ID, lock-out, privacy, no-IR webcams, suspend/resume, keyring, twins. |
| **[Design](docs/DESIGN.md)** · **[Roadmap](docs/ROADMAP.md)** | Full rationale and thresholds · what's planned next. |
| **[Changelog](CHANGELOG.md)** · **[Releases](https://github.com/0ctave/ward/releases)** | What shipped in each version, newest first. |

## Security & limits, up front

Ward is a **2D** face system — no depth sensor. It defeats phone-screen photos and darkness; it does
**not** claim to defeat a high-quality printed photograph, and identical twins defeat any 2D
system. Because a printed photo *can* pass the everyday preset, **`sudo` and polkit default to a
`strict` preset** that requires a strong liveness voter to elevate; login and screen-unlock stay
`balanced` (both tunable per service). Treat it as **strong convenience with a password fallback** —
the class of Windows Hello on the same hardware, not Face ID. No false-accept *rate* is certified
yet. See [How it works → Honest limits](docs/how-it-works.md#honest-limits) and
[SECURITY.md](SECURITY.md).

## Contributing

Issues and PRs welcome — especially **camera quirks from other laptops** (attach your `ward doctor`
output) and portability fixes. Start with [CONTRIBUTING.md](CONTRIBUTING.md) and the
[Code of Conduct](CODE_OF_CONDUCT.md).

## License

[MIT](LICENSE) © 2026 octave. The bundled YuNet and MiniFASNetV2 models are Apache-2.0
(see `ward/models/`).
