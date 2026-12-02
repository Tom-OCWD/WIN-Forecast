"""
Pack the WIN Forecast flow into a package Power Automate can import.

The flow is kept in this repo as the unzipped export (flows/win_forecast_flow/),
pretty-printed so every change shows up as a readable diff. Power Automate
imports a .zip, so this script zips that folder back up.

    python -I flows/pack_flow.py                      -> flows/WIN_Forecast.zip
    python -I flows/pack_flow.py C:\\Temp\\flow.zip     -> that path

To bring a newer export from Power Automate into the repo instead:

    python -I flows/pack_flow.py --unpack <exported.zip>

which replaces flows/win_forecast_flow/ with the export's contents.

Standard library only; any Python 3.9+ works.
"""

import argparse
import json
import os
import shutil
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
FLOW_FOLDER = os.path.join(HERE, "win_forecast_flow")
DEFAULT_ZIP = os.path.join(HERE, "WIN_Forecast.zip")


def json_files(folder):
    """Every .json file under folder, as paths relative to it, sorted."""
    found = []
    for root, _, names in os.walk(folder):
        for name in names:
            if name.endswith(".json"):
                found.append(os.path.relpath(os.path.join(root, name), folder))
    return sorted(found)


def pack(zip_path):
    """Zip the flow folder. Each file is checked as JSON and written compact,
    the way Power Automate exports it; zip paths use forward slashes."""
    files = json_files(FLOW_FOLDER)
    if not files:
        sys.exit(f"No flow files in {FLOW_FOLDER}")

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as package:
        for relative in files:
            with open(os.path.join(FLOW_FOLDER, relative), encoding="utf-8") as handle:
                data = json.load(handle)        # stops here if a file is broken
            package.writestr(relative.replace(os.sep, "/"),
                             json.dumps(data, separators=(",", ":"),
                                        ensure_ascii=False))
    print(f"Packed {len(files)} files into {zip_path}")
    print("Import it in Power Automate: My flows > Import > Import Package (Legacy).")


def unpack(zip_path):
    """Replace the flow folder with an exported package, pretty-printed."""
    with zipfile.ZipFile(zip_path) as package:
        names = [name for name in package.namelist() if name.endswith(".json")]
        if "manifest.json" not in names:
            sys.exit(f"{zip_path} doesn't look like a Power Automate export "
                     f"(no manifest.json)")
        if os.path.isdir(FLOW_FOLDER):
            shutil.rmtree(FLOW_FOLDER)
        for name in names:
            # Refuse paths that would land outside the flow folder.
            target = os.path.normpath(os.path.join(FLOW_FOLDER, name))
            if not target.startswith(FLOW_FOLDER + os.sep):
                sys.exit(f"Refusing unexpected path in package: {name}")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            data = json.loads(package.read(name).decode("utf-8-sig"))
            with open(target, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(data, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
    print(f"Unpacked {len(names)} files into {FLOW_FOLDER}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("zip", nargs="?", default=DEFAULT_ZIP,
                        help="package to write (or, with --unpack, to read)")
    parser.add_argument("--unpack", action="store_true",
                        help="bring an exported package into the repo")
    arguments = parser.parse_args()

    if arguments.unpack:
        if arguments.zip == DEFAULT_ZIP:
            sys.exit("Give the exported .zip to unpack.")
        unpack(arguments.zip)
    else:
        pack(arguments.zip)


if __name__ == "__main__":
    main()
