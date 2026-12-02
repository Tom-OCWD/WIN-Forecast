"""
WIN Forecast - daily heat, rainfall, fire weather and air quality data pull.

Part of WIN (Weather Incident Notification).

Reads tomorrow's forecast for three field sites from the National Weather
Service and AirNow, including any Red Flag Warning or Fire Weather Watch
for each site's fire weather zone, computes the reporting values, and
writes them to the forecast table in ArcGIS Online. A Power Automate flow
reads that table and sends the daily email.

  python win_forecast.py                    run and save the results to AGOL
  python win_forecast.py --no-write         print the results without saving
  python win_forecast.py --hours            add hourly and rainfall detail
  python win_forecast.py --out report.html  save a detailed HTML report
  python win_forecast.py --date 2026-09-15  forecast a specific date
  python win_forecast.py --dev              write to the dev table instead

The AirNow API key and the AGOL sign-in are read from the JSON file named in
CONFIG_FILE (see read_config). Without the AirNow key the script still runs
and reports air quality as unavailable.

Requirements: Python 3.9 or later with the requests and tzdata packages
(pip install requests tzdata). ArcGIS Pro and the arcgis package are not
needed; the AGOL write uses the ArcGIS REST API directly.

Reading this file: start at main() near the bottom. It calls each step in
order, so the sequence of calls in main() is an outline of the program.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# =====================================================================
# Settings
# =====================================================================

# Bump this when the calculation logic changes, so each row records which
# version of the script produced it.
SCRIPT_VERSION = "1.6"

PACIFIC = ZoneInfo("America/Los_Angeles")

NWS_BASE = "https://api.weather.gov"
NWS_USER_AGENT = "(WINForecast, tflahive@ocwd.com)"   # NWS requires contact info

AIRNOW_BASE = "https://www.airnowapi.org"

# The query parameter used to request a specific reporting area. Verify this
# spelling in the AirNow query builder; the sibling observation endpoint uses
# "racode", so that is the likely alternative if this one fails.
AIRNOW_AREA_PARAMETER = "reportingAreaCode"

# All machine-specific settings - AGOL sign-in and the AirNow API key - live
# in this JSON file, kept outside the script and outside source control.
# See read_config for the expected keys.
CONFIG_FILE = r"C:\GISConfig\WIN\WIN_Config.json"

# The production forecast table. The script finds the table's REST URL
# from this item ID.
AGOL_ITEM_ID = "d7c64dc85d3542f38576f366d3f06fdb"

# The dev table, for --dev runs. Written by pipeline/dev_rebuild.py each time
# it rebuilds the dev table; never edited by hand.
DEV_TABLE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "dev_table.json")

# The surveys filled out when anything is exceeded: one by the supervisor,
# one by each staff member (supervisors copy the staff link into an email or
# text). Both links carry the same parameters, one per exceedance, e.g.
# ?field:prado_heat=Yes, so the forms open with those answers already set.
SUPERVISOR_SURVEY_URL = "https://www.ocwd.com/win/survey/supervisor"
STAFF_SURVEY_URL = "https://www.ocwd.com/win/survey/staff"

TEMPERATURE_THRESHOLD = 95   # degrees F - 95 is default
WIND_THRESHOLD = 20          # mph - 20 is default
RAINFALL_THRESHOLD = 1.0     # inches in the 24-hour window - 1 inch is default
AQI_THRESHOLD = 120          # highlighted at or above - 120 is the default

# Rainfall comes from the NWS gridpoint forecast in blocks (usually 6 hours)
# that start at 00, 06, 12 and 18 UTC. The 24-hour total starts at this UTC
# hour so its edges line up with those blocks: 06 UTC is 11 PM the evening
# before in summer (PDT) and 10 PM in winter (PST).
RAINFALL_WINDOW_START_UTC_HOUR = 6
MM_PER_INCH = 25.4

# Which hour wins when the maximum value occurs more than once.
# "earliest" is what we want. "latest" reproduces the old Power Automate
# behavior, for comparing the two side by side.
TIE_BREAK = "earliest"

# NWS fire weather alerts that matter for the forecast. A Warning outranks
# a Watch when both cover the same day.
FIRE_WEATHER_EVENTS = ("Red Flag Warning", "Fire Weather Watch")

SITES = [
    {
        "key": "prado",
        "label": "Prado Basin",
        "survey_prefix": "prado",
        # NWS rejects more than 4 decimal places with a 301 redirect.
        "nws_lat": 33.9239, "nws_lon": -117.6169,
        "airnow_area_code": "ca154",
        "airnow_area_name": "Norco and Corona",
        "airnow_link": "https://www.airnow.gov/?city=Norco&state=CA&country=USA",
    },
    {
        "key": "anaheim",
        "label": "Anaheim",
        "survey_prefix": "fhq",  # Field Headquarters
        "nws_lat": 33.8516, "nws_lon": -117.8301,
        "airnow_area_code": "ca148",
        "airnow_area_name": "Central Orange",
        "airnow_link": "https://www.airnow.gov/?city=Anaheim&state=CA&country=USA",
    },
    {
        "key": "fountain_valley",
        "label": "Fountain Valley",
        "survey_prefix": "fv",
        "nws_lat": 33.6932, "nws_lon": -117.9451,
        # DELIBERATE: Fountain Valley's own zip resolves to Central Orange
        # (ca148), same as Anaheim. This site was chosen to represent coastal
        # conditions, so air quality is pulled from the adjacent coastal area
        # instead. Do not "correct" this to match the site coordinates.
        "airnow_area_code": "ca150",
        "airnow_area_name": "N Coastal Orange",
        "airnow_link": "https://www.airnow.gov/?city=Fountain+Valley&state=CA&country=USA",
    },
]


# =====================================================================
# Small formatting helpers, used by the report builders below
# =====================================================================

def format_time(moment):
    """3:00 PM. Written this way because %-I is not valid on Windows."""
    return moment.strftime("%I:%M %p").lstrip("0")


def format_date_long(day):
    """Tuesday, September 9, 2026"""
    return f"{day.strftime('%A, %B')} {day.day}, {day.strftime('%Y')}"


def parse_wind_speed(text):
    """NWS returns wind speed as a string such as '10 mph' or '10 to 15 mph'.
    Returns the highest number found, since the threshold is a safety limit."""
    if not text:
        return None
    numbers = re.findall(r"\d+", text)
    return max(int(n) for n in numbers) if numbers else None


def calculate_heat_index(temperature_f, humidity_percent):
    """NOAA heat index in degrees F - how hot it feels once humidity is
    taken into account. Below about 80F the humidity barely matters and this
    returns close to the air temperature.

    Uses the Rothfusz regression with NOAA's two adjustments: one for very
    dry air, one for very humid air at moderate temperatures."""
    if temperature_f is None or humidity_percent is None:
        return None

    temperature = float(temperature_f)
    humidity = float(humidity_percent)

    # NOAA applies the simpler Steadman formula at lower temperatures.
    simple = 0.5 * (temperature + 61.0
                    + ((temperature - 68.0) * 1.2)
                    + (humidity * 0.094))
    if (simple + temperature) / 2.0 < 80.0:
        return round(simple)

    heat_index = (-42.379
                  + 2.04901523 * temperature
                  + 10.14333127 * humidity
                  - 0.22475541 * temperature * humidity
                  - 0.00683783 * temperature * temperature
                  - 0.05481717 * humidity * humidity
                  + 0.00122874 * temperature * temperature * humidity
                  + 0.00085282 * temperature * humidity * humidity
                  - 0.00000199 * temperature * temperature
                  * humidity * humidity)

    if humidity < 13 and 80 <= temperature <= 112:
        heat_index -= (((13 - humidity) / 4)
                       * math.sqrt((17 - abs(temperature - 95)) / 17))
    elif humidity > 85 and 80 <= temperature <= 87:
        heat_index += ((humidity - 85) / 10) * ((87 - temperature) / 5)

    return round(heat_index)


def describe_wind(hour):
    """10 mph W - or just 0 mph when calm, since NWS gives no direction then."""
    return f"{hour['wind_text']} {hour['wind_direction']}".strip()


def strip_html_tags(text):
    """Plain text version of a string that may contain a link."""
    return re.sub(r"<[^>]+>", "", text)


def to_epoch_ms(moment):
    """Milliseconds since 1970 UTC, the format AGOL date fields expect.
    The datetime must carry a time zone, so the conversion is never a guess."""
    return int(moment.timestamp() * 1000)


def pacific_midnight(day):
    """Start of a calendar day in Pacific time."""
    return datetime(day.year, day.month, day.day, tzinfo=PACIFIC)


def peak_time_text(key, peak):
    """Time of a daily peak, or None where the reports leave the time out:
    a zero value, or a rain chance of 5% or less."""
    if peak is None or peak["value"] == 0:
        return None
    if key == "max_rain_chance" and peak["value"] <= 5:
        return None
    return format_time(peak["time"])


def format_rain_time(moment):
    """Wed 5 AM - short enough for the 10-character table fields, with the
    day included because the rainfall window starts the evening before."""
    return f"{moment:%a} {moment.strftime('%I').lstrip('0')} {moment:%p}"


def describe_rainfall(rainfall):
    """0.40 in, Wed 5 AM to Wed 11 AM - plain text for the reports."""
    if rainfall is None:
        return "not available"
    text = f"{rainfall['total']:.2f} in"
    if rainfall["start"]:
        text += (f", {format_rain_time(rainfall['start'])} to "
                 f"{format_rain_time(rainfall['end'])}")
    return text

def describe_thresholds():
    """95F, 20 mph, 1 in of rain, AQI 120 - for the report headers."""
    return (f"{TEMPERATURE_THRESHOLD}F, {WIND_THRESHOLD} mph, "
            f"{RAINFALL_THRESHOLD:g} in of rain, AQI {AQI_THRESHOLD}")


def usable_aqi(record):
    """The record's AQI number, or None. AirNow uses -1 when an agency
    publishes a category without a number."""
    aqi = record.get("aqi") if record else None
    if isinstance(aqi, (int, float)) and aqi >= 0:
        return aqi
    return None


# =====================================================================
# Steps, in the order main() calls them
# =====================================================================

def parse_arguments():
    """Read the command line."""
    parser = argparse.ArgumentParser(
        description="Pull tomorrow's WIN forecast values for all three sites.")
    parser.add_argument("--date", metavar="YYYY-MM-DD",
                        help="forecast this date instead of tomorrow")
    parser.add_argument("--out", metavar="PATH",
                        help="save a detailed HTML report to this file")
    parser.add_argument("--hours", action="store_true",
                        help="include hour-by-hour detail in the console output")
    parser.add_argument("--tie-break", choices=["earliest", "latest"],
                        default=TIE_BREAK,
                        help="which hour wins when the maximum repeats")
    parser.add_argument("--no-write", action="store_true", 
                        help="skip the AGOL write and just report the results")
    parser.add_argument("--config", metavar="PATH", default=CONFIG_FILE,
                        help="settings file (default: the server's)")
    parser.add_argument("--dev", action="store_true",
                        help="write to the dev table (forecast/dev_table.json) "
                             "instead of production")
    return parser.parse_args()


def determine_target_date(requested):
    """The day being forecast. Normally tomorrow, Pacific time."""
    if requested:
        return datetime.strptime(requested, "%Y-%m-%d").date()
    return (datetime.now(PACIFIC) + timedelta(days=1)).date()


def choose_table(use_dev):
    """The item ID of the table to write to, and a label for messages.
    Production unless --dev; the dev table's ID comes from the file the dev
    rebuild writes. Returns (item ID, label, problem message)."""
    if not use_dev:
        return AGOL_ITEM_ID, "production table", ""
    try:
        with open(DEV_TABLE_FILE, encoding="utf-8") as handle:
            dev_table = json.load(handle)
    except (OSError, ValueError) as error:
        return "", "", (f"Could not read {DEV_TABLE_FILE}: {error}. Run "
                        f"pipeline/dev_rebuild.py to build the dev table.")
    if not dev_table.get("item_id"):
        return "", "", f"{DEV_TABLE_FILE} has no item_id"
    return dev_table["item_id"], f"dev table {dev_table.get('title', '')}".strip(), ""


def create_web_session():
    """One reusable HTTP session that retries briefly on transient errors."""
    session = requests.Session()
    retry = Retry(total=4, backoff_factor=1.5,
                  status_forcelist=[429, 500, 502, 503, 504],
                  allowed_methods=["GET"])
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


def download_nws_forecast(session, site):
    """Four requests. /points gives this location's forecast URLs and fire
    weather zone; the hourly forecast gives about 156 hourly periods; the
    gridpoint forecast gives rainfall amounts; the alerts endpoint gives
    active watches and warnings for the zone.

    Returns (periods, rainfall blocks, alerts, weather problem, rainfall
    problem, alert problem). Periods is empty, and blocks and alerts are
    None, when their download failed; each problem explains its own
    failure."""
    headers = {"User-Agent": NWS_USER_AGENT, "Accept": "application/geo+json"}

    def get_properties(url):
        response = session.get(url, headers=headers, timeout=30)
        response.raise_for_status()
        return response.json()["properties"]

    def describe(label, error):
        return f"{label} failed: {type(error).__name__}: {error}"

    try:
        point = get_properties(
            f"{NWS_BASE}/points/{site['nws_lat']},{site['nws_lon']}")
    except Exception as error:
        # Neither forecast can be found without this, so one message covers both.
        return [], None, None, describe("NWS request", error), "", ""

    periods, weather_problem = [], ""
    try:
        periods = get_properties(point["forecastHourly"])["periods"]
    except Exception as error:
        weather_problem = describe("NWS request", error)

    rainfall, rainfall_problem = None, ""
    try:
        grid = get_properties(point["forecastGridData"])
        rainfall = read_rainfall_blocks(grid["quantitativePrecipitation"])
    except Exception as error:
        rainfall_problem = describe("NWS rainfall request", error)

    alerts, alert_problem = None, ""
    try:
        zone_id = point["fireWeatherZone"].rstrip("/").rsplit("/", 1)[-1]
        response = session.get(f"{NWS_BASE}/alerts/active",
                               params={"zone": zone_id},
                               headers=headers, timeout=30)
        response.raise_for_status()
        alerts = response.json().get("features", [])
    except Exception as error:
        alert_problem = describe("NWS alerts request", error)

    return periods, rainfall, alerts, weather_problem, rainfall_problem, alert_problem


def parse_duration(text):
    """ISO 8601 duration as NWS writes it: PT6H, PT1H, P1DT6H and so on."""
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", text)
    if not match or text in ("P", "PT"):
        raise ValueError(f"unrecognized NWS duration {text!r}")
    days, hours, minutes = (int(part or 0) for part in match.groups())
    return timedelta(days=days, hours=hours, minutes=minutes)


def read_rainfall_blocks(precipitation):
    """Turn the gridpoint rainfall series into blocks with a start, an end
    and an amount in millimeters. NWS gives each entry's timing as
    '2026-09-16T06:00:00+00:00/PT6H' - a start time and a duration."""
    unit = precipitation.get("uom", "")
    if not unit.endswith(":mm"):
        raise ValueError(f"unexpected rainfall unit {unit!r}")

    blocks = []
    for entry in precipitation.get("values", []):
        start_text, duration_text = entry["validTime"].split("/")
        start = datetime.fromisoformat(start_text)
        blocks.append({"start": start,
                       "end": start + parse_duration(duration_text),
                       "mm": entry.get("value") or 0.0})
    return blocks


def rainfall_window(target_date):
    """The 24 hours the rainfall total covers, starting at
    RAINFALL_WINDOW_START_UTC_HOUR on the target date."""
    start = datetime(target_date.year, target_date.month, target_date.day,
                     RAINFALL_WINDOW_START_UTC_HOUR, tzinfo=timezone.utc)
    return start, start + timedelta(hours=24)


def summarize_rainfall(blocks, target_date):
    """Expected rainfall for the 24-hour window, and when it starts and
    stops. A block that only partly overlaps the window counts for the same
    share of its amount; with the default window start that never happens.

    Returns (summary or None, problem message)."""
    if blocks is None:
        return None, ""          # the download problem is already reported

    window_start, window_end = rainfall_window(target_date)
    pieces = []
    for block in blocks:
        start = max(block["start"], window_start)
        end = min(block["end"], window_end)
        if end <= start:
            continue
        share = (end - start) / (block["end"] - block["start"])
        pieces.append({"start": start.astimezone(PACIFIC),
                       "end": end.astimezone(PACIFIC),
                       "inches": block["mm"] * share / MM_PER_INCH})
    pieces.sort(key=lambda piece: piece["start"])

    covered = sum((piece["end"] - piece["start"] for piece in pieces),
                  timedelta())
    if not pieces:
        return None, "NWS rainfall data does not cover this date"
    problem = ""
    if covered < timedelta(hours=24):
        problem = (f"NWS rainfall data covers only "
                   f"{covered.total_seconds() / 3600:g} of 24 hours")

    total = round(sum(piece["inches"] for piece in pieces), 2)
    wet = [piece for piece in pieces if piece["inches"] > 0]
    has_rain = total > 0 and bool(wet)
    return {
        "total": total,
        "start": wet[0]["start"] if has_rain else None,
        "end": wet[-1]["end"] if has_rain else None,
        "window_start": window_start.astimezone(PACIFIC),
        "window_end": window_end.astimezone(PACIFIC),
        "pieces": pieces,
    }, problem


def select_fire_weather(alerts, target_date):
    """The fire weather alert that matters for the target date: a Red Flag
    Warning if one covers any part of the day, otherwise a Fire Weather
    Watch, otherwise None. Alerts are issued by zone, so this describes the
    site's zone rather than the exact point.

    Returns {"status", "start", "end", "headline"} or None. When the
    alerts could not be fetched, status is "Unavailable" with no times."""
    if alerts is None:
        # The alerts fetch failed, which is different from "no alert". The
        # table and the email show Unavailable rather than a reassuring None.
        return {"status": "Unavailable", "start": None, "end": None,
                "headline": ""}

    day_start = pacific_midnight(target_date)
    day_end = day_start + timedelta(days=1)

    candidates = []
    for alert in alerts:
        properties = alert.get("properties") or {}
        event = properties.get("event")
        if event not in FIRE_WEATHER_EVENTS:
            continue
        if properties.get("status") != "Actual":
            continue
        if properties.get("messageType") == "Cancel":
            continue

        start_text = properties.get("onset") or properties.get("effective")
        end_text = properties.get("ends") or properties.get("expires")
        if not start_text or not end_text:
            continue
        start = datetime.fromisoformat(start_text).astimezone(PACIFIC)
        end = datetime.fromisoformat(end_text).astimezone(PACIFIC)
        if end <= day_start or start >= day_end:
            continue

        candidates.append({"status": event, "start": start, "end": end,
                           "headline": properties.get("headline") or ""})

    if not candidates:
        return None
    # Warning outranks Watch; among equals, the one that starts first.
    candidates.sort(key=lambda c: (FIRE_WEATHER_EVENTS.index(c["status"]),
                                   c["start"]))
    return candidates[0]


def describe_fire_weather(fire_weather):
    """Red Flag Warning, Thu 6 AM to Fri 10 PM - or None, or Unavailable."""
    if fire_weather is None:
        return "None"
    if fire_weather["start"] is None:
        return fire_weather["status"]
    return (f"{fire_weather['status']}, "
            f"{format_rain_time(fire_weather['start'])} to "
            f"{format_rain_time(fire_weather['end'])}")


def select_daytime_hours_for_date(periods, target_date):
    """Keep only the periods that fall on the target date and are flagged as
    daytime, then reduce each one to the handful of values we care about.
    Typically returns about twelve hours, 6 AM through 5 PM."""
    wanted_date = target_date.strftime("%Y-%m-%d")
    hours = []

    for period in periods:
        if period.get("startTime", "")[:10] != wanted_date:
            continue
        if period.get("isDaytime") is not True:
            continue

        humidity = period.get("relativeHumidity") or {}
        rain_chance = period.get("probabilityOfPrecipitation") or {}

        hours.append({
            "time": datetime.fromisoformat(period["startTime"]).astimezone(PACIFIC),
            "temperature": period.get("temperature"),
            "humidity": humidity.get("value"),
            "heat_index": calculate_heat_index(period.get("temperature"), humidity.get("value")),
            "wind": parse_wind_speed(period.get("windSpeed")),
            "wind_text": period.get("windSpeed"),
            "wind_direction": period.get("windDirection") or "",
            "rain_chance": rain_chance.get("value"),
            "conditions": period.get("shortForecast"),
        })

    hours.sort(key=lambda hour: hour["time"])
    return hours


def find_maximum(hours, field, tie_break):
    """Highest value of one field, and the hour it occurred.
    Returns None if the field has no values at all."""
    best = None
    for hour in hours:
        value = hour[field]
        if value is None:
            continue
        if best is None:
            best = hour
        elif value > best[field]:
            best = hour
        elif value == best[field] and tie_break == "latest":
            best = hour

    if best is None:
        return None
    return {"value": best[field], "time": best["time"], "hour": best}


def read_config(path):
    """Load the settings file. Returns (config dict, error message); an
    empty dict means nothing usable was read.

    Expected keys: agol_url, agol_username, agol_password, airnow_api_key.
    agol_url is the plain portal address, e.g. https://www.arcgis.com or
    https://yourorg.maps.arcgis.com - not a /home or service URL."""
    try:
        with open(path, encoding="utf-8") as handle:
            config = json.load(handle)
    except OSError as error:
        return {}, f"Could not read config file {path}: {error.strerror}"
    except ValueError as error:
        return {}, f"Config file {path} is not valid JSON: {error}"

    if not isinstance(config, dict):
        return {}, f"Config file {path} must contain a JSON object"

    return config, ""


