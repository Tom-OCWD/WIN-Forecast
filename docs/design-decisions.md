# WIN Forecast design decisions

What was decided and why. Items marked **Open** are waiting on other people
or a later step; the script uses the stated default until they're settled.

Started as HIP (Heat Illness Prevention) in September 2026; renamed WIN
(Weather Incident Notification) in November 2026. This repo starts fresh in
December 2026: the earlier history stays in the Azure DevOps repo, because
it contains a committed copy of the config file.

## How it fits together

1. **The daily job** (`forecast/win_forecast.py`) runs on the GIS server from
   Task Scheduler before 1:30 PM. It reads tomorrow's forecast for three
   sites and writes **one row per forecast date** to the forecast table in
   ArcGIS Online, overwriting that date's row if it runs again.
2. **The Power Automate flow** ("WIN Forecast (AGOL)", `flows/`) runs at
   1:30 PM, finds tomorrow's row by `forecast_date_display`, builds the HTML
   email and sends it. It does no weather logic: everything it shows comes
   from the row.
3. **The WIN Dashboard** (separate repo `Tom-OCWD/WIN`, a mockup so far) will
   read the same table to show which staff acknowledged a day's notification.
   The forecast table belongs to this repo; the dashboard treats it as
   someone else's table.

Splitting the work this way means the email can't be wrong in a way the
table isn't, the table keeps a history of every forecast, and a failed run
is visible (no row, or a row with a Failed status) rather than silent.

## Sites

| Site | Key | Survey prefix | AirNow reporting area |
|---|---|---|---|
| Prado Basin | `prado` | `prado` | Norco and Corona (ca154) |
| Anaheim | `anaheim` | `fhq` (Field Headquarters) | Central Orange (ca148) |
| Fountain Valley | `fountain_valley` | `fv` | N Coastal Orange (ca150) |

- NWS coordinates are rounded to 4 decimal places (more gives a 301).
- **Fountain Valley's air quality comes from N Coastal Orange on purpose.**
  Its own location resolves to Central Orange, the same as Anaheim, but the
  site was chosen to represent coastal conditions. Don't "correct" it.
- AirNow is queried by reporting area code, not by coordinates, so the area
  is a deliberate choice. A mismatch between the requested and returned area
  is reported in the site's status detail.

## What is reported, and from where

All values are for **daytime hours of the forecast date** (the NWS hourly
periods flagged as daytime, normally 6 AM to 5 PM Pacific), except rainfall.

- **Max temperature, max humidity, max wind, rain chance:** the highest
  hourly value, from the NWS hourly forecast. When the maximum repeats, the
  **earliest** hour wins (`TIE_BREAK`; the original flow used the latest).
- **Wind** uses the high end of a range ("10 to 15 mph" counts as 15), since
  the threshold is a safety limit.
- **Heat index:** computed per hour from temperature and humidity (NOAA
  Rothfusz regression with its two adjustments; Steadman below ~80 F), then
  the daily maximum. Shown for information; **no threshold**.
- **Rain chance:** the time is left out when the chance is 5% or less, so a
  flat 2% day doesn't read as "most likely at 6 AM".
- **Expected rainfall:** the 24-hour total from the NWS gridpoint forecast
  (`quantitativePrecipitation`, mm converted to inches). The window starts at
  06 UTC on the forecast date, which is 11 PM the evening before in summer
  and 10 PM in winter, so its edges line up with the NWS 6-hour blocks.
  Start and end are the first and last blocks with measurable rain.
- **Fire weather:** any Red Flag Warning or Fire Weather Watch from the NWS
  alerts feed covering any part of the forecast date, for the site's fire
  weather zone (from the NWS point lookup). A Warning outranks a Watch. If the
  alerts can't be fetched, the status is **Unavailable**, never a reassuring
  "None".
- **Air quality:** the AirNow forecast for the site's reporting area
  (`/aq/forecast/current/`, the endpoint that replaced the legacy lat/long
  service retired September 30, 2026). The reported AQI is the highest of
  the pollutants forecast for that date. AirNow publishes once a day on no
  fixed schedule, so "not published yet" is reported as **Pending**, not
  Failed.

## Thresholds and exceedances

