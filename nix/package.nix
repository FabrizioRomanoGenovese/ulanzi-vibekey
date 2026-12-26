{ lib, buildPythonPackage, setuptools, unittestCheckHook }:

buildPythonPackage {
  pname = "vibekey";
  version = "0.1.0";
  pyproject = true;
  src = lib.cleanSource ../.;

  build-system = [ setuptools ];

  nativeCheckInputs = [ unittestCheckHook ];
  unittestFlags = [ "-s" "tests" ];
  pythonImportsCheck = [ "vibekey" ];

  meta = {
    description = "Driver for the Ulanzi Vibe Key AU05 (USB dongle or Bluetooth): control events, LEDs, a service loop";
    license = lib.licenses.mit;
    platforms = lib.platforms.linux;
    mainProgram = "vibekey";
  };
}