def select_airnow_forecast(records, target_date):
    """AirNow now returns several days and several pollutants per day. Keep
    the records for the target date, then take the worst one - the published
    AQI for an area is the highest of its pollutants.

    Returns one record, or None if nothing covers that date."""
    wanted_date = target_date.strftime("%Y-%m-%d")
    for_the_day = [record for record in records
                   if isinstance(record, dict)
                   and record.get("dateValid") == wanted_date]
    if not for_the_day:
        return None

    with_aqi = [record for record in for_the_day
                if isinstance(record.get("aqi"), (int, float))]
    if with_aqi:
        return max(with_aqi, key=lambda record: record["aqi"])

    # Some agencies publish a category with no AQI number.
    return for_the_day[0]


def download_airnow_forecast(session, site, target_date, api_key):
    """Tomorrow's air quality forecast for this location. AirNow publishes
    once a day on no fixed schedule, so an empty result is normal - it
    usually just means the forecast is not out yet, and the message says so.

    Returns (record or None, status, message). Status is OK, Pending or
    Failed. The message is empty only on a clean success.
    """
    if not api_key:
        return None, "Failed", "No AirNow API key"

    parameters = {
        "format": "application/json",
        AIRNOW_AREA_PARAMETER: site["airnow_area_code"],
        "API_KEY": api_key,
    }

    try:
        response = session.get(f"{AIRNOW_BASE}/aq/forecast/current/",
                               params=parameters, timeout=30)
        if response.status_code != 200:
            return None, "Failed", f"AirNow returned HTTP {response.status_code}"
        records = response.json()
    except Exception as error:
        return None, "Failed", (f"AirNow request failed: "
                                f"{type(error).__name__}: {error}")

    if not isinstance(records, list) or not records:
        return None, "Failed", (f"AirNow returned nothing for "
                                f"{site['airnow_area_name']} "
                                f"({site['airnow_area_code']}) - check that the "
                                f"reporting area code is valid")

    record = select_airnow_forecast(records, target_date)
    if record is None:
        return None, "Pending", ("AirNow reached; no forecast published yet for "
                                 f"{target_date.strftime('%Y-%m-%d')}")

    returned_code = record.get("reportingAreaCode")
    returned_name = record.get("reportingArea")

    if (returned_code != site["airnow_area_code"]
            or returned_name != site["airnow_area_name"]):
        return record, "OK", (f"AirNow returned {returned_name} ({returned_code}) "
                              f"instead of {site['airnow_area_name']} "
                              f"({site['airnow_area_code']})")

    return record, "OK", ""


