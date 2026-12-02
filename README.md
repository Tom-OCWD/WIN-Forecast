# WIN Forecast

The forecast half of WIN (Weather Incident Notification). Once a day,
`forecast/win_forecast.py` pulls tomorrow's forecast for Prado Basin, Anaheim
and Fountain Valley from the National Weather Service and AirNow and writes
one row to a hosted table in ArcGIS Online. At 1:30 PM a Power Automate flow
reads the row and emails supervisors; on days when anything exceeds a
threshold, the email carries links to the supervisor and staff surveys.

```
python forecast/win_forecast.py              run and write the row
python forecast/win_forecast.py --no-write   dry run, print only
python forecast/win_forecast.py --help       all options
```

Needs Python 3.9+ with `requests` and `tzdata`, and a config file at
`C:\GISConfig\WIN\WIN_Config.json` (never committed). See `CLAUDE.md` for
the layout and `docs/design-decisions.md` for how and why it works.
