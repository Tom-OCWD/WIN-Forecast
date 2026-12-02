"""
LEGACY - kept as the record of how the current forecast table was built.

This is the file geodatabase route: build the table here, publish it from a
fresh ArcGIS Pro map, enable editing, update the item ID. It is being
replaced by spec/ and pipeline/ (the table built straight from a spec), after
which this file will be deleted. Don't add fields here.

Create the HIP Forecast table in a file geodatabase.

Creates a non-spatial table with every field the HIP Forecast script writes,
ready to publish to ArcGIS Online as a hosted table.

Running it:
    Needs the ArcGIS Pro Python environment, which is where arcpy lives. In
    VS Code, Ctrl+Shift+P -> "Python: Select Interpreter" -> Enter interpreter
    path, then point at:
        C:\\Program Files\\ArcGIS\\Pro\\bin\\Python\\envs\\arcgispro-py3\\python.exe
    Pro must be licensed and signed in at least once, since arcpy checks out
    a license even when run standalone.

    Creates the geodatabase too if it isn't there yet.

Re-running it:
    Set DELETE_EXISTING to True while the schema is still moving. It drops and
    rebuilds the table, so every run starts clean. Set it back to False once
    the table holds real rows.

Changing the schema:
    Add a line to SITE_FIELDS and the column appears for all three sites. Add
    a line to RECORD_FIELDS for a single record-level column. Add a site to
    SITE_KEYS and SITE_LABELS and it gets the full set of site columns.
"""

import arcpy

# ------------------------------------------------------------------ settings

GEODATABASE = r"G:\GIS\Development\Scripts\Python_Projects\Heat Illness Prevention (HIP) Script\GDB\HIP_Forecast.gdb"
TABLE_NAME = "HIP_Forecast"

# True drops an existing table and rebuilds it. Destroys any rows in it.
DELETE_EXISTING = True

SITE_KEYS = ["prado", "anaheim", "fountain_valley"]

# Used to build readable field aliases; the field names use the keys above.
SITE_LABELS = {
    "prado": "Prado Basin",
    "anaheim": "Anaheim",
    "fountain_valley": "Fountain Valley",
}

# One row per day, so these describe the run as a whole.
# Format: name, type, alias, length (length applies to TEXT only)
RECORD_FIELDS = [
    ["forecast_date", "DATE", "Forecast Date", None],
    ["forecast_date_display", "TEXT", "Forecast Date (display)", 40],
    ["generated_at", "DATE", "Generated At", None],
    ["run_status", "TEXT", "Run Status", 20],
    ["script_version", "TEXT", "Script Version", 20],
    ["temp_threshold", "SHORT", "Temperature Threshold (F)", None],
    ["wind_threshold", "SHORT", "Wind Threshold (mph)", None],
    ["rain_threshold", "DOUBLE", "Rainfall Threshold (in)", None],
    ["aqi_threshold", "SHORT", "AQI Threshold", None],
    ["survey_url", "TEXT", "Exceedance Survey URL", 500],
]

# Repeated once per site, prefixed with the site key.
SITE_FIELDS = [
    ["status", "TEXT", "Status", 20],
    ["status_detail", "TEXT", "Status Detail", 500],

    ["max_temp", "SHORT", "Max Temperature (F)", None],
    ["max_temp_time", "TEXT", "Max Temperature Time", 10],
    ["max_temp_exceeds", "SHORT", "Max Temperature Exceeds", None],

    ["max_heat_index", "SHORT", "Max Heat Index (F)", None],
    ["max_heat_index_time", "TEXT", "Max Heat Index Time", 10],
    ["heat_index_temp", "SHORT", "Heat Index Input Temp (F)", None],
    ["heat_index_humidity", "SHORT", "Heat Index Input Humidity (%)", None],

    ["max_humidity", "SHORT", "Max Humidity (%)", None],
    ["max_humidity_time", "TEXT", "Max Humidity Time", 10],

    ["max_wind", "SHORT", "Max Wind (mph)", None],
    ["max_wind_time", "TEXT", "Max Wind Time", 10],
    ["max_wind_exceeds", "SHORT", "Max Wind Exceeds", None],

    ["rain_chance", "SHORT", "Rain Chance (%)", None],
    ["rain_chance_time", "TEXT", "Rain Chance Time", 10],

    # Rainfall is the 24-hour total from the NWS gridpoint forecast; start
    # and end are the first and last blocks with measurable rain.
    ["expected_rainfall", "DOUBLE", "Expected Rainfall (in)", None],
    ["rainfall_exceeds", "SHORT", "Rainfall Exceeds", None],
    ["rainfall_start", "TEXT", "Rainfall Start", 10],
    ["rainfall_end", "TEXT", "Rainfall End", 10],

    # NWS fire weather alerts for the forecast date. Status is "Red Flag
    # Warning", "Fire Weather Watch" or null; times are "Thu 6 AM" style.
    ["fire_weather_status", "TEXT", "Fire Weather Status", 30],
    ["fire_weather_start", "TEXT", "Fire Weather Start", 10],
    ["fire_weather_end", "TEXT", "Fire Weather End", 10],
    ["fire_weather_exceeds", "SHORT", "Fire Weather Exceeds", None],

    ["aqi", "SHORT", "AQI", None],
    ["aqi_exceeds", "SHORT", "AQI Exceeds", None],
    ["aqi_status", "TEXT", "AQI Status", 20],
    ["aqi_category", "TEXT", "AQI Category", 50],
    ["aqi_pollutant", "TEXT", "AQI Pollutant", 20],
    ["aqi_available", "SHORT", "AQI Available", None],
    ["airnow_area", "TEXT", "AirNow Reporting Area", 60],
    ["airnow_area_code", "TEXT", "AirNow Reporting Area Code", 20],
]