def describe_air_quality(record, status, site):
    """The text the reports show for air quality."""
    if record is None:
        label = "Forecast Pending" if status == "Pending" else "Unavailable"
        return (f'{label} - '
                f'<a href="{site["airnow_link"]}">Check AirNow</a>')

    aqi = usable_aqi(record)
    category = record.get("categoryName")
    pollutant = record.get("parameterName")

    if aqi is None:
        return f"{category} ({pollutant})"
    return f"AQI {aqi} - {category} ({pollutant})"


def assemble_site_result(site, hours, max_temperature, max_heat_index,
                         max_humidity, max_wind, max_rain_chance, rainfall,
                         fire_weather, air_quality, air_quality_status,
                         air_quality_text, problems):
    """Collect one site's numbers into a single dictionary."""
    problem_text = "; ".join(problem for problem in problems if problem)

    if not hours:
        status = "Failed"
    elif air_quality is None or problem_text:
        status = "Partial"
    else:
        status = "Complete"

    return {
        "site": site,
        "status": status,
        "detail": problem_text,
        "hours": hours,
        "max_temperature": max_temperature,
        "max_heat_index": max_heat_index,
        "max_humidity": max_humidity,
        "max_wind": max_wind,
        "max_rain_chance": max_rain_chance,
        "temperature_exceeds": max_temperature is not None
            and max_temperature["value"] >= TEMPERATURE_THRESHOLD,
        "wind_exceeds": max_wind is not None
            and max_wind["value"] >= WIND_THRESHOLD,
        "rainfall": rainfall,
        "rainfall_exceeds": rainfall is not None
            and rainfall["total"] >= RAINFALL_THRESHOLD,
        "air_quality": air_quality,
        "aqi_exceeds": (usable_aqi(air_quality) is not None
            and usable_aqi(air_quality) >= AQI_THRESHOLD),
        "fire_weather": fire_weather,
        "fire_weather_exceeds": (fire_weather is not None
            and fire_weather["status"] in FIRE_WEATHER_EVENTS),
        "air_quality_status": air_quality_status,
        "air_quality_text": air_quality_text,
    }


