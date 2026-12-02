"""
WIN Forecast dev rebuild: build the dev forecast table in ArcGIS Online from
the spec.

What it does, in order:
  1. Checks spec/win_forecast.yaml and settings.yaml for mistakes.
  2. Signs in to ArcGIS Online as the account in settings.yaml (asks for the
     password; nothing is stored).
  3. Lists the existing dev items in the WIN_DEV folder and asks you to type
     REBUILD before deleting them. Anything tagged WIN_PROD stops the script.
  4. Creates the WIN_DEV_Forecast hosted table, with every field from the
     spec in spec order and editing switched on.
  5. Shares it as settings.yaml says.
  6. Writes forecast/dev_table.json, so `win_forecast.py --dev` writes to the
     table just built. Commit that file.

The dev table starts empty. It never touches the production table.

Run from the repository folder, in the ArcGIS Pro Python environment (it
needs the arcgis and yaml packages, which that environment has):

    python pipeline\\dev_rebuild.py --check    checks only: no sign-in, nothing changed
    python pipeline\\dev_rebuild.py            rebuilds, asks before deleting
"""

import argparse
import datetime
import getpass
import json
import os
import sys
from urllib.parse import urlparse

import yaml

import win_spec
from win_spec import SpecError

SETTINGS_PATH = os.path.join(win_spec.PIPELINE_DIR, "settings.yaml")
DEV_TABLE_PATH = os.path.join(win_spec.REPO_ROOT, "forecast", "dev_table.json")
SERVICE_DESCRIPTION = ("WIN Forecast development table. Rebuilt from the spec by "
                       "pipeline/dev_rebuild.py; don't edit its schema by hand.")


def step(text):
    print(f"\n== {text}")


def fail(text):
    print(f"\nSTOPPED: {text}")
    sys.exit(1)


# ---------------------------------------------------------------------------
# Steps, in the order main() calls them
# ---------------------------------------------------------------------------

def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Rebuild the WIN Forecast dev table in ArcGIS Online from the spec.")
    parser.add_argument("--check", action="store_true",
                        help="check the spec and settings only; no sign-in, nothing changed")
    parser.add_argument("--yes", action="store_true",
                        help="don't ask before deleting the existing dev table")
    return parser.parse_args()


def load_settings():
    """settings.yaml, checked for the keys the rebuild needs."""
    with open(SETTINGS_PATH, encoding="utf-8") as handle:
        settings = yaml.safe_load(handle)
    problems = []
    for key in ("portal_url", "sign_in", "dev", "production_tag"):
        if not settings.get(key):
            problems.append(f"{key} is missing")
    dev = settings.get("dev") or {}
    for key in ("folder", "tag", "prefix"):
        if not dev.get(key):
            problems.append(f"dev.{key} is missing")
    if dev.get("prefix") and dev.get("tag") and not dev["prefix"].startswith(dev["tag"]):
        problems.append("dev.prefix should start with dev.tag, so dev items are easy to spot")
    if problems:
        fail("settings.yaml: " + "; ".join(problems))
    return settings


def load_checked_spec():
    try:
        spec = win_spec.load_spec()
    except SpecError as error:
        fail(f"The spec has problems:\n{error}")
    fields = win_spec.table_fields(spec)
    sites = ", ".join(site["key"] for site in spec["sites"])
    print(f"  table '{spec['table']['name']}': {len(fields)} fields "
          f"({len(spec['table']['record_fields'])} record-level, "
          f"{len(spec['table']['site_fields'])} per site for {sites})")
    return spec


def connect(settings):
    """Sign in to ArcGIS Online as the named account, and make sure it's the
    organization settings.yaml expects (not an Enterprise portal)."""
    import arcgis
    from arcgis.gis import GIS

    portal_url = settings["portal_url"].rstrip("/")
    username = settings["sign_in"]
    print(f"  ArcGIS API for Python {arcgis.__version__}")
    print(f"  Portal:   {portal_url}")
    print(f"  Username: {username}")
    password = getpass.getpass(f"  Password for {username} (typing is hidden): ")
    try:
        gis = GIS(portal_url, username, password,
                  verify_cert=settings.get("verify_cert", True))
    except Exception as error:
        text = str(error)
        if "SSL" in text or "certificate" in text.lower():
            fail(f"Couldn't connect to {portal_url}: certificate (SSL) error. "
                 "On the OCWD network, try verify_cert: false in settings.yaml.")
        fail(f"Couldn't sign in to {portal_url} as {username}: {text}")
    finally:
        password = None

    me = gis.users.me
    if me is None:
        fail("Not signed in.")
    expected = urlparse(portal_url).hostname.split(".")[0]
    if gis.properties.get("isPortal") or gis.properties.get("urlKey") != expected:
        fail(f"Signed in to {gis.url}, but settings.yaml says {portal_url}.")
    print(f"  Signed in as {me.username} ({me.fullName})")
    return gis, me


