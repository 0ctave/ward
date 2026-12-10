# ward — Linux face unlock — as a Nix package.
#
# Distro-Python / zero-pip by design (see CLAUDE.md golden rule 1): ward runs under the system
# python3 with its C-extension modules (opencv, dlib, PyGObject) — never a venv, never pip. This
# derivation mirrors that: it builds a `python3.withPackages` env from nixpkgs and wraps the two
# root launchers to use it. It is a straight generalisation of octave's known-good Magnolia
# derivation (nixos/pkgs/ward.nix).
#
# The resulting store path reproduces the exact file layout packaging/stage.sh installs, with the
# install prefix pointing at $out instead of /usr(/local):
#   $out/lib/ward/ward/…                 the Python package
#   $out/bin/ward, $out/bin/ward-auth    the two root launchers (python3 -I, no PYTHON* leakage)
#   $out/lib/security/pam_ward.so        the native PAM module (keyring unlock + message relay)
#   $out/share/{applications,icons,polkit-1/actions}/…
#   $out/lib/systemd/system/ward.service
{ lib, stdenv, src, python3, pam, gtk4, libadwaita, gobject-introspection, wrapGAppsHook4
, makeWrapper, dlib, fetchurl, bzip2, runCommand
, avxSupport ? stdenv.hostPlatform.isx86_64   # build dlib with AVX (several × faster recogniser)
}:
let
  # Track ward/__init__.py so the package version never drifts from the source of truth.
  version =
    let
      line = lib.findFirst (l: lib.hasPrefix "__version__" l) null
        (lib.splitString "\n" (builtins.readFile (src + "/ward/__init__.py")));
      m = if line == null then null else builtins.match ".*\"([^\"]+)\".*" line;
    in if m == null then "0.0.0" else builtins.head m;

  # nixpkgs' default dlib leaves AVX out, which makes the ResNet embedding several times slower.
  # Built from source here (the binary cache only has the plain build). Opt out with avxSupport=false.
  dlibTuned = if avxSupport then dlib.override { avxSupport = true; } else dlib;
  py = python3.withPackages (p: [ p.opencv4 p.numpy p.pygobject3 (p.dlib.override { dlib = dlibTuned; }) ]);

  # dlib's models, from its own repository at a fixed commit (the first three are the ones nixpkgs
  # pins for Howdy). Needed because nixpkgs has no `dlib-models` package.
  dlibModels = runCommand "ward-dlib-models" { nativeBuildInputs = [ bzip2 ]; }
    (lib.concatStrings (lib.mapAttrsToList (n: hash: ''
      mkdir -p $out; bzip2 -dc ${fetchurl {
        url = "https://github.com/davisking/dlib-models/raw/daf943f7819a3dda8aec4276754ef918dc26491f/${n}.dat.bz2";
        inherit hash;
      }} > $out/${n}.dat
    '') {
      dlib_face_recognition_resnet_model_v1 = "sha256-q7H2EEHkNEZYVc6Bwr1UboMNKLy+2NJ/++W7QIsRVTo=";
      mmod_human_face_detector = "sha256-256eQPCSwRjV6z5kOTWyFoOBcHk1WVFVQcVqK1DZ/IQ=";
      shape_predictor_5_face_landmarks = "sha256-bnh7vr9cnv23k/bNHwIyMMRBMwZgXyTymfEoaflapHI=";
      shape_predictor_68_face_landmarks = "sha256-fWY3uPNN2wwTY+CaRiiss0MUAZ7DVm/Wa4DATdppgPU=";
    }));
in
stdenv.mkDerivation {
  pname = "ward";
  inherit version src;

  nativeBuildInputs = [ gobject-introspection wrapGAppsHook4 makeWrapper ];
  buildInputs = [ pam gtk4 libadwaita ];
  # We wrap only `ward` (the GTK app) ourselves in postFixup; ward-auth is GTK-free.
  dontWrapGApps = true;

  postPatch = ''
    # ward resolves its launchers / PAM module / unit relative to its install prefix (ward/paths.py).
    # On NixOS there is no /usr(/local); pin the prefix to this store path so every emitted path
    # (PAM line, polkit exec, desktop Exec) points back into the store.
    substituteInPlace ward/paths.py --replace-fail 'PREFIX = prefix()' "PREFIX = '$out'"
  '';

  buildPhase = ''
    runHook preBuild
    # Native PAM module. Mirrors packaging/stage.sh's compile (which install.sh / the distro
    # packages run with the distro gcc); here $CC is the stdenv compiler.
    $CC -Os -s -fPIC -shared -ffunction-sections -fdata-sections -Wl,--gc-sections -Wl,--as-needed \
      -o pam_ward.so data/pam_ward.c -lpam
    runHook postBuild
  '';

  installPhase = ''
    runHook preInstall
    mkdir -p $out/lib/ward $out/bin $out/lib/security $out/share/applications \
             $out/share/icons/hicolor/scalable/apps $out/share/icons/hicolor/symbolic/apps \
             $out/share/polkit-1/actions $out/lib/systemd/system

    # the Python package (strip bytecode caches, like stage.sh)
    cp -r ward $out/lib/ward/
    cp README.md $out/lib/ward/
    find $out/lib/ward -name __pycache__ -type d -prune -exec rm -rf {} +

    install -m644 pam_ward.so $out/lib/security/pam_ward.so

    # The two root launchers (run under sudo / pkexec / PAM). python3 -I ignores every PYTHON*
    # variable, the user's site-packages and the cwd, so nothing in the caller's environment can
    # inject code; the package path is set inside. WARD_DLIB_DIR points at the fetched dlib models.
    for x in ward:ward ward.client:ward-auth; do
      mod=''${x%%:*}; name=''${x##*:}
      cat > $out/bin/$name <<EOS
    #!${stdenv.shell}
    export WARD_DLIB_DIR=${dlibModels}
    exec ${py}/bin/python3 -I -c 'import runpy, sys; sys.path.insert(0, "$out/lib/ward"); sys.argv[0] = "$name"; runpy.run_module("$mod", run_name="__main__")' "\$@"
    EOS
      sed -i 's/^    //' $out/bin/$name
      chmod 755 $out/bin/$name
    done

    # desktop entry, polkit action, icons, unit — same files stage.sh installs, with the /usr/local
    # prefix rewritten to this store path (so polkit's exec.path and the .desktop Exec resolve).
    sub() { sed "s#/usr/local/#$out/#g" data/$1 > $2; }
    sub ward.desktop $out/share/applications/ward.desktop
    sub org.ward.policy $out/share/polkit-1/actions/org.ward.policy
    sub ward.svg $out/share/icons/hicolor/scalable/apps/ward.svg
    sub ward-symbolic.svg $out/share/icons/hicolor/symbolic/apps/ward-symbolic.svg
    sub ward.service $out/lib/systemd/system/ward.service
    runHook postInstall
  '';

  postFixup = ''
    # give the GTK app the GI typelib / GSettings schema env (GTK4 + libadwaita)
    wrapProgram $out/bin/ward "''${gappsWrapperArgs[@]}"
  '';

  passthru = { inherit py dlibModels; };

  meta = {
    description = "Reliable face unlock for Linux (IR + RGB recognition with liveness voters, fail-open PAM)";
    homepage = "https://github.com/0ctave/ward";
    license = lib.licenses.mit;
    platforms = lib.platforms.linux;
    mainProgram = "ward";
  };
}