def build_console_report(results, target_date, tie_break, survey_links):
    """The plain text summary printed on screen. Task Scheduler can redirect
    this to a log file once the script runs unattended."""
    lines = [
        "=" * 68,
        f"  WIN Forecast for {format_date_long(target_date)}",
        f"  thresholds: {describe_thresholds()}",
        f"  peak tie-break: {tie_break}",
        "=" * 68,
    ]

    for result in results:
        lines.append("")
        lines.append(f"{result['site']['label'].upper()}   [{result['status']}]")
        if result["detail"]:
            lines.append(f"  Note:           {result['detail']}")

        if not result["hours"]:
            lines.append("  No weather data available for this date.")
            lines.append(f"  Air Quality:    "
                         f"{strip_html_tags(result['air_quality_text'])}")
            continue

        first_hour = result["hours"][0]["time"]
        last_hour = result["hours"][-1]["time"]
        lines.append(f"  Daytime hours:  {format_time(first_hour)} to "
                     f"{format_time(last_hour)}  ({len(result['hours'])} hours)")

        for label, key, unit, flag in [
            ("Max Temp", "max_temperature", "F", "temperature_exceeds"),
            ("Max Heat Index", "max_heat_index", "F", None),
            ("Max Humidity", "max_humidity", "%", None),
            ("Max Wind", "max_wind", " mph", "wind_exceeds"),
            ("Rain Chance", "max_rain_chance", "%", None),
        ]:
            peak = result[key]
            if peak is None:
                lines.append(f"  {label + ':':<16}not available")
                continue
            warning = ("   *** THRESHOLD EXCEEDED ***"
                       if flag and result[flag] else "")

            inputs = ""
            if key == "max_heat_index":
                inputs = (f"  (from {peak['hour']['temperature']}F, "
                          f"{peak['hour']['humidity']}% humidity)")

            if peak["value"] == 0 or (key == "max_rain_chance"
                                    and peak["value"] <= 5):
                lines.append(f"  {label + ':':<16}{peak['value']}{unit}")
                continue

            lines.append(f"  {label + ':':<16}{peak['value']}{unit} "
                         f"at {format_time(peak['time'])}{inputs}{warning}")

        rain_warning = ("   *** THRESHOLD EXCEEDED ***"
                        if result["rainfall_exceeds"] else "")
        lines.append(f"  {'Rainfall (24h):':<16}"
                        f"{describe_rainfall(result['rainfall'])}{rain_warning}")

        fire_warning = ("   *** THRESHOLD EXCEEDED ***"
                        if result["fire_weather_exceeds"] else "")
        lines.append(f"  {'Fire Weather:':<16}"
                     f"{describe_fire_weather(result['fire_weather'])}{fire_warning}")

        if result["max_temperature"] is not None:
            peak_hour = result["max_temperature"]["hour"]
            lines.append(f"  {'At peak temp:':<16}{describe_wind(peak_hour)}, "
                         f"{peak_hour['humidity']}% humidity, "
                         f"{peak_hour['conditions']}")

        aqi_warning = ("   *** THRESHOLD EXCEEDED ***"
                if result["aqi_exceeds"] else "")
        lines.append(f"  {'Air Quality:':<16}"
                     f"{strip_html_tags(result['air_quality_text'])}{aqi_warning}")

    lines.append("")
    if survey_links["supervisor"]:
        lines.append(f"Supervisor survey: {survey_links['supervisor']}")
        lines.append(f"Staff survey:      {survey_links['staff']}")
    else:
        lines.append("No exceedances - no survey links.")

    lines.append("")
    return "\n".join(lines)


