{
  description = "vibekey: driver for the Ulanzi Vibe Key AU05 (USB dongle or Bluetooth). Standard library only.";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAll = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      # Adds python3Packages.vibekey (the library, for python3.withPackages) and vibekey (the command),
      # built with the consumer's own python.
      overlay = final: prev: {
        pythonPackagesExtensions = prev.pythonPackagesExtensions ++ [
          (pyFinal: _: { vibekey = pyFinal.callPackage ./nix/package.nix { }; })
        ];
        vibekey = final.python3Packages.toPythonApplication final.python3Packages.vibekey;
      };
    in
    {
      overlays.default = overlay;

      packages = forAll (pkgs:
        let p = pkgs.extend overlay;
        in { vibekey = p.vibekey; default = p.vibekey; });

      checks = forAll (pkgs: { vibekey = (pkgs.extend overlay).python3Packages.vibekey; });

      devShells = forAll (pkgs: {
        default = pkgs.mkShell { packages = [ pkgs.python3 pkgs.ruff ]; };
      });

      nixosModules.default = import ./nix/module.nix self;
    };
}
