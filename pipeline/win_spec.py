"""
Spec reader for the WIN Forecast pipeline.

Loads spec/win_forecast.yaml, checks it for mistakes, expands the per-site
fields, and turns the result into the JSON ArcGIS Online expects when
creating a hosted table. Every pipeline script uses this module, so the spec
is interpreted in one place only.

Doesn't connect to ArcGIS Online or need arcpy: `python pipeline/win_spec.py`
prints the expanded field list, which is a quick way to check a spec edit.
"""

import os
import re
import sys

import yaml

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(PIPELINE_DIR)
SPEC_PATH = os.path.join(REPO_ROOT, "spec", "win_forecast.yaml")

# Spec field types -> ArcGIS field types
ESRI_TYPES = {
    "string": "esriFieldTypeString",
    "short": "esriFieldTypeSmallInteger",
    "integer": "esriFieldTypeInteger",
    "double": "esriFieldTypeDouble",
    "date": "esriFieldTypeDate",
}

OBJECTID_FIELD = "OBJECTID"
GLOBALID_FIELD = "GlobalID"

NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
FIELD_KEYS = {"name", "alias", "type", "length", "index"}
MAX_NAME_LENGTH = 64            # ArcGIS Online field name limit
MAX_STRING_LENGTH = 2000        # a sanity limit, well under ArcGIS Online's


class SpecError(Exception):
    """The spec has a mistake. The message lists every problem found."""


def load_spec(path=SPEC_PATH):
    """Read and check the spec. Raises SpecError listing every problem."""
    with open(path, encoding="utf-8") as handle:
        spec = yaml.safe_load(handle)
    check_spec(spec)
    return spec


def table_fields(spec):
    """Every user field in table order: the record fields, then each site's
    fields with the site key prefixed to the name and its label to the alias."""
    table = spec["table"]
    fields = [dict(f) for f in table.get("record_fields", [])]
    for site in spec.get("sites", []):
        for f in table.get("site_fields", []):
            field = dict(f)
            field["name"] = f"{site['key']}_{f['name']}"
            field["alias"] = f"{site['label']} {f.get('alias', f['name'])}"
            fields.append(field)
    return fields


def check_spec(spec):
    """Raises SpecError listing every problem, or returns quietly."""
    problems = []
    if not isinstance(spec, dict):
        raise SpecError("the spec file is empty or isn't a YAML mapping")
    if spec.get("spec_version") != 1:
        problems.append("spec_version must be 1")

    sites = spec.get("sites") or []
    if not sites:
        problems.append("sites: at least one site is needed")
    site_keys = [s.get("key", "?") for s in sites]
    for site in sites:
        if not NAME_PATTERN.match(str(site.get("key", ""))):
            problems.append(f"site {site.get('key')!r}: keys must be lowercase_with_underscores")
        if not site.get("label"):
            problems.append(f"site {site.get('key')!r}: needs a label")
    if len(set(site_keys)) != len(site_keys):
        problems.append("sites: a key is used twice")

    table = spec.get("table") or {}
    if not NAME_PATTERN.match(str(table.get("name", ""))):
        problems.append("table: needs a lowercase_with_underscores name")

    for group in ("record_fields", "site_fields"):
        for f in table.get(group) or []:
            label = f"{group} {f.get('name', '?')}"
            unknown = set(f) - FIELD_KEYS
            if unknown:
                problems.append(f"{label}: unknown key(s) {sorted(unknown)}")
            if not NAME_PATTERN.match(str(f.get("name", ""))):
                problems.append(f"{label}: names must be lowercase_with_underscores")
            if f.get("type") not in ESRI_TYPES:
                problems.append(f"{label}: unknown type {f.get('type')!r} "
                                f"(use {', '.join(ESRI_TYPES)})")
            if f.get("type") == "string":
                length = f.get("length")
                if not isinstance(length, int) or not 1 <= length <= MAX_STRING_LENGTH:
                    problems.append(f"{label}: strings need a length from 1 to {MAX_STRING_LENGTH}")
            elif "length" in f:
                problems.append(f"{label}: only strings take a length")

    if not problems:
        names = [f["name"] for f in table_fields(spec)]
        reserved = {OBJECTID_FIELD.lower(), GLOBALID_FIELD.lower()}
        seen = set()
        for name in names:
            if name.lower() in seen:
                problems.append(f"field {name}: defined twice (check record and site field names)")
            seen.add(name.lower())
            if name.lower() in reserved:
                problems.append(f"field {name}: reserved for ArcGIS Online")
            if len(name) > MAX_NAME_LENGTH:
                problems.append(f"field {name}: longer than {MAX_NAME_LENGTH} characters")

    if problems:
        raise SpecError("\n".join(f"  - {p}" for p in problems))


def _esri_field(f):
    field = {
        "name": f["name"],
        "alias": f.get("alias", f["name"]),
        "type": ESRI_TYPES[f["type"]],
        "nullable": True,
        "editable": True,
    }
    if f["type"] == "string":
        field["length"] = f["length"]
    return field


def table_definition(spec):
    """The JSON for addToDefinition: one standalone table, editable, with an
    index on each field the spec marks `index: true`."""
    table = spec["table"]
    fields = table_fields(spec)
    return {"tables": [{
        "id": 0,
        "name": table["name"],
        "type": "Table",
        "description": table.get("alias", table["name"]),
        "displayField": "forecast_date_display",
        "objectIdField": OBJECTID_FIELD,
        "globalIdField": GLOBALID_FIELD,
        "hasAttachments": False,
        # Editing is on from the start (the script adds and updates rows).
        "capabilities": "Create,Delete,Query,Update,Editing",
        "fields": [
            {"name": OBJECTID_FIELD, "alias": "OBJECTID", "type": "esriFieldTypeOID",
             "nullable": False, "editable": False},
            {"name": GLOBALID_FIELD, "alias": "GlobalID", "type": "esriFieldTypeGlobalID",
             "length": 38, "nullable": False, "editable": False},
        ] + [_esri_field(f) for f in fields],
        "indexes": [
            {"name": f"{table['name']}_{f['name']}_idx"[:60], "fields": f["name"],
             "isAscending": True, "isUnique": False, "description": ""}
            for f in fields if f.get("index")
        ],
        "templates": [{"name": table.get("alias", table["name"]), "description": "",
                       "drawingTool": "esriFeatureEditToolNone",
                       "prototype": {"attributes": {}}}],
    }]}


if __name__ == "__main__":
    try:
        loaded = load_spec()
    except SpecError as error:
        sys.exit(f"The spec has problems:\n{error}")
    all_fields = table_fields(loaded)
    for f in all_fields:
        size = f" ({f['length']})" if f["type"] == "string" else ""
        print(f"  {f['name']:<40} {f['type']}{size:<7} {f['alias']}")
    print(f"\n{len(all_fields)} fields; spec is valid.")