def build_console_hourly_detail(results):
    """Hour-by-hour values for every site, added by --hours, plus the
    rainfall blocks behind each 24-hour total."""
    lines = []
    for result in results:
        if not result["hours"]:
            continue
        lines.append("")
        lines.append(f"{result['site']['label']} - hourly detail")
        lines.append(f"{'Time':>9}  {'Temp':>5} {'Hum':>5} {'Wind':>5} "
                     f"{'Rain':>5}  Conditions")
        for hour in result["hours"]:
            lines.append(
                f"{format_time(hour['time']):>9}  "
                f"{str(hour['temperature']):>5} {str(hour['humidity']):>5} "
                f"{str(hour['wind']):>5} {str(hour['rain_chance']):>5}  "
                f"{hour['conditions']}")

        rainfall = result["rainfall"]
        if rainfall is not None:
            lines.append("")
            lines.append(f"{result['site']['label']} - rainfall blocks, "
                         f"{format_rain_time(rainfall['window_start'])} to "
                         f"{format_rain_time(rainfall['window_end'])}")
            for piece in rainfall["pieces"]:
                lines.append(f"  {format_rain_time(piece['start']):>9} to "
                             f"{format_rain_time(piece['end']):<9}  "
                             f"{piece['inches']:.3f} in")
    lines.append("")
    return "\n".join(lines)