def find_dev_sharing(gis, settings):
    """The groups the dev table is shared with, looked up before anything is
    deleted so a mistyped group name stops the script early."""
    sharing = settings.get("dev_sharing") or {}
    groups = []
    for title in sharing.get("groups") or []:
        found = [g for g in gis.groups.search(f'title:"{title}"') if g.title == title]
        if not found:
            fail(f"dev_sharing group '{title}' wasn't found (check the title in settings.yaml).")
        groups.append(found[0])
    return bool(sharing.get("organization")), groups


def folder_names(me):
    """Names of the signed-in account's folders. (ArcGIS API for Python 2.3+
    gives folder objects; older versions give dictionaries.)"""
    return {(f.get("title") if isinstance(f, dict) else getattr(f, "name", None))
            for f in (me.folders or [])}


def items_in_folder(gis, me, folder):
    """Items the signed-in account has in one folder; none if the folder
    doesn't exist yet. The folder is checked first because asking for the
    items of a folder that isn't there can hang in ArcGIS API for Python 2.4."""
    if folder not in folder_names(me):
        print(f"  no {folder} folder yet")
        return []
    try:
        found = gis.content.folders.get(folder, me.username)   # 2.3+
        return list(found.list())
    except AttributeError:
        return list(me.items(folder=folder, max_items=1000))   # older versions


def find_dev_items(gis, me, settings):
    """Dev items are in the dev folder, tagged dev.tag AND titled with
    dev.prefix. Nothing else is ever deleted, wherever it is."""
    dev, prod_tag = settings["dev"], settings["production_tag"]
    in_folder = items_in_folder(gis, me, dev["folder"])
    items = [i for i in in_folder
             if i.title.startswith(dev["prefix"]) and dev["tag"] in (i.tags or [])]
    others = len(in_folder) - len(items)
    if others:
        print(f"  leaving {others} other item(s) in {dev['folder']} alone "
              f"(not titled {dev['prefix']}...)")
    for item in items:
        if prod_tag in (item.tags or []):
            fail(f"'{item.title}' is tagged {prod_tag}. The dev rebuild never touches "
                 "production items.")
    return items


def confirm_delete(items, assume_yes):
    if not items:
        print("  No existing dev table.")
        return
    print("  These dev items will be DELETED, with any rows in them:")
    for item in items:
        print(f"    - {item.title}  ({item.type}, id {item.id})")
    if assume_yes:
        return
    if input("\n  Type REBUILD to delete them and rebuild: ").strip() != "REBUILD":
        fail("Cancelled; nothing was changed.")


def delete_items(items):
    for item in items:
        if item.protected:
            item.protect(enable=False)
        try:
            deleted = item.delete(permanent=True)   # skip the recycle bin, freeing the name
        except TypeError:
            deleted = item.delete()                 # older ArcGIS API for Python
        if not deleted:
            fail(f"Could not delete {item.title}.")
        print(f"  deleted {item.title}")


def ensure_folder(gis, me, name):
    if name in folder_names(me):
        return
    try:
        gis.content.folders.create(name)            # ArcGIS API for Python 2.3+
    except AttributeError:
        gis.content.create_folder(name)             # older versions
    print(f"  created folder {name}")


