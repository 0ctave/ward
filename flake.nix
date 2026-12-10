{
  description = "ward — reliable face unlock for Linux (IR + RGB recognition, liveness voters, fail-open PAM)";

  # Only nixpkgs: ward is distro-Python / zero-pip, so there is nothing else to pin.
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f system);
    in
    {
      # pkgs.ward, available to NixOS configs that use this flake's overlay or module.
      overlays.default = final: _prev: {
        ward = final.callPackage ./nix/package.nix { src = self; };
      };

      packages = forAllSystems (system:
        let pkgs = import nixpkgs { inherit system; };
        in rec {
          ward = pkgs.callPackage ./nix/package.nix { src = self; };
          default = ward;
        });

      # NixOS module: services.ward.* (see nix/module.nix and docs/nixos.md).
      nixosModules.ward = { ... }: {
        imports = [ ./nix/module.nix ];
        nixpkgs.overlays = [ self.overlays.default ];
      };
      nixosModules.default = self.nixosModules.ward;

      formatter = forAllSystems (system: (import nixpkgs { inherit system; }).nixpkgs-fmt);
    };
}