# ------------------------------------------------------------------- helpers

def build_field_descriptions():
    """Assemble the full field list in the order AddFields expects:
    [name, type, alias, length, default value, domain].

    Every field is nullable with no default, because a site whose data source
    failed still writes a row with nulls in its data columns."""
    descriptions = []

    for name, field_type, alias, length in RECORD_FIELDS:
        descriptions.append([name, field_type, alias, length, None, ""])

    for site in SITE_KEYS:
        for name, field_type, alias, length in SITE_FIELDS:
            descriptions.append([f"{site}_{name}", field_type,
                                 f"{SITE_LABELS[site]} {alias}", length,
                                 None, ""])

    return descriptions


def check_for_problems(descriptions):
    """Catch schema mistakes before arcpy does, with a clearer message.
    Geodatabase field names must be unique and 64 characters or fewer."""
    problems = []

    names = [description[0] for description in descriptions]
    duplicates = {name for name in names if names.count(name) > 1}
    if duplicates:
        problems.append(f"duplicate field names: {sorted(duplicates)}")

    too_long = [name for name in names if len(name) > 64]
    if too_long:
        problems.append(f"field names longer than 64 characters: {too_long}")

    missing_labels = [site for site in SITE_KEYS if site not in SITE_LABELS]
    if missing_labels:
        problems.append(f"sites with no label: {missing_labels}")

    return problems


def create_geodatabase_if_missing():
    """Make the file geodatabase if it isn't there, so the script can run
    from nothing."""
    if arcpy.Exists(GEODATABASE):
        return

    folder, name = GEODATABASE.rsplit("\\", 1)
    arcpy.management.CreateFileGDB(folder, name)
    print(f"Created geodatabase {GEODATABASE}")


# ---------------------------------------------------------------------- main

def main():
    descriptions = build_field_descriptions()

    problems = check_for_problems(descriptions)
    if problems:
        raise RuntimeError("Schema problems: " + "; ".join(problems))

    create_geodatabase_if_missing()

    table_path = f"{GEODATABASE}\\{TABLE_NAME}"

    if arcpy.Exists(table_path):
        if not DELETE_EXISTING:
            raise RuntimeError(
                f"{TABLE_NAME} already exists. Set DELETE_EXISTING = True to "
                f"rebuild it, or change TABLE_NAME.")
        arcpy.management.Delete(table_path)
        print(f"Deleted existing {TABLE_NAME}")

    arcpy.management.CreateTable(GEODATABASE, TABLE_NAME)
    print(f"Created table {table_path}")

    arcpy.management.AddFields(table_path, descriptions)
    print(f"Added {len(descriptions)} fields "
          f"({len(RECORD_FIELDS)} record-level, "
          f"{len(SITE_FIELDS)} per site x {len(SITE_KEYS)} sites)")

    print("\nFields created:")
    for field in arcpy.ListFields(table_path):
        if field.name.lower() == "objectid":
            continue
        length = field.length if field.type == "String" else ""
        print(f"  {field.name:<40} {field.type:<10} {length}")


if __name__ == "__main__":
    main()