def build_diagnostic_html(results, target_date, tie_break):
    """A full-detail HTML page for inspecting a run: every computed value,
    where it came from, and the hour-by-hour data behind it. This is a 
    working tool; the email itself is built by the Power Automate flow."""

    generated = datetime.now(PACIFIC)
    status_colors = {"Complete": "#1a7f37", "Partial": "#9a6700",
                     "Failed": "#b00020"}

    parts = [
        "<!DOCTYPE html><html><head><meta charset='utf-8'>",
        f"<title>WIN Forecast diagnostics - {target_date}</title><style>",
        "body{font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#222;",
        "     margin:0;padding:24px;background:#f6f7f9;}",
        "h1{color:#003366;font-size:22px;margin:0 0 4px;}",
        ".meta{color:#666;font-size:12px;margin-bottom:20px;}",
        ".site{background:#fff;border:1px solid #dfe3e8;border-radius:6px;",
        "      padding:16px 20px;margin-bottom:18px;}",
        ".site h2{font-size:17px;margin:0 0 10px;display:inline-block;}",
        ".badge{font-size:11px;font-weight:bold;color:#fff;padding:2px 8px;",
        "       border-radius:10px;margin-left:10px;vertical-align:2px;}",
        ".note{background:#fff8e1;border-left:3px solid #d4a017;padding:6px 10px;",
        "      font-size:12px;margin:8px 0;}",
        "table{border-collapse:collapse;margin-top:8px;font-size:13px;}",
        "th,td{border:1px solid #dfe3e8;padding:5px 10px;text-align:left;}",
        "th{background:#eef1f5;font-weight:600;}",
        ".summary td:first-child{font-weight:600;width:150px;}",
        ".hourly td{text-align:right;} .hourly td:last-child{text-align:left;}",
        ".peak{background:#fff3cd;font-weight:bold;}",
        ".over{color:#b00020;font-weight:bold;}",
        ".muted{color:#888;}",
        "</style></head><body>",
        f"<h1>WIN Forecast &mdash; {format_date_long(target_date)}</h1>",
        f"<div class='meta'>Generated {format_date_long(generated.date())} at "
        f"{format_time(generated)} &middot; thresholds "
        f"{html.escape(describe_thresholds())} &middot; "
        f"tie-break: {tie_break}</div>",
    ]

    for result in results:
        color = status_colors.get(result["status"], "#666")
        parts.append("<div class='site'>")
        parts.append(f"<h2>{html.escape(result['site']['label'])}</h2>"
                     f"<span class='badge' style='background:{color};'>"
                     f"{result['status']}</span>")

        if result["detail"]:
            parts.append(f"<div class='note'>{html.escape(result['detail'])}</div>")

        if not result["hours"]:
            parts.append("<p class='muted'>No weather data for this date.</p>")
            parts.append(f"<p>Air quality: {result['air_quality_text']}</p></div>")
            continue

        window = (f"{format_time(result['hours'][0]['time'])} to "
                  f"{format_time(result['hours'][-1]['time'])} "
                  f"({len(result['hours'])} hours)")

        rows = [("Daytime window", window)]
        for label, key, unit, flag in [
            ("Max temperature", "max_temperature", "&deg;F",
             "temperature_exceeds"),
            ("Max heat index", "max_heat_index", "&deg;F", None),
            ("Max humidity", "max_humidity", "%", None),
            ("Max wind", "max_wind", " mph", "wind_exceeds"),
            ("Rain chance", "max_rain_chance", "%", None),
        ]:
            peak = result[key]
            if peak is None:
                rows.append((label, "<span class='muted'>not available</span>"))
                continue
            over = (" <span class='over'>above threshold</span>"
                if flag and result[flag] else "")

            inputs = ""
            if key == "max_heat_index":
                inputs = (f" <span class='muted'>from "
                          f"{peak['hour']['temperature']}&deg;F, "
                          f"{peak['hour']['humidity']}% humidity</span>")

            if peak["value"] == 0 or (key == "max_rain_chance"
                                      and peak["value"] <= 5):
                rows.append((label, f"{peak['value']}{unit}"))
                continue

            rows.append((label, f"{peak['value']}{unit} at "
                                f"{format_time(peak['time'])}{inputs}{over}"))

        rain_text = html.escape(describe_rainfall(result["rainfall"]))
        if result["rainfall_exceeds"]:
            rain_text += " <span class='over'>above threshold</span>"
        rows.append(("Expected rainfall (24 h)", rain_text))

        fire_text = html.escape(describe_fire_weather(result["fire_weather"]))
        if result["fire_weather_exceeds"]:
            fire_text += " <span class='over'>above threshold</span>"
        rows.append(("Fire weather", fire_text))

        if result["max_temperature"] is not None:
            peak_hour = result["max_temperature"]["hour"]
            rows.append(("Conditions at peak",
                         f"{html.escape(str(peak_hour['conditions']))}, "
                         f"{html.escape(describe_wind(peak_hour))}, "
                         f"{peak_hour['humidity']}% humidity"))
        aqi_text = result["air_quality_text"]
        if result["aqi_exceeds"]:
            aqi_text += " <span class='over'>above threshold</span>"
        rows.append(("Air quality", aqi_text))

        parts.append("<table class='summary'>")
        parts.extend(f"<tr><td>{label}</td><td>{value}</td></tr>"
                     for label, value in rows)
        parts.append("</table>")

        peak_times = {result[key]["time"] for key in
                      ("max_temperature", "max_heat_index", "max_humidity", "max_wind", "max_rain_chance")
                      if result[key] is not None}

        parts.append("<table class='hourly'><tr><th>Time</th><th>Temp</th>"
                "<th>Heat index</th><th>Humidity</th><th>Wind</th>"
                "<th>Direction</th><th>Rain</th><th>Conditions</th></tr>")
        for hour in result["hours"]:
            css = " class='peak'" if hour["time"] in peak_times else ""
            parts.append(
                f"<tr{css}><td>{format_time(hour['time'])}</td>"
                f"<td>{hour['temperature']}&deg;F</td>"
                f"<td>{hour['heat_index']}&deg;F</td>"
                f"<td>{hour['humidity']}%</td>"
                f"<td>{hour['wind']} mph</td>"
                f"<td>{html.escape(hour['wind_direction'])}</td>"
                f"<td>{hour['rain_chance']}%</td>"
                f"<td>{html.escape(str(hour['conditions']))}</td></tr>")
        parts.append("</table>")
        parts.append("<p class='muted' style='font-size:11px;'>"
                     "Highlighted rows are hours that produced a daily maximum."
                     "</p></div>")

    parts.append("</body></html>")
    return "\n".join(parts)


# =====================================================================
# The AGOL table row
# =====================================================================

def overall_run_status(results):
    """Complete if every site is, Failed if every site is, else Partial."""
    statuses = {result["status"] for result in results}
    if statuses == {"Complete"}:
        return "Complete"
    if statuses == {"Failed"}:
        return "Failed"
    return "Partial"


def build_site_columns(result):
    """One site's values, keyed by field name without the site prefix."""
    site = result["site"]
    record = result["air_quality"]
    rainfall = result["rainfall"]
    heat = result["max_heat_index"]
    fire = result["fire_weather"]

    def value(peak):
        return None if peak is None else peak["value"]

    def exceeds(peak, flag):
        return None if peak is None else int(flag)

    aqi = usable_aqi(record)

    return {
        "status": result["status"],
        "status_detail": result["detail"][:500] or None,

        "max_temp": value(result["max_temperature"]),
        "max_temp_time": peak_time_text("max_temperature", result["max_temperature"]),
        "max_temp_exceeds": exceeds(result["max_temperature"], result["temperature_exceeds"]),

        "max_heat_index": value(heat),
        "max_heat_index_time": peak_time_text("max_heat_index", heat),
        "heat_index_temp": None if heat is None else heat["hour"]["temperature"],
        "heat_index_humidity": None if heat is None else heat["hour"]["humidity"],

        "max_humidity": value(result["max_humidity"]),
        "max_humidity_time": peak_time_text("max_humidity", result["max_humidity"]),

        "max_wind": value(result["max_wind"]),
        "max_wind_time": peak_time_text("max_wind", result["max_wind"]),
        "max_wind_exceeds": exceeds(result["max_wind"], result["wind_exceeds"]),

        "rain_chance": value(result["max_rain_chance"]),
        "rain_chance_time": peak_time_text("max_rain_chance", result["max_rain_chance"]),

        "expected_rainfall": None if rainfall is None else rainfall["total"],
        "rainfall_exceeds": None if rainfall is None
            else int(result["rainfall_exceeds"]),
        "rainfall_start": (format_rain_time(rainfall["start"])
                           if rainfall and rainfall["start"] else None),
        "rainfall_end": (format_rain_time(rainfall["end"])
                         if rainfall and rainfall["end"] else None),

        "fire_weather_status": fire["status"] if fire else None,
        "fire_weather_start": (format_rain_time(fire["start"])
                               if fire and fire["start"] else None),
        "fire_weather_end": (format_rain_time(fire["end"])
                             if fire and fire["end"] else None),
        "fire_weather_exceeds": (None if fire and fire["start"] is None
                                else int(result["fire_weather_exceeds"])),

        "aqi": aqi,
        "aqi_exceeds": None if aqi is None else int(aqi >= AQI_THRESHOLD),
        "aqi_status": result["air_quality_status"],
        "aqi_category": record.get("categoryName") if record else None,
        "aqi_pollutant": record.get("parameterName") if record else None,
        "aqi_available": 1 if aqi is not None else 0,
        "airnow_area": ((record.get("reportingArea") if record else None)
                        or site["airnow_area_name"]),
        "airnow_area_code": ((record.get("reportingAreaCode") if record else None)
                             or site["airnow_area_code"]),
    }


