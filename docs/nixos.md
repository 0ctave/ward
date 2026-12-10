# ward on NixOS

ward ships a Nix flake with a package and a NixOS module, so NixOS users get
`services.ward.enable = true;` instead of hand-rolling a derivation.

It stays true to ward's design: **distro-Python, zero pip** (golden rule 1). The package builds a
`python3.withPackages` env from nixpkgs (opencv, dlib, numpy, PyGObject) — no venv, no pip — and
wraps the two root launchers to use it. PAM is wired **declaratively** through NixOS options, never
with the imperative `ward pam enable` (which NixOS would overwrite on the next rebuild).

## Quick start (flakes)

```nix
{
  inputs.ward.url = "github:0ctave/ward";       # or a pinned tag, e.g. github:0ctave/ward/v0.13.0

  outputs = { nixpkgs, ward, ... }: {
    nixosConfigurations.myhost = nixpkgs.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [
        ward.nixosModules.ward
        {
          services.ward.enable = true;          # installs ward + the resident engine
          # services.ward.pam.services = [ "sudo" ];   # wire PAM AFTER you enroll (see below)
        }
      ];
    };
  };
}
```

Importing `ward.nixosModules.ward` also adds the package overlay, so `pkgs.ward` is available.

## First run

`services.ward.enable = true` installs ward and runs the engine, but **touches no login path**.
That is deliberate — enroll a face before you wire PAM:

```sh
ward doctor          # check the camera, emitter, models
sudo ward enroll     # a GTK window: move your head to fill the ellipse
```

Then opt services into face auth and rebuild:

```nix
services.ward.pam.services = [ "sudo" "login" ];
```

## Options

| Option | Default | What it does |
| --- | --- | --- |
| `services.ward.enable` | `false` | Install ward; run the resident engine. |
| `services.ward.package` | `pkgs.ward` | The package to use. |
| `services.ward.enableDaemon` | `true` | Keep the models warm (`ward.service`). Off = unlock still works in-process, just ~1 s slower. |
| `services.ward.pam.services` | `[ ]` | PAM services (by their `/etc/pam.d` name) to wire face auth into. Opt-in. |
| `services.ward.pam.enableKeyringIntegration` | `true` | For a wired service that has `enableGnomeKeyring`, let a face login unlock the GNOME keyring. |
| `services.ward.recordDir` | `null` | If set, a root-only dir the attempt recorder may write to (face frames). |

### Which PAM services?

- `"sudo"`, `"su"`, `"polkit-1"` — elevation prompts. Face OK → in; anything else → password.
- `"login"` — the console login, **and** GDM and the GNOME lock screen, which include it.
- `"greetd"` — if you use greetd.

Every ward PAM line is **fail-open**: a dark camera, no match, a spoof, a timeout, a missing helper
or a stopped daemon all fall through to the password. ward never uses `required`/`requisite`, so
listing a service cannot lock you out.

### Keyring-aware logins

If a service has `security.pam.services.<name>.enableGnomeKeyring = true` (GDM/login on a GNOME
setup), a plain `sufficient` face line would end the auth stack before `pam_gnome_keyring` runs, and
the login keyring would stay locked after a face login. With `pam.enableKeyringIntegration = true`
(the default) ward instead uses a success-jump (`[success=ok default=2]`) so `pam_gnome_keyring`
receives the password ward unsealed (via `systemd-creds`) and unlocks the keyring. To use it,
enable the on-disk credential once with `sudo ward keyring enable`.

## Migrating Magnolia off its hand-rolled pin

Magnolia currently pins `ward-src` as a flake input and calls its own `nixos/pkgs/ward.nix` +
`nixos/modules/ward.nix`. To switch to the upstream module:

1. In `flake.nix`, replace the `ward-src` input with the ward flake:

   ```nix
   # was: ward-src = { url = "github:0ctave/ward/<rev>"; flake = false; };
   inputs.ward.url = "github:0ctave/ward";     # or a pinned tag/rev
   ```

   Thread `ward` into `specialArgs`/`modules` the way `ward-src` was threaded.

2. In the host config, drop `nixos/pkgs/ward.nix` and `nixos/modules/ward.nix` and import the
   upstream module instead:

   ```nix
   imports = [ ward.nixosModules.ward ];
   services.ward.enable = true;
   services.ward.pam.services = [ "login" "sudo" "polkit-1" "su" "systemd-run0" ];
   ```

   This reproduces the old `magnolia.ward.faceUnlock = true` wiring: the same services, the same
   order (11500, before `pam_unix`), and the same keyring hand-over on `login`.

3. For the AVX dlib build Magnolia relied on, nothing changes — the package builds dlib with AVX on
   x86-64 by default (override with `services.ward.package = pkgs.ward.override { avxSupport = false; };`).

## Notes and limits

- **Runtime config is not declarative.** The recogniser (`ward recogniser use`), the security policy
  (`ward tune policy …`) and all measured calibration gates live in `/etc/ward`, which ward itself
  owns and rewrites (the model store records its recogniser and refuses a mismatch). The module does
  not generate that file — set those with the `ward` CLI after enrollment.
- The module keeps the unit's systemd sandbox hardening intact (`systemd-analyze security` ≈ 0.9).
- Camera access for `ward doctor` / the app preview needs the running user in the `video` group:
  `users.users.<you>.extraGroups = [ "video" ];`.