| Category | Threshold | Survey category |
|---|---|---|
| Heat (max temperature) | 95 F | `heat` |
| Rain (expected rainfall) | 1 inch | `rain` |
| Wind (max wind) | 20 mph | `wind` |
| Air quality (AQI) | 120 | `aqi` |
| Fire weather | any Red Flag Warning or Fire Weather Watch | `fire` |

- "At or above" the threshold counts. Thresholds are constants at the top of
  the script and are written to every row, so the history records what was
  applied each day.
- Each `*_exceeds` field is 1 or 0, or **null when the value couldn't be
  checked**, so "no exceedance" and "couldn't look" stay distinguishable.
- On a day with any exceedance the row carries the survey link (below); on
  other days it is null. The flow uses the link's presence as the exceedance
  flag.

## Survey links

- Two links on exceedance days (script 1.6, December 2026; before that one
  Survey123 link in `survey_url`):
  - `survey_url_supervisor`: https://www.ocwd.com/win/survey/supervisor
  - `survey_url_staff`: https://www.ocwd.com/win/survey/staff (supervisors
    copy it into an email or text for their crew)
- Both carry the **same** parameters, built once: one
  `field:<prefix>_<category>=Yes` per exceedance, ordered by site then
  category, e.g. `?field:prado_heat=Yes&field:fhq_wind=Yes`. Field names are
  lowercase; `Yes` is capitalized. All 15 set gives a link of about 330
  characters (fields are 500).
- Both are null on days with no exceedance. The flow treats a supervisor link
  as "something was exceeded".

## Status and failures

- Each site's status is **Complete**, **Partial** (some source failed or air
  quality isn't published) or **Failed** (no weather data). The run's status
  rolls up the three. Status detail explains every problem.
- A site that fails unexpectedly still produces a result, so a row is always
  written and the flow can tell "bad data" from "script never ran".
- The script exits with code 1 if the write failed or any site Failed, so
  Task Scheduler shows the run as failed.

## Table

- One wide row per forecast date: 10 run-level fields (including the survey
  link) and 32 fields per site with the site key as prefix
  (`prado_max_temp`, ...), 106 in all.
- Peak times are text ("2:00 PM", or "Wed 5 AM" where the day matters), not
  dates, because they're only ever displayed.
- Dates: `forecast_date` is Pacific midnight of the forecast date stored as
  UTC; `forecast_date_display` ("Thursday, October 22, 2026") is what the
  flow matches on, so it never converts epoch milliseconds.
- **Built from the spec** (`spec/win_forecast.yaml`, December 2026), not by
  hand. The spec lists the run-level fields once and the per-site fields
  once; the reader repeats the site fields for each site. Indexes on
  `forecast_date` and `forecast_date_display`, which the script and flow
  query on. Every field is nullable.
- The production table in use today (`HIP_Forecast`) was built the old way,
  from a file geodatabase published in Pro; it has the same fields except
  the single `survey_url`. It's replaced at go-live (Plan step 5).

## Pipeline

- `pipeline/dev_rebuild.py` deletes and recreates the **dev** table
  (`WIN_DEV_Forecast`, empty) in the `WIN_DEV` folder, signed in as
  **OCWDPub** (password asked each run). It reads the new table back and
  stops if any field is missing, extra or out of order.
- **Safety:** it deletes only items in `WIN_DEV`, owned by the account,
  tagged `WIN_DEV` and titled `WIN_DEV_Forecast...`, and stops if anything is
  tagged `WIN_PROD`. The longer prefix is deliberate: the WIN Dashboard repo
  may keep its own dev items in the same folder, and neither rebuild may
  delete the other's.
- Editing (Create, Update, Query, Delete) is on from creation, so there's no
  "enable editing" hand step as with Pro publishing.
- After a rebuild Tom commits `forecast/dev_table.json`, which tells
  `win_forecast.py --dev` where the dev table is.
- **Open:** whether the dev table needs sharing (`dev_sharing` in
  settings.yaml). Not needed if the forecast script's config account is
  OCWDPub; otherwise share with a group that account is in.

## The email (flow)