def build_survey_parameters(results):
    """The survey parameters for the day, one per exceedance, ordered by site
    then category so the same exceedances always give the same links:
    field:prado_heat=Yes&field:fhq_wind=Yes. Empty when nothing is exceeded."""
    parameters = []
    for result in results:
        prefix = result["site"]["survey_prefix"]
        for category, flag in [("heat", "temperature_exceeds"),
                               ("rain", "rainfall_exceeds"),
                               ("wind", "wind_exceeds"),
                               ("aqi", "aqi_exceeds"),
                               ("fire", "fire_weather_exceeds")]:
            if result[flag]:
                parameters.append(f"field:{prefix}_{category}=Yes")
    return "&".join(parameters)


def build_survey_links(parameters):
    """The supervisor and staff survey links, both carrying the same
    parameters, or None for each when nothing is exceeded and no survey is
    needed. The flow treats a supervisor link as "something was exceeded"."""
    if not parameters:
        return {"supervisor": None, "staff": None}
    return {"supervisor": f"{SUPERVISOR_SURVEY_URL}?{parameters}",
            "staff": f"{STAFF_SURVEY_URL}?{parameters}"}


def build_table_row(results, target_date, generated_at, survey_links):
    """Everything for one day as a single dictionary keyed by column name.
    No network access, so it can be checked without touching AGOL."""
    row = {
        "forecast_date": to_epoch_ms(pacific_midnight(target_date)),
        "forecast_date_display": format_date_long(target_date),
        "generated_at": to_epoch_ms(generated_at),
        "run_status": overall_run_status(results),
        "script_version": SCRIPT_VERSION,
        "temp_threshold": TEMPERATURE_THRESHOLD,
        "wind_threshold": WIND_THRESHOLD,
        "rain_threshold": RAINFALL_THRESHOLD,
        "aqi_threshold": AQI_THRESHOLD,
        "survey_url_supervisor": survey_links["supervisor"],
        "survey_url_staff": survey_links["staff"],
    }
    for result in results:
        prefix = result["site"]["key"]
        for name, value in build_site_columns(result).items():
            row[f"{prefix}_{name}"] = value
    return row


# =====================================================================
# ArcGIS Online - plain REST calls through requests, so the script needs
# neither ArcGIS Pro nor the arcgis package.
# =====================================================================

class AgolError(Exception):
    """ArcGIS Online could not be reached, or refused the edit."""


def check_agol_settings(config):
    """The settings the AGOL write needs. Returns an error message naming
    anything missing, or an empty string."""
    required = ["agol_url", "agol_username", "agol_password"]
    missing = [key for key in required if not config.get(key)]
    if missing:
        return f"Config is missing: {', '.join(missing)}"
    return ""


def agol_request(session, url, parameters, referer, method="get"):
    """One ArcGIS REST call, returning the parsed JSON. AGOL reports most
    errors as HTTP 200 with an "error" object, so both kinds are checked.
    Messages name the URL only, never the parameters, so the password and
    token stay out of the log."""
    parameters = dict(parameters, f="json")
    headers = {"Referer": referer}
    try:
        if method == "post":
            response = session.post(url, data=parameters, headers=headers,
                                    timeout=60)
        else:
            response = session.get(url, params=parameters, headers=headers,
                                   timeout=60)
        response.raise_for_status()
        answer = response.json()
    except Exception as error:
        raise AgolError(f"Request to {url} failed: "
                        f"{type(error).__name__}: {error}")

    if isinstance(answer, dict) and "error" in answer:
        error = answer["error"] or {}
        details = "; ".join(str(d) for d in (error.get("details") or []))
        raise AgolError(f"{url} returned error {error.get('code')}: "
                        f"{error.get('message')}"
                        + (f" ({details})" if details else ""))
    return answer


def open_agol_table(session, config, item_id):
    """Sign in to ArcGIS Online and describe the hosted table item_id.
    Returns a dictionary with the table's REST URL, a token, its fields and
    its object ID field name."""
    portal = config["agol_url"].rstrip("/")

    # POST, so the password is never part of a URL.
    sign_in = agol_request(session, f"{portal}/sharing/rest/generateToken", {
        "username": config["agol_username"],
        "password": config["agol_password"],
        "client": "referer",
        "referer": portal,
        "expiration": 60,              # minutes; one run takes far less
    }, portal, method="post")
    token = sign_in.get("token")
    if not token:
        raise AgolError("Sign-in failed: AGOL returned no token")

    # The item record holds the hosted feature service URL.
    item = agol_request(
        session, f"{portal}/sharing/rest/content/items/{item_id}",
        {"token": token}, portal)
    service_url = (item.get("url") or "").rstrip("/")
    if not service_url:
        raise AgolError(f"Item {item_id} has no service URL - check "
                        f"that it is the hosted table, not a view or map")

    # A standalone hosted table is listed under "tables", not "layers".
    service = agol_request(session, service_url, {"token": token}, portal)
    tables = service.get("tables") or []
    if len(tables) != 1:
        raise AgolError(f"Expected 1 table in item {item_id}, "
                        f"found {len(tables)}")

    table_url = f"{service_url}/{tables[0]['id']}"
    description = agol_request(session, table_url, {"token": token}, portal)
    return {
        "url": table_url,
        "token": token,
        "referer": portal,
        "fields": description.get("fields") or [],
        "object_id_field": description.get("objectIdField") or "OBJECTID",
    }


