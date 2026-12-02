"""
Pack the WIN Forecast flow into a package Power Automate can import.

The flow is kept in this repo as the unzipped export (flows/win_forecast_flow/),
pretty-printed so every change shows up as a readable diff. Power Automate
imports a .zip, so this script zips that folder back up.

    python -I flows/pack_flow.py                      -> flows/WIN_Forecast.zip
    python -I flows/pack_flow.py C:\\Temp\\flow.zip     -> that path
    python -I flows/pack_flow.py --dev                -> flows/WIN_Forecast_DEV.zip

--dev makes the test copy, "WIN Forecast (DEV)", from the same definition:
it reads the dev table (forecast/dev_table.json), emails only DEV_RECIPIENT,
puts [DEV] in front of every subject, and runs only when started by hand (a
manual trigger instead of the 1:30 PM schedule). Import it as a new flow;
it never replaces the production one. Never edit the dev copy in Power
Automate: change flows/win_forecast_flow/ and re-pack.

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
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
FLOW_FOLDER = os.path.join(HERE, "win_forecast_flow")
DEFAULT_ZIP = os.path.join(HERE, "WIN_Forecast.zip")
DEV_ZIP = os.path.join(HERE, "WIN_Forecast_DEV.zip")
DEV_TABLE_FILE = os.path.join(os.path.dirname(HERE), "forecast", "dev_table.json")

# The dev copy's only recipient, for the forecast email and both alerts.
DEV_RECIPIENT = "tflahive@ocwd.com"
DEV_NAME = "WIN Forecast (DEV)"

# The table the production flow read before go-live. It has no
# survey_url_supervisor field, which this flow uses as its exceedance flag:
# a missing field reads as empty, so the flow would quietly never report an
# exceedance. The production package refuses to build while it still
# points here.
OLD_TABLE = "HIP_Forecast"


def json_files(folder):
    """Every .json file under folder, as paths relative to it, sorted."""
    found = []
    for root, _, names in os.walk(folder):
        for name in names:
            if name.endswith(".json"):
                found.append(os.path.relpath(os.path.join(root, name), folder))
    return sorted(found)


def read_flow():
    """Every file of the flow package, as {relative path: parsed JSON}."""
    files = json_files(FLOW_FOLDER)
    if not files:
        sys.exit(f"No flow files in {FLOW_FOLDER}")
    package = {}
    for relative in files:
        with open(os.path.join(FLOW_FOLDER, relative), encoding="utf-8") as handle:
            package[relative.replace(os.sep, "/")] = json.load(handle)  # stops if broken
    return package


def make_dev_copy(package):
    """Turn the production package into the test copy (see the docstring at
    the top). Changes the package in place."""
    with open(DEV_TABLE_FILE, encoding="utf-8") as handle:
        table_url = json.load(handle)["table_url"]

    manifest = package["manifest.json"]
    manifest["details"]["displayName"] = DEV_NAME.replace(" ", "_")
    for resource in manifest["resources"].values():
        if resource.get("type") == "Microsoft.Flow/flows":
            resource["details"]["displayName"] = DEV_NAME
            resource["suggestedCreationType"] = "New"

    definition_path = [p for p in package if p.endswith("/definition.json")][0]
    flow = package[definition_path]["properties"]
    flow["displayName"] = DEV_NAME
    steps = flow["definition"]

    # Run by hand instead of every day at 1:30 PM.
    steps["triggers"] = {"manual": {"type": "Request", "kind": "Button",
                                    "inputs": {"schema": {"type": "object",
                                                          "properties": {},
                                                          "required": []}}}}

    actions = steps["actions"]
    row_found = actions["Check_Forecast_Row_Found"]
    actions["Get_Forecast_Row"]["inputs"]["parameters"]["userLayer"] = quote(table_url, safe="")
    actions["Recipient_Settings"]["inputs"] = {
        "to_every_day": [DEV_RECIPIENT], "to_exceedance_only": [],
        "cc_every_day": [DEV_RECIPIENT], "cc_exceedance_only": []}

    sends = [row_found["actions"]["Send_Forecast_Email"],
             row_found["else"]["actions"]["Send_Missing_Forecast_Alert"],
             actions["Send_Flow_Failure_Alert"]]
    for send in sends:
        parameters = send["inputs"]["parameters"]
        parameters["emailMessage/Subject"] = "[DEV] " + parameters["emailMessage/Subject"]
    for alert in sends[1:]:
        parameters = alert["inputs"]["parameters"]
        parameters["emailMessage/To"] = DEV_RECIPIENT
        parameters.pop("emailMessage/Cc", None)

    print(f"Dev copy: reads {table_url}")
    print(f"          emails only {DEV_RECIPIENT}; manual trigger; [DEV] subjects")


def check_production_table(package):
    """Stop before packing a production flow that still reads the old table."""
    definition_path = [p for p in package if p.endswith("/definition.json")][0]
    actions = package[definition_path]["properties"]["definition"]["actions"]
    layer = actions["Get_Forecast_Row"]["inputs"]["parameters"]["userLayer"]
    if OLD_TABLE in layer:
        sys.exit(f"The production flow still reads {OLD_TABLE}, which has no "
                 f"survey_url_supervisor field; imported now, it would never "
                 f"report an exceedance. Point Get_Forecast_Row at the new "
                 f"production table first (go-live), or use --dev to test.")


def write_package(package, zip_path):
    """Zip the package compact, the way Power Automate exports it."""
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for relative, data in sorted(package.items()):
            archive.writestr(relative, json.dumps(data, separators=(",", ":"),
                                                  ensure_ascii=False))
    print(f"Packed {len(package)} files into {zip_path}")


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
    parser.add_argument("--dev", action="store_true",
                        help="pack the test copy that reads the dev table")
    arguments = parser.parse_args()

    if arguments.unpack:
        if arguments.zip == DEFAULT_ZIP:
            sys.exit("Give the exported .zip to unpack.")
        unpack(arguments.zip)
        return

    package = read_flow()
    zip_path = arguments.zip
    if arguments.dev:
        make_dev_copy(package)
        if zip_path == DEFAULT_ZIP:
            zip_path = DEV_ZIP
    else:
        check_production_table(package)
    write_package(package, zip_path)
    print("Import it in Power Automate: My flows > Import > Import Package (Legacy)"
          + (", choosing Create as new." if arguments.dev else "."))


if __name__ == "__main__":
    main()
