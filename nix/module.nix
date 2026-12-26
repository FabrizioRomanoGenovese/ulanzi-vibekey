self:
{ config, lib, pkgs, ... }:

let
  cfg = config.hardware.vibekey;
  wants = lib.optionalString (cfg.wantedUserUnits != [ ])
    (''TAG+="systemd", '' + lib.concatMapStrings (u: ''ENV{SYSTEMD_USER_WANTS}+="${u}", '') cfg.wantedUserUnits);
in
{
  options.hardware.vibekey = {
    enable = lib.mkEnableOption "the Ulanzi Vibe Key AU05 (USB dongle or Bluetooth): user access to its HID nodes";

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      defaultText = lib.literalExpression "vibekey.packages.\${system}.default";
      description = "The vibekey package (the `vibekey` command). It is added to the system packages.";
    };

    wantedUserUnits = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [ "my-vibekey.service" ];
      description = ''
        systemd user units that udev starts when the dongle is plugged in or the unit connects over
        Bluetooth. They are only wanted by the device, never bound to it: the dongle re-enumerates every
        few seconds while nobody holds its nodes open, so a unit that stops when the device goes away would
        be restarted in a loop. Run `vibekey.serve(..., exit_when_absent=N)` and let the unit exit by itself.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ cfg.package ];

    # uaccess gives whoever is logged in on the seat rw on the hidraw nodes (no group, no root). It only
    # works from a file that sorts before 73-seat-late.rules, hence 70- and services.udev.packages:
    # services.udev.extraRules becomes 99-local.rules, which is too late.
    # Over Bluetooth BlueZ makes a hidraw node 0005:FFF1:00DC.* (uhid, no USB attributes, hence KERNELS).
    # The vendor protocol itself runs on the unit's RFCOMM serial port, which needs no rule.
    services.udev.packages = [
      (pkgs.writeTextDir "lib/udev/rules.d/70-vibekey.rules" ''
        SUBSYSTEM=="hidraw", ATTRS{idVendor}=="fff1", ATTRS{idProduct}=="00dd", ${wants}TAG+="uaccess"
        SUBSYSTEM=="hidraw", KERNELS=="0005:FFF1:00DC.*", ${wants}TAG+="uaccess"
      '')
    ];
  };
}
