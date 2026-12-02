# Notes for Claude

Project context for working in this repo. The full design record is in
`docs/design-decisions.md`; keep it updated when decisions change.

WIN Forecast is the Python half of WIN (Weather Incident Notification): a
script that runs once a day on the GIS server, pulls tomorrow's forecast for
three field sites from the National Weather Service and AirNow, and writes
one row to a hosted table in ArcGIS Online. A Power Automate flow reads that
row at 1:30 PM and emails supervisors. The WIN Dashboard (a separate repo,
`Tom-OCWD/WIN`) is a JavaScript app that will read the same table.

## Working agreement

- Each piece of work goes on its own branch (feature/<name>). Tom pulls the
  branch, tests locally, and gives feedback; we iterate on the same branch.
  When Tom approves ("merge it"), Claude merges to `main` (fast-forward) and
  pushes.
- Tom is experienced in Python and C#. Keep the script readable: `main()`
  calls each step in order, steps don't call each other, so the sequence in
  `main()` is the outline of the program.
- When showing code in conversation, show it inline in the reply.
- After each round: what changed, what to test, the git commands, and
  anything decided on Tom's behalf.
- Scripts that change ArcGIS Online run on Tom's machine. Claude never holds
  ArcGIS or AirNow credentials and never asks for the config file.
- Git: push new branches with `-u` and confirm with `git ls-remote origin
  <branch>`. If the repo is "not found", the Claude GitHub app has lost
  access; ask Tom to re-check it.
- Keep this file and `docs/design-decisions.md` current in the same commit as
  the change.

## Two kinds of script

- **The daily job** (`forecast/win_forecast.py`) runs unattended from Task
  Scheduler, so it reads stored credentials from `C:\GISConfig\WIN\WIN_Config.json`
  (keys: `agol_url`, `agol_username`, `agol_password`, `airnow_api_key`).
  Plain REST through `requests`; needs only `requests` and `tzdata`, not
  ArcGIS Pro or the arcgis package. Bump `SCRIPT_VERSION` when calculation
  logic or the row's contents change; each row records it.
- **Pipeline scripts** (`pipeline/`) build tables from the spec. A person
  runs them, in the ArcGIS Pro Python environment (arcgis, yaml); they sign
  in as OCWDPub, ask for the password each run and store nothing.

## Layout

- `forecast/win_forecast.py`: the daily job. Settings (thresholds, sites,
  AirNow reporting areas, survey URLs, production item ID) at the top.
  `--dev` writes to the dev table instead, found from
  `forecast/dev_table.json`; `--date` may write only with `--dev`.
- `flows/win_forecast_flow/`: the Power Automate flow, as an unzipped,
  pretty-printed export: the one flow definition. `flows/pack_flow.py` zips
  it for import; `--dev` packs the test copy "WIN Forecast (DEV)" (dev table,
  emails only Tom, manual trigger, [DEV] subjects), generated, never edited
  in Power Automate; `--unpack` brings a newer export into the repo. The
  production pack refuses while the flow still reads `HIP_Forecast`.
- `spec/win_forecast.yaml`: the forecast table (single source of truth).
  `record_fields` once per row; `site_fields` repeated per site as
  `<site key>_<name>`. Field order is column order.
- `pipeline/win_spec.py`: reads and checks the spec, expands the site fields,
  builds the ArcGIS Online table JSON. `python pipeline/win_spec.py` prints
  the expanded field list.
- `pipeline/dev_rebuild.py`: rebuilds the dev table (`--check` first). Works
  only in the WIN_DEV folder on items titled `WIN_DEV_Forecast...` and tagged
  WIN_DEV; refuses anything tagged WIN_PROD. Writes `forecast/dev_table.json`
  (committed by Tom after each rebuild).
- `pipeline/settings.yaml`: portal, sign-in account, dev names, dev sharing.
- `docs/`: design decisions; the kickoff guide (written for web apps; the
  spec, pipeline and loop sections apply here).
- Schema changes: edit the spec, check it (`python pipeline/win_spec.py` or
  `dev_rebuild.py --check`), rebuild dev. The production table is never
  rebuilt; changing it is a separate, non-destructive step (not built yet).

## Testing

- Claude can syntax-check (`python -m py_compile`) and test pure functions
  with made-up data, but can't reach NWS, AirNow or ArcGIS Online from its
  workspace. Tom runs `python forecast/win_forecast.py --no-write` for a dry
  run against live data.
- `--dev` writes to the dev table, so a real write can be tested without
  touching production. `--date` writes only with `--dev`.