- Every day to the every-day list; on exceedance days also to the
  exceedance-only list (To and CC each have both lists, in the flow's
  `Recipient_Settings` block; `union()` removes duplicates). One send action.
- Exceedance days: subject prefixed "ACTION REQUIRED — ", importance High,
  and above the table a red "⚠ Action required:" line with the supervisor
  survey link, then "Staff Survey Link (Right click link and choose Copy
  Hyperlink, then send to your staff in e-mail or text.)" with "Staff Survey Link" as the link, matching the supervisor
  line in size and style of link (the full address was tried first and found too cluttered); a
  sentence after the table.
  Exceeded cells have a red background. The flow's exceedance flag is
  `survey_url_supervisor` being non-empty.
- Unavailable or missing values show grey with a notice above the table.
- Subject: "WIN Forecast for Thursday, November 5, 2026".
- If no row exists for tomorrow, or the flow fails, IT gets an alert email.

- **Testing:** `pack_flow.py --dev` builds "WIN Forecast (DEV)" from the same
  definition: reads the dev table, emails only Tom (alerts too), [DEV] in
  every subject, manual trigger. Imported once as a new flow; re-packed and
  re-imported (update) after each flow change. The production flow is never
  edited by hand either: change the repo, then import.
- The production package refuses to build while the flow still reads
  `HIP_Forecast` (no `survey_url_supervisor` field, so the flow would silently
  never see an exceedance). The flow change goes live with the new table.

## Technical choices

- **AGOL writes use plain REST** (`generateToken`, `applyEdits`) through
  `requests`, not the arcgis package, so the server needs no ArcGIS Pro. (The
  arcgis package also rebinds `datetime` in the calling module, a known
  Esri bug.)
- **Credentials** live in `C:\GISConfig\WIN\WIN_Config.json` on the server,
  outside the repo: `agol_url`, `agol_username`, `agol_password`,
  `airnow_api_key`. `--config` points elsewhere for testing.
- `--date` is for testing: it writes only with `--dev` (to the dev table),
  never to production.
- `--dev` writes to the dev table instead of production. Its item ID comes
  from `forecast/dev_table.json`, which the dev rebuild writes; the
  production item ID is `AGOL_ITEM_ID` in the script.
- The script signs in as **intern4ocwd** (the config file's
  `agol_username`), not the table owner, so the dev table is shared with the
  organization (`dev_sharing` in pipeline/settings.yaml).

## Plan (December 2026)

1. **Repo set up** from the current files, renamed to WIN. (Done.)
2. **Spec and pipeline:** (Done.) `spec/win_forecast.yaml` and a dev rebuild ported
   from ONRRS; build the table in `WIN_DEV`.
3. **Two survey links** in the script (fields `survey_url_supervisor`,
   `survey_url_staff`), writing to the dev table. (Done.) Script 1.6
   must not go on the server before step 5: the production table it would
   write to has no fields for the two links yet.
4. **Flow:** the two-link headline, tested against dev with the
   "WIN Forecast (DEV)" copy. (This branch.)
5. **Go live:** production table (service named plain `WIN`), history
   copied across, script 1.6 and the flow repointed, `HIP_Forecast` retired.

## Open

- **Survey redirect check:** paste a 15-parameter link into a browser and
  see every field set to Yes on both forms (www.ocwd.com may redirect).
- **The script's account.** It signs in as intern4ocwd. An intern's account
  can be disabled when the intern leaves, which would stop the daily row
  silently until someone noticed the alert email. Worth moving to a service
  account (OCWDPub, or one made for this) before or at go-live, and owning
  the production table with it.
- **Rotate credentials.** The Azure DevOps history contains the config file
  (commit `a9e8642`): change the AGOL password and AirNow key if that repo's
  access isn't narrow enough.
- **Heat index threshold:** none yet; heat index often exceeds the air
  temperature enough to matter (e.g. 94 F feeling like 101 F).
- **Rainfall window:** the total runs from 11 PM the evening before; the
  project manager may prefer working hours only.
- **Server renames** when this version is deployed: config folder
  `C:\GISConfig\HIP\` to `C:\GISConfig\WIN\` (and the file to
  `WIN_Config.json`), the Task Scheduler job to run
  `forecast\win_forecast.py`.
