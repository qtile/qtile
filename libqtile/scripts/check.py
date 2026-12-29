import shutil
import subprocess
import sys
import tempfile
import traceback
import uuid
from os import environ, path

from libqtile import confreader
from libqtile.utils import get_cache_dir, get_config_file
from libqtile.widget.import_error import ImportErrorWidget


class CheckError(Exception):
    pass


def type_check_config_vars(tempdir, config_name):
    # Write a .pyi file to tempdir. Leave out what the config doesn't define:
    # it comes from the default config, but stubtest would call it missing.
    defined = vars(sys.modules[config_name])
    with open(path.join(tempdir, config_name + ".pyi"), "w") as f:
        f.write(confreader.config_pyi_header)
        for name, type_ in confreader.Config.__annotations__.items():
            if name in defined:
                f.write(f"{name}: {type_}\n")
        # stubtest can only check modules that mypy has just analyzed, not
        # those that it took from its cache, so make sure this one is new
        f.write(f"# {uuid.uuid4()}\n")

    # By default stubtest analyzes all of libqtile and its dependencies anew
    mypy_config = path.join(tempdir, "stubtest.ini")
    with open(mypy_config, "w") as f:
        cache_dir = path.join(get_cache_dir(), "stubtest")
        f.write(f"[mypy]\nincremental = True\ncache_dir = {cache_dir}\n")

    # need to tell python to look in pwd for modules
    newenv = environ.copy()
    newenv["PYTHONPATH"] = newenv.get("PYTHONPATH", "") + ":"

    p = subprocess.run(
        [
            "stubtest",
            # ignore variables that the user creates in their config that
            # aren't in our default config list
            "--ignore-missing-stub",
            "--mypy-config-file",
            mypy_config,
            config_name,
        ],
        cwd=tempdir,
        env=newenv,
    )
    if p.returncode != 0:
        raise CheckError()


def type_check_config_args(config_file):
    newenv = environ.copy()
    try:
        subprocess.check_call(["mypy", config_file], env=newenv)
        print("Config file type checking succeeded!")
    except subprocess.CalledProcessError as e:
        print(f"Config file type checking failed: {e}")
        raise CheckError()


def check_deps() -> None:
    ok = True

    for dep in ["mypy", "stubtest"]:
        if shutil.which(dep) is None:
            print(f"{dep} was not found in PATH. Please install it, add to PATH and try again.")
            ok = False

    if not ok:
        raise CheckError()


def check_config(args):
    args.configfile = path.abspath(args.configfile)
    print(f"Checking Qtile config at: {args.configfile}")
    print("Checking if config is valid python...")

    try:
        # can we load the config?
        config = confreader.Config(args.configfile)
        config.load()
        config.validate()
    except Exception:
        print(traceback.format_exc())
        sys.exit("Errors found in config. Exiting check.")

    print("Checking widget dependencies...")
    widgets = []
    for screen in config.screens:
        for bar_name in ("top", "bottom", "left", "right"):
            bar = getattr(screen, bar_name, None)
            if bar and hasattr(bar, "widgets"):
                widgets.extend(bar.widgets)

    errors = {
        w.widget_class: w.missing_dependencies
        for w in widgets
        if isinstance(w, ImportErrorWidget)
    }

    if errors:
        print("The following widgets have import errors:")
    for widget, deps in errors.items():
        print(f" {widget}: {', '.join(deps)}")

    try:
        check_deps()
    except CheckError:
        print("Missing dependencies. Skipping type checking.")
    else:
        # need to do all the checking in a tempdir because we need to write stuff
        # for stubtest
        print("Type checking config file...")
        valid = True
        with tempfile.TemporaryDirectory() as tempdir:
            shutil.copytree(
                path.dirname(args.configfile),
                tempdir,
                dirs_exist_ok=True,
                symlinks=True,
                ignore=shutil.ignore_patterns(
                    ".git",
                    ".venv",
                    ".venv*",
                    "__pycache__",
                    ".mypy_cache",
                    ".ruff_cache",
                    "test",
                    "docs",
                    "nix",
                    "stubs",
                ),
            )
            tmp_path = path.join(tempdir, path.basename(args.configfile))

            # are the top level config variables the right type?
            module_name = path.splitext(path.basename(args.configfile))[0]
            try:
                type_check_config_vars(tempdir, module_name)
            except CheckError:
                valid = False

            # are arguments passed to qtile APIs correct?
            try:
                type_check_config_args(tmp_path)
            except CheckError:
                valid = False

        if valid:
            print("Your config can be loaded by Qtile.")
        else:
            sys.exit(
                "Your config is valid python but has type checking errors. This may result in unexpected behaviour."
            )


def add_subcommand(subparsers, parents):
    parser = subparsers.add_parser(
        "check", parents=parents, help="Check a configuration file for errors."
    )
    parser.add_argument(
        "-c",
        "--config",
        action="store",
        default=get_config_file(),
        dest="configfile",
        help="Use the specified configuration file.",
    )
    parser.set_defaults(func=check_config)