def check_table_fields(table, row):
    """Stop before writing if a column in the row is missing from the
    published table, rather than failing with a vague AGOL error."""
    published = {field["name"].lower() for field in table["fields"]}
    missing = [name for name in row if name.lower() not in published]
    if missing:
        raise AgolError(f"Published table is missing {len(missing)} field(s): "
                        + ", ".join(sorted(missing)))


def find_rows_for_date(session, table, target_date):
    """Object IDs of rows already written for this forecast date, oldest
    first. AGOL stores dates in UTC, so the Pacific day is converted."""
    start = pacific_midnight(target_date).astimezone(timezone.utc)
    end = pacific_midnight(target_date + timedelta(days=1)).astimezone(timezone.utc)

    where = (f"forecast_date >= TIMESTAMP '{start:%Y-%m-%d %H:%M:%S}' "
             f"AND forecast_date < TIMESTAMP '{end:%Y-%m-%d %H:%M:%S}'")

    answer = agol_request(session, f"{table['url']}/query", {
        "where": where,
        "returnIdsOnly": "true",
        "token": table["token"],
    }, table["referer"])
    return sorted(answer.get("objectIds") or [])


def write_row_to_agol(session, config, item_id, row, target_date):
    """Add the day's row, or overwrite it if this date was already written.
    Returns a message describing what happened; raises AgolError on failure."""
    table = open_agol_table(session, config, item_id)
    check_table_fields(table, row)
    existing = find_rows_for_date(session, table, target_date)

    attributes = dict(row)
    if existing:
        attributes[table["object_id_field"]] = existing[-1]
        edit_type, result_key, verb = "updates", "updateResults", "Updated"
    else:
        edit_type, result_key, verb = "adds", "addResults", "Added"

    # POST: the row is too long for a URL, and a failed edit must not be
    # retried automatically (the session only retries GETs).
    answer = agol_request(session, f"{table['url']}/applyEdits", {
        edit_type: json.dumps([{"attributes": attributes}]),
        "token": table["token"],
    }, table["referer"], method="post")

    outcome = (answer.get(result_key) or [{}])[0]
    if not outcome.get("success"):
        error = outcome.get("error") or {}
        raise AgolError(f"AGOL rejected the edit: {error.get('code')} "
                        f"{error.get('description')}")

    message = f"{verb} row {outcome.get('objectId')} for {target_date}"
    if len(existing) > 1:
        message += f" (note: {len(existing)} rows exist for this date)"
    return message


def save_file(path, text):
    """Write one file and say so."""
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    print(f"Saved {path}")


# =====================================================================
# main
# =====================================================================

def main():
    arguments = parse_arguments()
    target_date = determine_target_date(arguments.date)

    # --date is for testing: it may write to the dev table, never production.
    if arguments.date and not arguments.no_write and not arguments.dev:
        print(f"Refusing to write a row for {target_date} to production: --date "
              f"is for testing, so add --dev or --no-write, or drop --date.")
        sys.exit(1)

    item_id, table_label, table_problem = choose_table(arguments.dev)
    if table_problem:
        print(f"Stopped: {table_problem}")
        sys.exit(1)
    
    generated_at = datetime.now(PACIFIC)
    session = create_web_session()

    config, config_problem = read_config(arguments.config)
    api_key = config.get("airnow_api_key", "")

    if config_problem:
        print(f"Warning: {config_problem}")
    if not api_key:
        print("Warning: no airnow_api_key in config - air quality will be "
              "reported as unavailable for all sites.")

    print(f"Collecting forecast data for {format_date_long(target_date)}...")

    results = []
    for site in SITES:
        print(f"  {site['label']}...")
        try:
            periods, rainfall_blocks, alerts, weather_problem, \
                rainfall_problem, alert_problem = \
                download_nws_forecast(session, site)
            hours = select_daytime_hours_for_date(periods, target_date)
            rainfall, coverage_problem = summarize_rainfall(rainfall_blocks,
                                                            target_date)
            fire_weather = select_fire_weather(alerts, target_date)

            max_temperature = find_maximum(hours, "temperature", arguments.tie_break)
            max_heat_index = find_maximum(hours, "heat_index", arguments.tie_break)
            max_humidity = find_maximum(hours, "humidity", arguments.tie_break)
            max_wind = find_maximum(hours, "wind", arguments.tie_break)
            max_rain_chance = find_maximum(hours, "rain_chance", arguments.tie_break)

            air_quality, air_status, air_problem = download_airnow_forecast(
                session, site, target_date, api_key)
            air_quality_text = describe_air_quality(air_quality, air_status, site)

            results.append(assemble_site_result(
                site, hours, max_temperature, max_heat_index, max_humidity,
                max_wind, max_rain_chance, rainfall, fire_weather,
                air_quality, air_status, air_quality_text,
                [weather_problem, rainfall_problem, coverage_problem,
                 alert_problem, air_problem]))
        except Exception as error:
            # A site that fails unexpectedly must still produce a result, so
            # the run writes a row and the workflow can tell "bad data" from
            # "script never ran".
            print(f"    unexpected failure: {type(error).__name__}: {error}")
            results.append(assemble_site_result(
                site, [], None, None, None, None, None, None, None, None,
                "Failed", describe_air_quality(None, "Failed", site),
                [f"Unexpected failure: {type(error).__name__}: {error}"]))

    survey_parameters = build_survey_parameters(results)
    survey_links = build_survey_links(survey_parameters)

    console_report = build_console_report(results, target_date,
                                          arguments.tie_break, survey_links)
    if arguments.hours:
        console_report += build_console_hourly_detail(results)

    print()
    print(console_report)

    if arguments.out:
        save_file(arguments.out, build_diagnostic_html(
            results, target_date, arguments.tie_break))

    # Written even when sites failed - the row's status fields are how the
    # workflow finds out.
    row = build_table_row(results, target_date, generated_at, survey_links)
    write_failed = False

    if arguments.no_write:
        print(f"Table row (not written to the {table_label}; omit --no-write "
              f"to save it):")
        for name, value in row.items():
            print(f"  {name:<40}{value}")
    else:
        settings_problem = config_problem or check_agol_settings(config)
        if settings_problem:
            print(f"Not written to AGOL: {settings_problem}")
            write_failed = True
        else:
            try:
                print(f"{write_row_to_agol(session, config, item_id, row, target_date)} "
                      f"in the {table_label}")
            except Exception as error:
                print(f"Not written to the {table_label}: "
                      f"{type(error).__name__}: {error}")
                write_failed = True

    if write_failed or any(result["status"] == "Failed" for result in results):
        sys.exit(1)


if __name__ == "__main__":
    main()