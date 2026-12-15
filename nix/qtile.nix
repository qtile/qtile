{
  pkgs,
  self,
}:
let
  inherit (pkgs) lib;

  build-config = import ./build-config.nix pkgs;

  local-version =
    with builtins;
    let
      flakever = self.shortRev or "dev";

      symver = lib.pipe (readFile ../CHANGELOG) [
        (split "\n")
        (filter (x: !isList x && lib.strings.hasPrefix "Qtile" x))
        (release: elemAt release 1) # the 0th element is the template
        (match "Qtile ([0-9.]+), released ([0-9-]+):")
        head
      ];
    in
    "${symver}+${flakever}.flake";

  qtile-override-func =
    qtile-prev:
    {
      name = "${qtile-prev.pname}-${local-version}";

      version = local-version;

      src = ./..; # use the source of the git repo

      propagatedBuildInputs =
        let
          py = pkgs.python3Packages.overrideScope (
            _: prev: {
              xcffib = prev.xcffib.overrideAttrs {
                version = "1.14.0";
                src = prev.fetchPypi {
                  pname = "xcffib";
                  version = "1.14.0";
                  hash = "sha256-GsMtBRp2kbKSLnlg8E5CF2JsGXQsO3ihLLeO2j5uqXc=";
                };
              };
            }
          );

          replaced = [
            py.xcffib
            py.cairocffi
          ];
          replacedNames = map (p: p.pname) replaced;
        in
        replaced
        ++ lib.filter (dep: !(lib.elem (dep.pname or "") replacedNames)) qtile-prev.propagatedBuildInputs;
    }
    // {
      env = build-config.resolved-env-vars;

      pypaBuildFlags = [ "--config-setting=backend=wayland" ] ++ build-config.resolved-config-settings;
    }
    // {
      # removes nixpkgs patching, as we handle it locally
      postPatch = "";

      patches = [ ];

      # the test suite is flaky when run in parallel
      dontUsePytestXdist = true;

      disabledTests = qtile-prev.disabledTests ++ [
        # dbus-launch fails in the build sandbox (no /var/lib/dbus/machine-id)
        "test_statusnotifier_item_without_introspection"
        "test_statusnotifier_item_without_signal_handlers"
      ];

      postInstall = ''
        install -Dm644 resources/qtile.desktop $out/share/xsessions/qtile.desktop
        install -Dm644 resources/qtile-wayland.desktop $out/share/wayland-sessions/qtile.desktop

        substituteInPlace $out/share/xsessions/qtile.desktop \
          --replace-fail '/usr/bin/qtile' ${placeholder "out"}/bin/qtile
      '';
    };
in
(pkgs.python3Packages.qtile.overrideAttrs qtile-override-func).override {
  wlroots = pkgs.wlroots_0_20;
}