def create_table(gis, spec, settings):
    """A new hosted feature service holding the one table from the spec."""
    from arcgis.features import FeatureLayerCollection

    dev = settings["dev"]
    name = dev["prefix"]
    if not gis.content.is_service_name_available(name, "featureService"):
        fail(f"The service name '{name}' is still in use. If you just deleted it, wait a "
             "minute and rerun; otherwise another item uses that name.")

    item = gis.content.create_service(
        name=name, service_type="featureService", folder=dev["folder"],
        create_params={
            "name": name,
            "serviceDescription": SERVICE_DESCRIPTION,
            "hasStaticData": False,
            "maxRecordCount": 2000,
            "supportedQueryFormats": "JSON",
            "capabilities": "Create,Delete,Query,Update,Editing",
            "xssPreventionInfo": {"xssPreventionEnabled": True,
                                  "xssPreventionRule": "InputOnly",
                                  "xssInputRule": "rejectInvalid"},
        })
    item.update(item_properties={
        "title": name,
        "tags": [dev["tag"], "WIN"],
        "snippet": "WIN Forecast development table. Rebuilt from the spec; "
                   "don't edit its schema by hand.",
    })
    print(f"  created {item.title} ({item.id})")

    manager = FeatureLayerCollection.fromitem(item).manager
    result = manager.add_to_definition(win_spec.table_definition(spec))
    if not (isinstance(result, dict) and result.get("success")):
        fail(f"Adding the table failed: {result}")
    print(f"  added table '{spec['table']['name']}' with "
          f"{len(win_spec.table_fields(spec))} fields")
    return item


def check_built_fields(item, spec):
    """Read the new table back and compare its fields with the spec, name by
    name and in order, so a field ArcGIS Online renamed or dropped is caught
    now rather than when the forecast script first writes."""
    from arcgis.features import FeatureLayerCollection

    tables = FeatureLayerCollection.fromitem(item).tables
    if len(tables) != 1:
        fail(f"Expected 1 table in the new service, found {len(tables)}.")
    built = [f["name"] for f in tables[0].properties.fields
             if f["name"] not in (win_spec.OBJECTID_FIELD, win_spec.GLOBALID_FIELD)]
    wanted = [f["name"] for f in win_spec.table_fields(spec)]
    if built != wanted:
        missing = [n for n in wanted if n not in built]
        extra = [n for n in built if n not in wanted]
        fail("The built table doesn't match the spec. "
             f"Missing: {missing or 'none'}. Unexpected: {extra or 'none'}."
             + ("" if missing or extra else " Same fields, different order."))
    print(f"  all {len(built)} fields present, in spec order")
    return tables[0]


def share(item, organization, groups):
    if not organization and not groups:
        print("  not shared (only the owner can see it)")
        return
    try:
        item.sharing.sharing_level = "ORGANIZATION" if organization else "PRIVATE"
        for group in groups:
            item.sharing.groups.add(group)
    except AttributeError:                          # older ArcGIS API for Python
        item.share(org=organization, groups=groups)
    who = (["the organization"] if organization else []) + [g.title for g in groups]
    print(f"  shared with {', '.join(who)}")


def write_dev_table(item, table, built):
    """The file win_forecast.py --dev reads to find the dev table. Item IDs
    and URLs aren't secrets, so it's committed like any other file."""
    record = {
        "item_id": item.id,
        "title": item.title,
        "table_url": table.url,
        "built": built,
        "written_by": "pipeline/dev_rebuild.py; don't edit by hand",
    }
    with open(DEV_TABLE_PATH, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(record, handle, indent=2)
        handle.write("\n")
    print(f"  wrote {os.path.relpath(DEV_TABLE_PATH, win_spec.REPO_ROOT)}")
    return record


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main():
    arguments = parse_arguments()

    step("Checking the settings and the spec")
    settings = load_settings()
    spec = load_checked_spec()
    dev = settings["dev"]
    print(f"  dev folder {dev['folder']}, items titled {dev['prefix']}..., "
          f"tagged {dev['tag']}")

    if arguments.check:
        print("\nCheck passed. Nothing was changed. Run without --check to rebuild.")
        return

    built = datetime.datetime.now().isoformat(timespec="seconds")

    step("Signing in to ArcGIS Online")
    gis, me = connect(settings)
    organization, groups = find_dev_sharing(gis, settings)

    step("Finding the existing dev table")
    items = find_dev_items(gis, me, settings)
    confirm_delete(items, arguments.yes)
    delete_items(items)

    step("Creating the dev table")
    ensure_folder(gis, me, dev["folder"])
    item = create_table(gis, spec, settings)
    table = check_built_fields(item, spec)

    step("Sharing")
    share(item, organization, groups)

    step("Recording the new table")
    write_dev_table(item, table, built)

    print(f"\nDev rebuild complete: {item.title}")
    print(f"  item:  {settings['portal_url'].rstrip('/')}/home/item.html?id={item.id}")
    print(f"  table: {table.url}")
    print("\nCommit forecast/dev_table.json:")
    print("  git add forecast/dev_table.json")
    print('  git commit -m "Point the script at the new dev table"')
    print("  git push")


if __name__ == "__main__":
    main()
