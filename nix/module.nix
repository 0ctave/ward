# NixOS module for ward (Linux face unlock).
#
#   services.ward.enable = true;                 # install + resident engine
#   services.ward.pam.services = [ "sudo" ];     # wire face auth into these PAM stacks (opt-in)
#
# Design notes specific to NixOS
# ------------------------------
# * PAM is declarative here. NixOS owns every /etc/pam.d/* file and rewrites it on each rebuild, so
#   the imperative `ward pam enable` (which edits those files directly) would be undone — and worse,
#   could leave a half-written stack. We therefore integrate through `security.pam.services.<name>`
#   instead, exactly as the upstream engine would write the line (ward/engine/pam.py).
# * Fail-open (golden rule 3): ward's line is never `required`/`requisite`. For plain services it is
#   `sufficient`; for a keyring login it is a success-jump (`[success=ok default=N]`). Either way a
#   ward failure falls straight through to the password prompt, and a missing helper/daemon is a
#   no-op — unlock still works in-process (the client falls back).
# * The package ships the systemd unit, polkit action, desktop entry and icons; `systemd.packages`
#   and `environment.systemPackages` make NixOS pick them up. We keep the unit's sandbox hardening.
{ config, lib, pkgs, ... }:
let
  cfg = config.services.ward;
  pamsvc = config.security.pam.services;

  # Insert ward just before pam_unix (11700), the same slot Howdy/fprintd use. Its keyring
  # companions take the next two slots; nothing else may land between them (asserted below).
  order = 11500;

  # The native pam_ward.so line. Its baked-in defaults (/usr/local/bin/ward-auth,
  # /usr/bin/systemd-creds) do not exist on NixOS, so we pin both at store paths:
  #   helper= the ward-auth launcher (runs the engine as root, relays its messages)
  #   creds=  systemd-creds, used to unseal the login password for the keyring hand-over
  module = {
    modulePath = "${cfg.package}/lib/security/pam_ward.so";
    args = [ "helper=${cfg.package}/bin/ward-auth" ]
      ++ lib.optional cfg.pam.enableKeyringIntegration "creds=${pkgs.systemd}/bin/systemd-creds";
  };

  # Plain services (sudo, su, polkit-1, …): face OK -> authenticated; anything else -> fall through
  # to pam_unix (the password) as usual.
  plain = {
    auth.ward = module // { inherit order; control = "sufficient"; };
  };

  # Keyring logins (login/GDM/greetd/lock screen with pam_gnome_keyring): a plain `sufficient` would
  # end the auth stack the instant the face is accepted, *before* pam_gnome_keyring runs — so the
  # keyring would never receive the password ward unsealed and would stay locked. Instead:
  #   face OK  -> run pam_gnome_keyring (it takes the token ward set), then pam_permit ends the stack
  #   face bad -> jump over both companions, down to the normal password prompt
  withKeyring = {
    auth.ward = module // { inherit order; control = "[success=ok default=2]"; };
    auth.ward-keyring = {
      order = order + 1;
      control = "optional";
      modulePath = "${pkgs.gnome-keyring}/lib/security/pam_gnome_keyring.so";
    };
    auth.ward-done = {
      order = order + 2;
      control = "sufficient";
      modulePath = "${pkgs.linux-pam}/lib/security/pam_permit.so";
    };
  };

  # A service wants the keyring dance when it has NixOS's gnome-keyring PAM integration enabled and
  # ward's keyring integration is on. Otherwise a plain sufficient line.
  wantsKeyring = svc:
    cfg.pam.enableKeyringIntegration && (pamsvc.${svc}.enableGnomeKeyring or false);

  rulesFor = svc: if wantsKeyring svc then withKeyring else plain;
in
{
  options.services.ward = {
    enable = lib.mkEnableOption "ward face unlock (installs ward and, unless disabled, the resident engine)";

    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.ward;
      defaultText = lib.literalExpression "pkgs.ward";
      description = "The ward package to use (e.g. from this flake's overlay).";
    };

    enableDaemon = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Run the resident engine (ward.service): keeps the dlib/ONNX models warm so an unlock skips
        ~1 s of start-up. Purely an optimisation — the PAM client falls back to an in-process engine
        if the daemon is down, so face unlock still works with this off.
      '';
    };

    recordDir = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      example = "/var/lib/ward/rec";
      description = ''
        If set, create this directory (root-only) and add it to the daemon's ReadWritePaths so the
        attempt recorder (`ward tune behaviour.record_dir=…`) can write there. Leave null unless you
        are recording frames for reliability work — the frames are face images.
      '';
    };

    pam = {
      services = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
        example = [ "sudo" "login" "polkit-1" ];
        description = ''
          PAM services to wire ward into, by their /etc/pam.d name. Opt-in and empty by default:
          enabling ward installs it and runs the engine, but changes no login path until you list a
          service here — the expected flow is to enroll a face first (`sudo ward enroll`), then add
          services. ward's line is always fail-open, so listing a service can never lock you out.

          Typical choices: "sudo", "su", "polkit-1", "login" (also covers GDM and the GNOME lock
          screen, which include it), "greetd". For a service that NixOS has set
          `enableGnomeKeyring = true` on, ward uses a keyring-aware jump so a face login still
          unlocks the GNOME keyring (see pam.enableKeyringIntegration).
        '';
      };

      enableKeyringIntegration = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = ''
          For a wired service that also has `security.pam.services.<name>.enableGnomeKeyring`, place
          ward with a success-jump that lets pam_gnome_keyring receive the password ward unsealed, so
          a face login unlocks the login keyring instead of leaving it locked. When off (or when the
          service has no gnome-keyring integration), ward uses a plain `sufficient` line.
        '';
      };
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ cfg.package ];
    # picks up $out/lib/systemd/system/ward.service, the polkit action, desktop entry and icons
    systemd.packages = [ cfg.package ];

    # The unit ships WantedBy=multi-user.target; honour enableDaemon by overriding wantedBy.
    systemd.services.ward.wantedBy = lib.mkForce (lib.optional cfg.enableDaemon "multi-user.target");

    # Optional attempt-recording directory (face frames). Only touched when recordDir is set.
    systemd.services.ward.serviceConfig.ReadWritePaths =
      lib.mkIf (cfg.recordDir != null) [ "-${cfg.recordDir}" ];
    systemd.tmpfiles.rules =
      lib.mkIf (cfg.recordDir != null) [ "d ${cfg.recordDir} 0700 root root -" ];

    # Declarative PAM — the NixOS-native integration (never `ward pam enable`).
    security.pam.services = lib.mkIf (cfg.pam.services != [ ])
      (lib.genAttrs cfg.pam.services (svc: { rules = rulesFor svc; }));

    # The keyring jump counts PAM lines (success=ok then its two companions): if any other auth rule
    # lands between ward and ward-done, the jump-of-2 would skip the wrong line. Refuse to build.
    assertions = lib.flatten (map (svc:
      lib.optional (wantsKeyring svc) {
        assertion = lib.all
          (r: !r.enable || r.order <= order || r.order > order + 2
            || lib.elem r.name [ "ward" "ward-keyring" "ward-done" ])
          (lib.attrValues pamsvc.${svc}.rules.auth);
        message = "services.ward: a PAM auth rule in '${svc}' sits between ward (order ${toString order}) "
          + "and its keyring hand-over (order ${toString (order + 2)}); move it out of that range.";
      }) cfg.pam.services);
  };
}
