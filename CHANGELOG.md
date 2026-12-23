# Changelog

## Unreleased

### Added
- IR camera support for ASUS Zenbook / Sonix `3277:0033` and similar multi-camera UVC modules: an IR companion interface that exposes `GREY+MJPG` next to the RGB interface is now classified as IR; `ward emitter probe`/`toggle-bench` fall back to the configured `cameras.ir` and search UVC extension units across sibling video nodes, reporting the last errno when none is reachable; text-mode enrollment keeps sampling up to 4 s until enough lit frames are collected and accepts dim IR frames after normalisation instead of rejecting them as blurred.

## 0.15.0 — 2026-12-10

### Changed
- `ward lab` now compares the **real** security presets (convenience / balanced / strict) via the same decision function the authenticator uses, instead of a private copy that had drifted — so each column shows what sudo / login / polkit would actually decide on that frame. The per-subject summary reports IR and RGB separately (previously only the first sample's camera), tags each subject genuine / impostor / spoof, and every sample records a per-stage latency breakdown (capture / observe / recognise / liveness / pose) in the CSV.
- The emitter-modulation shadow liveness test now skips its LED toggle (and the ~4 settle frames it costs) when the IR face is already saturated. A blown face makes it abstain regardless, so paying the toggle latency was pure lag — this trims it from every unlock on modules whose emitter over-exposes the face, with no change to the decision.
- The recognition decision fuses each camera's frames once per attempt step instead of twice, trimming redundant work from the hot path (no behaviour change).

### Fixed
- On systems with per-service, declarative PAM (NixOS), `ward doctor` and the app no longer report face unlock as "NOT enabled" when it is in fact wired in. Status detection now also reads the per-service `/etc/pam.d` files (sudo, login, polkit…), reports which services are covered, and the "enable" guidance points at the OS config / the ward NixOS module instead of `ward pam enable` (which can't edit a read-only `/nix/store` PAM stack).

## 0.14.0 — 2026-12-10

### Added
- Pre-warm on lock (roadmap R5): the daemon watches logind and opens the cameras + lights the IR emitter while the screen is locked, so an unlock reuses an already-exposed frame instead of waiting ~0.5–2 s for the camera to open. Released after 20 s idle; fail-open (no gdbus / open failure falls back to the attempt opening its own cameras); gated by `timing.prewarm_on_lock` (on by default). The greeter lock-signal match is unverified on hardware yet, so the win is not yet measured end-to-end.
- The enrolment coach now honours the desktop **“reduce animations”** preference — it snaps between poses and drops the idle pulse/throb/breathe instead of easing — and marks each covered direction on the coverage ring with a **solid node (a shape cue)**, so progress no longer depends on the green-vs-accent colour difference alone (legible to colour-blind users and in greyscale).

### Changed
- The manager window now uses an adaptive libadwaita layout — a navigation split view with a collapsing sidebar and a per-page title in the header (it used to read “Ward” on every page). The setup wizard and the in-app camera flow lock the sidebar and Refresh while they run, so a stray click can't abandon them. Falls back to the classic layout on libadwaita < 1.4 (Ubuntu 22.04, Debian 12).

### Fixed
- Enrolment and the lab window are now usable from the keyboard: Tab moves focus and arrow keys, Space and typing reach the controls — the window key handler used to swallow every key, so the lab's subject field could not be typed into and nothing was focusable. Esc still cancels and Enter still confirms.
- Screen readers now follow the enrolment flow. The coach and camera-preview widgets carry accessible names, and each change of guidance ("Turn left", "Hold still", "Step 2 of 8", "Done") is announced — previously all of it was drawn in pixels or in overlay labels that were never in the focus order, so an assistive-tech user got nothing during this credential-setup step.

### Packaging
- NixOS: ward now ships a flake module and package — `services.ward.enable = true;` installs it, runs the resident engine, and wires PAM declaratively via `security.pam.services` (fail-open), instead of hand-rolling a derivation.

## 0.13.0 — 2026-12-10

### Added
- App header and `ward enroll` banner now show the running version (e.g. "face unlock · v0.7.0")
- `behaviour.sound` — a discreet confirmation chime in the enrol coach window (on by default; silent until the runtime ships a sound library).
- Opt-in liveness.accept_strong_when_saturated (default off): accept a match well inside the gate when IR saturation forced the shadow voter to abstain — recovers over-exposed genuine unlocks (security trade-off)

### Changed
- Coach enroll polish: the head now eases between poses (no snapping); the camera chip is a clean self-view (the strange viewfinder box is gone); the start text is shorter
- Coach render performance: the per-frame redraw moved from a perpetual 60fps GLib timeout to GTK's frame clock with a dirty/idle flag (vsync-aligned, auto-throttled when hidden, stops when static), and the stream-ui snapshot JPEG quality dropped 72→40 (~half the encode+decode cost, invisible on the small camera chip)
- Enroll coach now SLIDES around the ring to where your head points (its position = guidance), so hitting a diagonal is 'slide the shield onto the glowing segment' — direct 2-D navigation instead of juggling yaw and pitch. The centre/hub hold now fills the ring so you see it working and hold still
- Enroll coach tracking is steadier: a dead-band ignores the ~2° pose-estimator jitter so the head is rock-steady when you hold still, and follows real moves snappily so it's not laggy. The coverage ring no longer zooms when leaning in/out (only the head resizes gently, with clear in/out chevrons), and the on-screen text is shorter
- Enroll coach visual polish pass (from a UI critique): clean ring (no black halos smearing into neighbouring green), next-direction arrow moved outside the ring, per-segment arrival is a light green pop while the full green-ring flash is reserved for the real finish, concentric soft shadow (no ghost outline), clean dashed-oval lean target, draw-on completion check, and friendly micro-animations (blink, happy bob on arrival, eyes glance to the target, segment-complete pops, breathing idle, constellation of coverage, spring-snap follow)
- Enrol/calibrate now use a Coach: a 3-D shield demonstrates each pose to copy, with the live camera as a small chip — replaces the cue-drawn-over-your-face overlay. (`--classic` keeps the old coverage map.)
- Enroll feedback: overshooting a direction now shows an amber 'ease back' arrow pointing back (you no longer swing way past the target), reaching one flashes the ring green decisively, and the extreme 'look down' target is softened to -20°
- Enroll intro text no longer overlaps the coach (the shield drops down during the intro to give the text its own band). Lean passes now show DEPTH: the shield mirrors your real distance (grows as you lean in / shrinks as you lean back) and you fill a dashed target-size outline, instead of a fixed gentle resize
- Enroll is now a Face-ID-style scan by default: the coach shield mirrors your live head position inside a coverage ring you fill by roaming (segments light green as covered, one arrow points to the next). No exact angles to hit; the eased follow removes the registration stutter. The old fixed-pose sweep is still available with --style guided
- Enroll poses are less fussy: wider 12° arrival band, and the coach now says whether you are short of the target ("a little more"), past it ("ease back"), or on it ("hold still")
- Guided-enroll window intro now describes the coach ("copy the coach") instead of "follow the arrow"
- No more double admin prompts in the app: the polkit policy is now auth_admin_keep, so one authorisation covers a short burst (the first-run wizard, or an action and its follow-up store read, ask ONCE instead of per step); and an ordinary action no longer drags a privileged store re-read along just because the People page is open. Also: register directly from the cold People page without unlocking the list first, and the console no longer mislabels pkexec actions as 'sudo'
- Smoother app navigation: drilling into the enroll/camera page slides left (back slides right) instead of an undirected crossfade, the coach fades in gently instead of popping, page crossfades are tuned to 200ms, and the auth-wait copy is calmer. All transitions honour the system's reduce-motion setting automatically

### Fixed
- Coach enroll: the live-camera chip no longer balloons to full size and cover the coach — a Gtk.Picture reports its paintable's natural size, which Gtk.Overlay gave the non-FILL chip, so a real frame grew it to 640x360; oversized frames are now scaled to the chip size
- Coach head movement is smooth again: the spring follow added in 0.10.0 reached the target in ~2 frames, but the enroll loop only sends ~14-18 pose updates/s, so the head snapped to each update then waited (stutter). Reverted to a gentle ramped ease that glides continuously between the sparse updates
- Enroll now re-centres on the user's neutral: the guided/ring scan measures your resting head pose during the intro and makes every target relative to it. Fixes the pose bias (a low laptop camera read a level head as looking up ~18°, which made the avatar mismatch your head and the down poses nearly unreachable)
- IR saturation handling: meter the clipped-pixel fraction, flag a clipping face as "blown" even when its mean is mid-band (so the engine guides the user back), and cap exposure down on cameras with manual control
- The 'look up' pose is reachable again, and the coach move is smooth: the nose-ratio pitch estimate saturates and inverts past ~+12° on a low laptop camera, so an +18° up target was impossible (the user pushed up until the estimate flipped to -45°) — up targets lowered to +12/+10 so they're held in-range. And the frame-clock redraw from 0.10.0 (which added lag) is reverted to the plain 60fps timer with the self-balancing ease that tested well

## 0.6.0 — 2026-12-07

### Added
- `ward emitter levels` sweeps the IR LED control from off to full and reports your face's brightness / clipping at each level, so you can tell whether the emitter can be *dimmed* (vs only switched) and at which level a close face stops blowing out. On fixed-brightness Windows-Hello modules it confirms the LED is a switch, not a dimmer.
- `behaviour.record_dir` (and `ward auth --record DIR`) saves each unlock attempt's frame sets to disk for offline replay and analysis, owner-only and fully fail-open (recording never affects an unlock). Replay a captured attempt with `ward auth --replay <dir>/attempt-NN`. The cap is configurable via `behaviour.record_cap` (default 10), and `behaviour.record_which="fail"` keeps only the attempts that fell through to the password — the spontaneous failures worth studying — discarding accepted ones.
- Stdlib-only release toolchain under `tools/`: `tools/changelog.py` manages conflict-free `changelog.d/` fragments (each PR adds its own file, so changelogs never merge-conflict) and `tools/release.py X.Y.Z` cuts a release in one command — assembling the pending fragments into a dated `CHANGELOG.md` section, bumping the version in all five authored files (`ward/__init__.py`, `pyproject.toml`, PKGBUILD, the RPM spec with a correctly-dated `%changelog` stanza, and the native `debian/changelog`), then committing and tagging `vX.Y.Z` for the release workflow. See `RELEASING.md`.
- When the IR face is persistently blown out (too close to a fixed, bright IR emitter the hardware can't dim and a camera with no exposure control), the unlock now shows "Move back a little — too close to the IR camera" instead of silently falling through to the password — the one fix the user can act on. Paired with the saturation-aware liveness voters, a too-close face now fails clearly and recoverably.

### Changed
- **The app Settings page now asks for the admin password once, not once per toggle.** Policy, per-service and behaviour changes are collected and applied together via a single `ward tune` call behind one `pkexec` prompt (an "Apply"/"Discard" row shows the pending count), instead of a separate prompt per control.
- `ward tune` accepts **several `section.key=value` pairs in one invocation** (applied atomically — a bad key saves nothing), in addition to the existing `ward tune section.key VALUE` form.
- The P4 near-gate anti-spoof requirement now applies only to **privileged services** (sudo / polkit), not the convenience unlock/login path. A near-gate IR match carried by `motion` alone — common at night when the shadow test can't conclude — still unlocks your screen/login as before, while sudo and polkit keep the stricter "an anti-spoof voter must PASS" rule. The IR→RGB fallback requirement stays on every service. (Resolves the night-convenience regression the code review flagged.)
- `ward log --summary` now prints a human label beside each failure-reason code, from a new shared `ward/reasons.py` table that the manager app also uses — so the app and CLI can no longer drift on what a reason means (a new reason gets its label + tip in one place).
- `ward log --summary -n N` now honours an explicit `-n 20` (it was silently ignored by a magic-number check); `-n` defaults to showing the last 20 for the listing and all attempts for `--summary` unless set.

### Fixed
- `ward doctor` no longer false-alarms "cannot import dlib/cv2" on packaged installs. It checked whichever `python3` was on `PATH`, but a packaged ward (deb/rpm/nix) pins its own interpreter via the `ward-auth` wrapper — so on NixOS the unrelated PATH python shadowed the real answer and reported a `✘` even though ward's runtime had dlib. Doctor now reports ward's actual runtime capability, fails only when the *configured* recogniser is `dlib` and it genuinely can't import, and keeps the shadowing-PATH-python warning only for source/pip installs where ward truly runs under the PATH python.
- The classic free-move enrollment (`ward enroll --classic`) and the standalone calibration window (`ward calibrate`) now bound their OpenCV thread count like the guided window does, so the live preview no longer oversubscribes every core and starve the embedding worker — the same ~60× embed slowdown that PR #28 fixed for guided enrollment.
- Liveness voters are now robust to an over-exposed (blown) IR face — the dominant real-world failure in the attempt log (30–53% of face pixels clipped at 255), which broke recognition *and* made the liveness voters misfire:
- The shadow (emitter-toggle) test ABSTAINS instead of FAILing on a saturated face. Clipped pixels read 255 in both toggle frames, so a blown genuine face shows a uniform delta and used to read as a flat-surface spoof (`spoof:shadow`); saturation now suspends the test rather than failing it.
- The motion voter ABSTAINS instead of PASSing when the optical-flow residual exceeds the displacement (`rms > moved`) — incoherent tracking on a lost/blown face scattering points, not the non-rigid motion of a real head.
- Pose-guided enrollment no longer crashes on machines without `python3-dlib` (the common ArcFace + YuNet setup on most distros). Head pose now falls back to YuNet's 5 landmarks when dlib's 68-point predictor is absent, so `ward setup` / `ward enroll` complete instead of raising `RuntimeError: the 68-point landmarks (pose) needs python3-dlib`.
- ArcFace enrollment now captures IR models. The IR (primary) sample reached the embedding worker without its YuNet landmarks, so ArcFace alignment failed and every IR embed was dropped — enrollment produced RGB-only models and no dark-room unlock. The landmarks now travel with the sample.
- Enrollment is dramatically faster: it now bounds its OpenCV thread count (via `hw.apply()`, as the auth path already did) so the preview and the embedding worker no longer oversubscribe every core and thrash — an ArcFace embed that measured ~500 ms during a sweep drops to ~8 ms, and a pose completes in ~1–3 s instead of ~10–15 s. Also a wider 14° arrival band for the noisier 5-point pose, on-target-only sampling, and up to two embed jobs in flight.
- Face unlock now works on packaged installs at the real login screen and for `sudo` (issue #30). `ward pam enable` writes the native `pam_ward.so` line with an explicit `helper=<ward-auth path>` resolved from the install prefix, instead of relying on the module's hardcoded `/usr/local/bin/ward-auth` default — so the PPA/`.deb` (and `.rpm`) layout under `/usr/bin/ward-auth` is found instead of falling through to the password. Existing broken lines are upgraded in place on the next `pam enable`.
- `cosmic-greeter` (Pop!_OS / COSMIC) is now recognised as a login greeter — it gets the login security policy, the keyring auto-unlock, and session-login handling, matching gdm/sddm/lightdm/greetd.
- The release workflow no longer fails when the GitHub release already exists — it creates the release if absent, else uploads the `.deb` to it (idempotent).
- **Fixed RGB starvation and a flickering emitter check on IR+RGB modules that share one USB bus** (issue #31). Enrollment pose sampling and the emitter check now read each camera independently (`read_set(sync=False)`) instead of dropping the slower RGB frame against a fresher IR one, so RGB no longer stalls to a fraction of a frame per second. The emitter check now judges by the brightest IR frame of a short window, so firmware that lights the LED only on alternate frames reads as "works" instead of flipping. The auth pipeline and liveness voters keep the time-paired synced reads unchanged.
- The in-app setup wizard now has a **recogniser step** before "Register", mirroring `ward setup`: on distros without `python3-dlib` (Fedora/Ubuntu/Debian) it installs the bundled ArcFace model so enrolment can embed, instead of dead-ending the first-run Register step at the first frame. `health.collect` exposes `embedder_ok`/`recogniser` for it.
- Password/confirm dialogs in the app now **submit on Enter** (and cancel on Esc) instead of forcing a mouse click, and the disabled Overview on-switch explains itself with a tooltip ("Register a face first").

### Security
- Low-confidence accepts now require a real anti-spoof voter (cross / shadow / CNN) to PASS, not `motion` alone. Driven by the attempt log, where `motion`-only carried 14% of accepts (many at a near-gate distance) and the rare IR→RGB fallback skips the RGB-agreement second factor: an accept whose recognition distance is within 0.03 of the gate, or that runs on the RGB fallback (IR present but dark), must be carried by an anti-spoof PASS. At night the carrier is the IR shadow voter (cross-spectrum and the RGB CNN abstain without a lit RGB face); when the shadow test also can't conclude, a *near-gate* IR match that motion alone used to carry now falls through to the password instead — a deliberate trade of a little night convenience for not accepting a marginal recognition on the weakest voter. A motion-only profile (no anti-spoof voter wired) is never required to have one, and every blocked accept falls to the password — never a lockout (fail-open preserved).
- The shadow (emitter-toggle) liveness test no longer false-rejects a genuine face on a single transient frame: a shadow FAIL now re-tests once before it sticks as a spoof. A real spoof (no IR emitter response) still fails both times; a frame caught mid-toggle clears. The attempt log showed 7 such false `spoof:shadow` rejections of the owner, all at a confident recognition distance.

### Docs
- Documentation accuracy pass: corrected the false "Fedora packages dlib" claim (only openSUSE Tumbleweed does — Fedora/Ubuntu/Debian default to ArcFace), stopped describing the off-by-default spoof lockout and the experimental whitened path as live behaviour, added an honest note that a genuine accept carries one liveness PASS (not an enforced quorum), noted the PPA is Ubuntu 24.04+, and added a `docs/faq.md` plus Changelog/Releases links.
- Install guide and README now lead with the live package channels — the Ubuntu PPA (`ppa:0ctave/ward`), Fedora Copr (`0ctave/ward`) and the `.deb` from Releases — with from-source kept as the universal fallback.
- Roadmap refreshed for v0.5.0: §0 "Where we stand" and the milestones now reflect what actually shipped (resident daemon R4, the manager app + in-window wizard U1–U3, anti-spoof CNN L5, keyring K1/K2, packaging + launch), with a v0.4.0→launch status log and the remaining 0.6/0.7/1.0 themes re-pointed at what is genuinely left.

### Packaging
- New `publish-packages` workflow auto-pushes to the AUR and submits a Fedora COPR build on each `v*` tag (secret-gated: no-ops until `AUR_SSH_PRIVATE_KEY` / `COPR_CONFIG` are set). See RELEASING.md.
- New `changelog` CI check: a pull request that adds no `changelog.d/` fragment fails unless it carries the `skip-changelog` label, so every user-facing change ships with a changelog entry.
- `.gitignore`: ignore packaging build byproducts (`debian/files`, debhelper stamps/substvars, `debian/ward/`, `rpmbuild/`, and generated `*.deb`/`*.dsc`/`*.changes`/`*.buildinfo`/`*.src.rpm`) so a stray `git add -A` after a local `debuild`/`rpmbuild` run can never commit them.
- `debian/control`: drop `gcc`/`libc6-dev` from Build-Depends (provided by build-essential) and the redundant `libc6` from Depends (pulled by `${shlibs:Depends}`), clearing the lintian errors on the PPA source upload. Add `.copr/Makefile` so the Fedora Copr SCM package builds via `make_srpm` (the plain-tarball spec is not buildable by rpkg); correct the Copr instructions in `packaging/README.md`.

## 0.5.0 — 2026-10-28

### Launch readiness
- The README now shows the **face-free terminal demo** (`docs/demo.gif`) as its hero.
- Fixed the `<you>` placeholder in the package URLs (`PKGBUILD`, `ward.spec`, `build-deb.sh`) that
  would have shipped broken homepage links, and added **`packaging/README.md`** — a maintainer
  runbook for AUR / Fedora COPR / Ubuntu PPA / Flathub and the per-release checklist.

### Docs: migrating from Howdy
- New **[Migrating from Howdy](docs/migrating-from-howdy.md)** guide and an honest **Ward vs Howdy**
  comparison table in the README (right camera, IR emitter, poses, measured threshold, liveness,
  fail-open, Wayland/greeter, zero-pip deps). GitHub Discussions is now the place for questions,
  ideas and "does it work on my laptop" reports (linked from the issue picker).

### Polish
- `doctor` and the app's health report now read the shadow-test latency cutoff from the engine's
  `emitter.SHADOW_MAX_LATENCY_MS` instead of a hardcoded `150`, so the reported threshold can't drift
  from the one the engine actually gates on.
- Fixed a latent cache leak: the shadow-test vote was cached on the Engine and reset only by
  `authenticate()`, so the lab (which reuses one Engine across samples) would have frozen the first
  shadow vote for the whole session once an emitter was wired in. The lab now resets it per sample.

### Engine hardening & portability CI
- The liveness **accept/reject core** is now a pure `Engine._accept_votes(...)` helper with its own
  unit-test case table (single PASS, strict-needs-a-strong-voter, any FAIL, all-abstain with/without
  `require_liveness_when_available`, `n_pass ≥ required`). It was previously inline in `_decide` with
  no direct test. Behaviour is unchanged — this is a refactor plus coverage of the security core.
- `Models.preload()` now also builds the **YuNet detector** (a one-shot dummy detect, fail-soft), so
  the ~50–150 ms detector init overlaps the camera open instead of landing on the first frame on the
  cold path; the daemon's duplicate warm-up is removed.
- New **`distros` CI workflow** (weekly + on-demand) runs the portability matrix — Debian 12,
  Ubuntu 22.04, Fedora, Arch, openSUSE Tumbleweed — via the existing container harness, so the
  version/distro fallbacks (3.10 TOML, 3.13 libcrypt, the YuNet graph split, dlib) are exercised.

### Enrollment embeds the same frames auth does (accuracy)
- Fixed a train/serve mismatch: unlock embedded a **brightness-normalised** crop while enrollment
  embedded the **raw** frame, so models captured in dim/bright/night light (the "change the light"
  and IR passes) could never be reproduced at unlock. Both paths now go through one shared
  `brightness.embed_rgb` helper — identical for in-range frames (well-lit enrolments unchanged),
  identically normalised for out-of-range ones. Re-enroll to rebuild the affected models.

### Setup steers around the missing dlib embedder
- On Debian/Ubuntu/Fedora `python3-dlib` isn't packaged and pip is not used, so the default
  `recogniser=dlib` had no embedder and failed at the first frame. `ward setup` now probes dlib and
  defaults to installing ArcFace when neither embedder is present, and `doctor` reports a missing
  dlib embedder as a real **failure** (with a fix) instead of a note.

### PAM hardening
- The keyring unseal (which materialises your cleartext login password for `pam_gnome_keyring` /
  `pam_kwallet`) now runs **only for login/unlock services** (`gdm-password`, `sddm`, `lightdm`,
  `login`, `greetd`, `kde`) — never for `sudo`/`su`/`polkit`, which don't unlock a keyring and so
  never need the password materialised.
- `ward pam enable` now **refuses to silently bypass a second factor**: if a required/requisite 2FA
  module (`pam_u2f`, `pam_google_authenticator`, `pam_yubico`, …) sits after where the ward line
  goes, its success-jump would skip it, so enable stops with a clear message (use `--force` to
  override). (`pam_faillock` is not treated as a second factor — its authfail line only acts on
  failure, and it's in Fedora's default stack.)

### Manager app: clearer setup, safer first run
- The setup wizard's **anti-spoof** step now only appears when there's a colour camera (the CNN is
  colour-only and abstains on IR), and it reflects the current state — a satisfied "already on" step
  instead of an actionable "Turn on" when it's already enabled (the default). Matches the terminal
  `ward setup`.
- **Cancelling the admin password prompt** during an in-app enroll/calibrate now shows a toast and
  reveals the console, instead of silently flipping back (it used to look like a dead button).
- The Overview **On switch can't enable face unlock with nobody enrolled**: on first run it's
  disabled so "Start setup" is the single entry point, and toggling it on with no enrolled face
  routes through the wizard (which registers first) rather than wiring up a doomed face step.

### Faster, less fussy enrollment hold
- Each pose fills (and the "Hold still…" cue clears) sooner: the per-pose usable-sample target
  drops from 12 to **9** for the guided sweep and **8** for `--style ring` (the ring pools its
  honest held-out gate across 12 poses, so each one can hold fewer). Both still pool 24 held-out
  frames per spectrum and keep a 4-sample-per-pose model, so the measured gate is unchanged — the
  hold per pose is ~25 % shorter (guided) / ~33 % shorter (ring).
- The pose arrival band widens 8° → **10°**, so samples start banking while the head is still
  settling instead of only after a dead-stop; still well above the estimator's ±4° noise and below
  the 18° nearest inter-pose gap. The arrow's overshoot-reversal is now a fixed ~13.6° of overshoot
  (band-independent), so widening the band didn't push the reversal point out with it.

## 0.4.0 — 2026-10-25

### Experimental: segmented coverage-ring enrollment
- `ward enroll --style ring` offers a second, Face-ID-style enrol experience: instead of stepping
  through discrete poses, eight direction segments sit around your face and **light green as you
  reach each one — fill the ring**. An ellipse of eight directions (yaw ±28°, up +18° / down −24°,
  the same reliable extents as the guided sweep) plus the frontal hub and the shared lean/light
  tail, so it captures the diagonals the five-point sweep never did — better off-angle coverage.
- It reuses the exact capture → sampler → `build_from_captures` backend and the honest held-out
  gate; the default guided sweep and all its tests are untouched. A single arrow still points from
  your current pose to the active segment (direction decided only in `cue_direction`, golden rule 5).
  Overlay verified by PNG render; two new flow/overlay tests (285 total, green).

### Coherence & robustness pass
- Security defaults now match the docs: spoof **lockout is off by default** (`lockout_failures = 0`;
  the password is always available, so a lockout only creates denial-of-service), and the
  "two PASSes" language is honest — `balanced` accepts on a single liveness PASS when the other
  voters abstain (the normal IR-only night-unlock case), so two-of-two is a soft ceiling, not a
  gate. The `whitened` path defaults off everywhere (the engine no longer defaulted a missing key
  to on) and is documented as experimental.
- **Fail-open hardening:** the engine now claims the camera and emitter *inside* the try/finally,
  so an error while setting up the stream always releases the device and the IR LED — a resident
  daemon can no longer leak either until it is restarted.
- **Less drift between layers:** one canonical list of forwarded PAM env vars (`daemon.PAM_ENV`,
  imported by the client; the C module cross-references it); the daemon now round-trips the full
  attempt `Outcome` (whitened distances, learned model, policy level) to the client; the fast-path
  auth timeouts derive from one config value (`timing.hard_timeout_ms`) as a documented cascade;
  and user resolution no longer trusts a root `PAM_USER` (it resolves the real human behind an
  elevation, with a kernel-login-uid fallback).
- **Rename:** `ward/manage.py` → `ward/appdata.py`, ending the confusing clash with
  `ward/cli/manage.py`. No behaviour change.

### Clearer, wider-angle enrollment
- The default `ward enroll` guided sweep now asks for **real head turns**. The four angular
  targets widened — yaw ±20° → **±28°**, look-up +15° → **+18°**, look-down −18° → **−24°** — and
  the arrival band is a **flat 8°** (was `0.6 × target`, which let a 15° look-up be satisfied by a
  level head and let you stop at ~40 % of the turn). Off-angle pose models are now fused from
  genuinely-turned frames, which is the reliability fix (the old shallow angles barely moved the
  head). Every band stays below the dlib ResNet ~30–35° yaw knee and inside the storage edges, so
  it is wider, not riskier. The `centre` pose still accepts a resting head; a pose that can't be
  reached still fails open (it is listed under "No model for:", password untouched).
- **Clearer cueing.** The word chip now switches to **"Hold still…"** the moment you are on-target
  and the ring is filling (it used to keep saying "Turn left" while frames accumulated, so people
  drifted out of band), shows **"Ease back a little"** on an overshoot so the word never contradicts
  the arrow, and the per-pose success beat is now a labelled **"✓ Got it"** held a touch longer. A
  **"Step N of M"** caption, a real multi-line **intro** ("Ward will learn your face… your password
  always works") with a readable 5 s countdown, and plainer lean/light wording round it out. The
  done card leads with **"Your face is set up — you can now unlock with your face."**
- Arrow direction is still decided in exactly one place (`cue_direction`, display space, golden
  rule 5); the word only follows it. The overshoot-reversal threshold is 3.4σ of the ±4° estimator
  jitter so a noise spike near the target can't flip the arrow.

### Visible sudo feedback + a doctor pre-flight
- `sudo` face unlock now shows the "Looking for your face…" status line. The native PAM module
  nulls the helper's stderr, so feedback finds the caller's terminal via PAM_TTY (normalised —
  sudo may give `pts/3` without the `/dev` prefix) or the controlling `/dev/tty`. Terminal
  services only, so a login greeter never gets it.
- `ward doctor` pre-flights user resolution: with PAM on, it reports which user sudo/login will
  authenticate (the login uid) and warns if that user has no enrolled face — catching the
  'sudo → root → no-models → password' class of bug before you hit it.

### Docs
- Split the monolithic README into a crisp landing page plus focused guides: `docs/install.md`
  (prerequisites, per-distro deps, recogniser choice, packages, headless, uninstall, troubleshooting),
  `docs/usage.md` (the app, everyday tasks, headless, full command reference) and
  `docs/how-it-works.md` (the 'why face unlock fails on Linux' guide, rewritten Ward-first with the
  stale Howdy-scale threshold numbers corrected). README is now scannable: features, quick start, a
  docs index, and up-front honest limits.

### Coherent setup flow
- The **app is the front door**: `ward` with no arguments (and the desktop launcher) opens the
  manager window; `install.sh` now points first-time users to the app, not `sudo ward setup`.
- First-run Overview leads with a prominent **Set up Ward → Start setup** card that launches the
  in-app wizard (everything graphical, in one window). The terminal `ward setup` stays for
  headless/SSH and now tips toward the app when a display is available.

### CI/CD and update checking
- Workflows: `tests` (unit suite + PAM build), `lint` (byte-compile + ruff F/E9 advisory, `gcc -Werror` on the PAM module, cppcheck, shellcheck), `codeql` (Python + C security scanning, weekly), `release` (on a `v*` tag: run tests, build the .deb, publish a GitHub Release with checksums). `dependabot.yml` keeps the Actions current. All workflows run least-privilege (`permissions: contents: read`).
- `ward update` checks GitHub for a newer release — explicit, best-effort, stdlib-only, and never on the auth path (the PAM module, `ward-auth` and the daemon don't import it). `ward doctor` shows a cached result only (no network). `ward/update.py`, tested without the network.

### In-app setup wizard
- `ward app` → Advanced → *Run the full setup* is now a real graphical wizard drawn **inside** the
  window, not a shell-out to the terminal flow. It steps through cameras → IR emitter → anti-spoof →
  register → keyring → turn-on, each reversible, with Skip for the optional ones and Back/Leave; the
  register step uses the in-app camera page and keyring asks for the password in a dialog (the old
  button ran `ward setup` with no stdin, so every choice silently took its default and enrolment
  popped a separate window). Step list is `app.setup_steps(report)` (GTK-free, unit-tested); the
  emitter step only appears with an IR camera.

### Accuracy benchmarks (`ward benchmark …`)
- `ward/lfw.py` (impostor/genuine FMR-FNMR, EER, AUC on LFW — recogniser), `ward/celeba_spoof.py`
  (APCER/BPCER/ACER on CelebA-Spoof — anti-spoof CNN, per-attack-type breakdown), `ward/ir_pad.py`
  (cross-spectrum PAD on paired colour+IR, CASIA-SURF/WMCA), `ward/redteam.py` (digital attacks on
  your own frames: recognition robustness + whether the RGB CNN alone is fooled). Wired as the
  `benchmark {lfw,spoof,ir,redteam}` command group (forwards to each module's argparse). Datasets are
  research-only and never bundled; tests use mocks (no dataset, no camera).
- Measured finding: the RGB anti-spoof CNN does not flag *digitally* re-encoded replay/print (p_real
  stays ~1.0) — it catches *physical* capture artifacts; replays are stopped by the IR cross-spectrum
  voter (a screen emits no IR). Documented in each harness's scope notes.

Enrol once in normal light, unlock in any light; one coherent enrolment window; safer PAM; other distros.

### Portability matrix (rootless podman)
- `tests/containers/run.sh [fedora arch tumbleweed ubuntu2204 debian12]` (not part of `unittest discover`): installs the `ward/distro.py` packages, runs the suite, `ward doctor`, `ward --help`, builds `pam_ward.so` with stage.sh's flags and, on Fedora, the RPM. All five pass (Python 3.10–3.14, OpenCV 4.5.4–5.0); uses `--network=host` when neither slirp4netns nor pasta is installed.
- **YuNet on OpenCV ≥ 4.8 (Fedora, Arch, Tumbleweed):** the bundled 2022 graph fails in `forward()` there, so every frame errored and, without dlib, no face was ever found. The 2023mar graph is now bundled too (Apache-2.0, sha256 pinned), picked by OpenCV version, with a one-time retry on the other graph. Measured 40/40 detections on recorded day IR/RGB and dark IR frames on 4.5.4, 4.6, 4.13 and 5.0.
- **No dlib / no dlib models:** `Models()` no longer raises at construction and `preload()` tolerates missing pieces; dark/no-face outcomes come out as such and the first embedding raises the clear error (ward-auth still fails open). The suite passes without dlib.
- `distro.py` corrected from measurement: python3-dlib is not in Debian/Ubuntu/Fedora (Tumbleweed has it), GTK needs pycairo (`python3-gi-cairo`, `python3-gobject-cairo`, `python-cairo`), Debian needs `libc6-dev` beside gcc; numpy added. Doctor's GTK check imports cairo and its gcc line flags missing libc headers.
- RPM spec: `BuildRequires: python3-rpm-macros` (`%py_byte_compile` was undefined on a clean Fedora). Keyring test: the ignored-SIGCHLD case no longer goes through pam_exec, which itself fails that way on Linux-PAM < 1.5.3.
- Doctor no longer blames a "shadowing pyenv/conda Python" when `/usr/bin/python3` itself simply lacks dlib (the case on every distro but Tumbleweed): a warning plus the distro hint instead of a failure.

### Distro packaging
- `packaging/build-deb.sh` builds a .deb offline with `dpkg-deb` (Depends python3, python3-opencv, python3-numpy; Recommends dlib, GTK 4/libadwaita, polkit); `packaging/ward.spec` (RPM) and `packaging/PKGBUILD` (Arch) mirror it. All install under `/usr`, compile `pam_ward.so` at build time, enable the resident engine on first install and never edit PAM; .deb/.rpm removal is refused while `/etc/pam.d` still references ward.
- `packaging/stage.sh` is the one file layout shared by `install.sh` and the packages (launchers, PAM module, desktop/polkit/icons/unit with the prefix substituted).
- `ward/paths.py`: the PAM line, the app's pkexec launcher and the daemon status follow the install prefix (`/usr` for a package, `/usr/local` from source) instead of hard-coding `/usr/local`.
- `ward pam enable` now rewrites a pam_exec line that points at the other prefix (from-source ↔ package switch) instead of keeping a path to a missing `ward-auth` (review fix).

### Code layout (no behaviour change)

- `ward/cli.py` (1538 lines) is now the package `ward/cli/` split by command group (`common`, `doctor`, `enroll`, `auth`, `manage`, `setup`); `cli/__init__.py` keeps `main`, the argparse surface (every `--help` output byte-identical) and re-exports every former attribute. `python3 -m ward.cli` works too.
- `ward/app.py`: the window classes left the `main()` closure for module-level code in `ward/app_window.py`; `ward.app` still imports without GTK.

### Anti-spoof CNN voter (active)
- **MiniFASNetV2 bundled** (`ward/models/minifasnet_v2.onnx`, Apache-2.0, 1.7 MB, sha256 pinned and checked at load, licence in `models/LICENSE-Apache-2.0.txt`): a second independent liveness PASS in daylight. Reference preprocessing (box ×2.7, shifted back inside the frame at an edge rather than clipped — review fix, as in the reference `_get_new_box`; 80×80, BGR, raw). Measured on recorded daylight RGB: p_real min 0.994 (80/80 PASS).
- Conservative because a FAIL is sticky: PASS at median p_real ≥ 0.90; FAIL only when ≥ 2 RGB frames all score ≤ 0.02; else ABSTAIN. Grey/IR or dark frames, tiny faces and a broken model abstain.
- `ward antispoof status|on|off|test DIR`; doctor/health item (fix: turn on / reinstall), setup step 3, app Advanced row.

### Resident engine hardening
- **systemd sandbox** (`data/ward.service`): no capabilities at all (`CapabilityBoundingSet=`), `DevicePolicy=closed` + `char-video4linux rw` only, `ProtectSystem=strict` with `/etc/ward` + `/var/log` writable, `PrivateNetwork`, `RestrictAddressFamilies=AF_UNIX`, kernel/cgroup/clock/hostname protection, `RestrictNamespaces`, `LockPersonality`, `MemoryDenyWriteExecute` (numpy, OpenCV YuNet/dnn and dlib verified working under W^X), `@system-service` syscall filter, `MemoryHigh=768M`/`MemoryMax=1G` (512M would OOM-kill an ArcFace r50 reload; the stuck-attempt clock starts after a model reload). `systemd-analyze security` exposure 8.7 → 0.9.
- **Watchdog:** `Type=notify` + `WatchdogSec=30`; a stdlib `sd_notify` (no libsystemd) sends READY=1 once the models are warm and WATCHDOG=1 from a thread that stops pinging while an attempt is wedged past its deadline, so systemd restarts a stuck daemon even with no new request. No-op without `$NOTIFY_SOCKET`. install.sh reports a daemon that fails to start (unlock still falls back in-process).
- Memory measured: ~195 MB RSS warm, flat at ~203 MB over 200 replayed attempts (no growth, no thread/fd leak).

### Security audit
- **PAM helper environment (critical):** `pam_ward.so` now `clearenv()`s both root children (the ward-auth helper and the systemd-creds unseal) and sets only PATH, LANG and PAM_*; through setuid sudo / the polkit agent the inherited environment was the unprivileged caller's (PYTHONHOME, HOME → user site-packages = root code before the password). Both launchers run `python3 -I` with the package path set inside, ignoring every PYTHON* variable and the user site (`ward` no longer appends the caller's PYTHONPATH).
- **Fail open in the PAM module:** the unseal abort kills and reaps with a bound (a decrypt wedged in the TPM no longer holds back the password module); an unreaped or buffer-filling unseal is never read as a good secret; SIGCHLD is defaulted around the helper (pam_exec-style) and a give-up kills the whole group.
- **Resident engine:** a queued request waits ≤ 1 s for the cameras then answers `busy` (no phantom attempts for clients that left, no handler pile-up); an attempt far past its hard timeout makes the daemon exit for a systemd restart; writes time out; the user name is validated before the cameras. The client falls back to the in-process engine on any daemon error before the attempt starts.
- **Liveness:** a FAIL from cross-spectrum, shadow or the CNN is sticky — the attempt ends as `spoof:*` (counted by the lockout) instead of waiting for a frame that slips through; motion stays soft. The lockout reads a 1 MB time-filtered tail instead of 400 shared lines. Online learning needs a cross/shadow/CNN PASS (never motion alone) and `learn_max_dist` is clamped to gate − 0.10.
- **Privileges:** the app never runs a user-writable checkout as root through pkexec (installed launcher, or opt in with `WARD_DEV_PKEXEC=1`); the polkit action is `auth_admin` (not remembered — another process of the session could reuse a kept grant for any subcommand).
- **Robustness:** a late camera open after `close()` or a failed attempt start (open timeout, model load error) is released by a non-blocking cancel; the log readers survive invalid UTF-8; the People page ignores an unexpected `models --json` reply.

### Cleanup
- Removed dead code (unused pose/sfm helpers, howdy `set_many`/`pam_enabled`, `ambient.is_dark`,
  `appui.cue_angle`, unused constants and an import-time gamma LUT in gui).
- App: turning face unlock off from the Overview switch now confirms (the duplicate Advanced row
  is gone); "Forget learned models" acts on that person only (`models --forget-learned --identity`)
  and confirms; dialogs name people by display name; keyring shows only the action that applies;
  policy dropdowns use words ("Same as overall", "Password only"); attempt distances and votes moved
  to a tooltip; failure reasons show a tip instead of a code; one Lab entry; plain subtitles
  instead of CLI jargon; suffix buttons carry an accessible label and rows activate them; config
  is read off the GTK thread. "Register" is the user-facing word in the app and CLI messages.
- Size/speed: `urllib`/`tempfile` imported only by the emitter download; install.sh byte-compiles
  the installed package (no compile on the first PAM attempt) and builds `pam_ward.so` with
  `-Os -s` + section GC (21 KB → 19 KB, `pam_sm_*` still exported).

### Faster start (LEDs on ~2 s sooner)
- The ambient-light read (≈2 s on a sleeping sensor hub) no longer blocks the camera open: IR opens
  at once, the light answer only decides RGB (no answer in 2.5 s → RGB opens, as before).
- IR opens first and alone (the module's driver serialises opens; a racing RGB delayed IR ~0.4 s),
  and the dlib models load only once IR streams (their load held the GIL and stalled the open).
  Log `ph=` gains `ir:` = ms until the IR stream is up.
- Recognition starts on IR as soon as it streams; RGB joins on a later frame once open (and a
  failed RGB open no longer fails the attempt — IR carries it).

### Resident engine (unlock ~1 s sooner)
- `ward.service` (ward/daemon.py) keeps Python, OpenCV, dlib and the models loaded and warmed
  (first YuNet inference done at start). `ward-auth` is now a stdlib-only client
  (ward/client.py, ~30 ms to start) that asks it over a root-only socket and relays feedback; with
  no daemon it runs the in-process engine as before. On by default from install.sh;
  `ward daemon status|enable|disable`, a doctor item and a Settings switch ("Keep face unlock ready").

### Smoother unlock
- The native PAM module waits for the keyring decrypt at most 1 s after the face is accepted
  (was up to 5 s from the start): a slow or failing TPM unseal no longer stalls an unlock.
- doctor/app warn when the keyring password is TPM-sealed on an encrypted disk and offer to
  re-seal with the instant host key; every attempt now logs its caller (`via gdm-password`, …).

### Manager app (`ward app`)
- Runs as the logged-in user; every change goes through `pkexec` (polkit `org.ward.app`,
  remembered for a few minutes) — no GTK as root. The launcher no longer wraps the app in pkexec.
- Pages: Overview (on/off switch, reliability verdict, test unlock, things to fix), People (each
  identity with its cameras, conditions, last unlock; register, re-enrol, add/remove a condition,
  remove a person or your own models — destructive steps confirm first; names are validated),
  Reliability (last 50 attempts by light, service and person, failure reasons in words, next steps
  with a one-click action), Settings (policy and per-service dropdowns, behaviour switches,
  keyring), Advanced (setup steps, recogniser, lab, doctor, turn off everywhere).
- One window: registering, adding a condition and calibrating run INSIDE the manager — the
  privileged `ward enroll|calibrate --stream-ui` sends its window state as JSON lines (frame as
  JPEG) and takes the buttons back on stdin (`display.StreamDisplay`); messages go to the console.
- `ward models --json` (people on this login, for the app), `--remove-condition C --identity N`;
  commands run through pkexec resolve the real user from `PKEXEC_UID`. `ward/manage.py` holds the
  app's data layer (tested without GTK).

### Enrolment window, second pass
- Headless test harness for the whole window (`tests/enroll_harness.py`): virtual clock, scripted
  user, fake camera/sampler — every pass, key, timeout and failure is a unit test.
- Honest outcomes: "Done" only when at least half the poses produced a model; a lost camera, a
  crashed worker or a thin sweep ends with "Nothing saved" and the reason, and nothing is written.
- Guidance: the arrow points from the current pose to the target (corrects overshoot and drift),
  "Skip pass" button, current-pose dot, "Look up" label, ring halo, glyphs kept out of the chip,
  "Come a little closer" / "Camera not responding" pills; the pass clock runs only while a usable
  face is in view; the glasses sweep waits for Start; up/down no longer accept a level head.
- Models: 6 frames per pose spread over the pass; no synthetic lighting variants (4× sample
  rate); a second face leaning in is dropped; worker crashes are survived once.
- The whitened acceptance path is **off by default** (`recognition.whitened = false`): measured
  never to fire (live 28–37 vs threshold ~15) and it rescued no night frame. Opt-in remains.

### Night unlock (root cause found)
- On a Windows-Hello module (RGB + IR on one USB device), **opening the RGB camera in a dark room
  kills the IR stream**: flat frames, LED off, and closing RGB does not revive it. Every night
  no-match in the log had both cameras open. Now the laptop's ambient light sensor picks IR only
  below 5 lux (`engine/ambient.py`), and a watchdog drops RGB and reopens IR if the IR stream
  goes flat while RGB is dark too. Measured: IR-only dark frames sit 0.31 from daylight-enrolled
  models — no separate night enrolment needed. Attempts log `ir-only (dark)`.

### Enrolment
- Frames count for a pose only within 12° of its target; the last third in time is held out for
  the gate; dark frames enrol nothing; each camera ranked by its own quality; a pose completes on
  usable samples (not camera frames), the light pass stays open 4 s, in-flight samples are kept.
- The window path asks nothing in the terminal; IR↔RGB alignment happens during the intro; the
  done card lists missed poses and closes itself; closing it keeps the enrolment; an empty sweep
  is never saved. Launched without a terminal or display, enrol fails clearly instead of
  answering its own prompts.
- **Glasses in the same window**: "I also wear glasses" on the done card runs a short sweep tagged
  `condition=glasses`; the calibrated gate is untouched.

### Engine
- Online learning measures novelty against enrolled models only (no chaining), needs ≥ 2 frames,
  caps learned models per camera; whitening refits move the threshold ±20 % and keep the
  session floor.
- Early reject on the median of the last frames (the old all-frames rule never fired); per-phase
  timings `ph=models,cams,face` in every log line.

### Fail-open and portability
- `pam_ward.so` enforces its timeout with `poll()` and kills the helper's process group (a silent
  hung helper used to block the login); `ward-auth` has a kernel `SIGALRM` backstop.
- PAM: `common-auth` or `system-auth`, symlink-preserving atomic writes, authselect-managed stacks
  refused with instructions. `install.sh`: distro-aware hints (apt/dnf/pacman/zypper via
  `ward/distro.py`), uninstall checks every PAM file, SELinux relabel.
- libadwaita < 1.3 fallbacks, X11 under sudo (XAUTHORITY), any Wayland socket, YuNet → HOG
  fallback, `WARD_DLIB_DIR` and more model paths, 16-bit IR frames, libcrypt on minimal/musl.

## 0.3.0 — 2026-09-09

The "it just opens, and it's yours" release: one guided setup, honest thresholds, a second
liveness voter, keyring unlock, and a compatibility matrix so it runs on other machines.

### The app
- `ward app`: one GTK 4 / libadwaita window — Status with a Fix button per check, Setup (seven steps), Faces (people and conditions), Attempts, Lab, Settings. A driver over the CLI: every button runs the matching command and shows its output; `pkexec` launcher entry; read-only without root.

### Setup and enrolment
- `ward enroll` is ONE guided window that enrols **and** calibrates in a single sweep: a ring
  frames your face, an arrow points the way, the ring fills as you hold each pose. The gate is
  derived from held-out frames of the same sweep (real fresh-frame distances), so it is honest
  and no longer capped by transition frames. `--classic` keeps the old free-move map.
- Named **identities**: several people can be registered on one login (`enroll --identity "Alice"`),
  and **conditions** (glasses, headset, night) are added with a short sweep (`enroll --add glasses`).
- `ward calibrate` re-derives the gate and the whitening threshold on demand; the whitening
  threshold then follows your real unlocks within bounds (rolling refresh).
- The IR emitter is found by measurement in any lighting (`emitter probe`), its switch speed
  benchmarked (`emitter toggle-bench`), and it is turned on before the cameras open.

### Unlock
- Native PAM module `pam_ward.so` (built with plain gcc, no -dev headers): forwards the
  helper's messages to GDM/SDDM/KDE/polkit, and hands PAM a **sealed keyring credential** so
  GNOME Keyring / KWallet unlock after a face login (`ward keyring enable`). Host-key sealing
  on encrypted disks (instant), TPM2 optional; the decrypt runs in parallel with recognition.
- Feedback on every surface: PAM info lines, a terminal spinner for sudo, transient notifications.
- Faster: cameras open in parallel with model loading, no probes on the auth path, early reject
  of strangers, online learning that learns (per-frame samples, sane novelty).
- Shadow-test liveness voter active once the emitter is benchmarked; motion voter thresholds are
  resolution-independent; honest `liveness` failure reason with per-camera light states.

### Engine
- Pluggable recogniser: dlib (default) or **ArcFace** via OpenCV DNN (`ward recogniser install`);
  dlib is optional on the ArcFace + YuNet path.
- Replay harness: `lab --record-frames`, `auth --replay` — the whole pipeline in CI without hardware.

### Compatibility
- Python 3.10 (TOML fallback) to 3.13 (crypt via libcrypt); OpenCV 4.6+; profiles A (IR+RGB),
  B (IR only), C (RGB only) degrade honestly; other frame sizes; no TPM / no FDE / no gcc /
  no libadwaita all fall back with a clear message. `tests/test_compat.py` is the matrix.

### Security policy
- `ward tune policy convenience|balanced|strict` presets; spoof lockout after repeated
  liveness FAILs (password always available); per-service overrides.

## 0.2.0 — 2026-08-31
- Own engine replacing Howdy: dual-spectrum recognition, multi-frame fusion, liveness voters,
  free-move enrolment with a personal 3D face model, whitening, the lab bench.
