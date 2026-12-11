# Real data, generated data and how Tiepoint tells them apart

Many Tiepoint features read real imagery from Microsoft Planetary Computer (Sentinel-2,
Landsat, Sentinel-1, Copernicus DEM). Earlier versions quietly answered with generated
numbers whenever that read failed, and some features only ever generate example data.
A generated answer that looks like a measurement is the worst outcome for a survey tool,
so this is now explicit.

## What happens now

- **Real data could not be read.** The request fails with HTTP 503 and a JSON body
  `{"detail": "...", "code": "data_unavailable", "source": "..."}` that says what could not
  be read. A scene search that finds nothing returns an empty list instead of made-up scene
  IDs. Exports fail with the same reason in the job message.
- **Features that only simulate** keep working, and every response carries the headers
  `X-Tiepoint-Data: simulated` and `X-Tiepoint-Data-Notice: <what and why>`. The web app
  shows a notice when it sees them. Exported files carry `TIEPOINT_DATA` tags.
- **Map tiles** drawn by the old synthetic renderer are still stamped "SIMULATED" in the
  image itself.

## Demo and offline mode

Set `GIOS_ALLOW_SYNTHETIC_DATA=true` to bring back the generated stand-ins (for demos, or
working without network). Responses that use them carry `X-Tiepoint-Data:
synthetic-fallback`. The test suite runs in this mode because it runs offline;
`tests/test_provenance.py` and `tests/test_cog_exports.py` cover the default.

## For developers

Use `app.core.provenance`:

- `synthetic_fallback(source, reason)` right before generating data in place of real data.
  It raises `DataUnavailableError` (turned into the 503) unless demo mode is on.
- `mark_simulated(source, reason)` in a feature that has no real data source yet.

Known simulator-only areas still to replace with real processing: InSAR velocity, hazard
contours, multi-year trend rasters, and the loaders for SAR, HLS, thermal, aquatic,
topographic, unmixing, true-ortho, bathymetry and evapotranspiration cubes. Several analysis
endpoints also compute from default reflectance values when none are given; those are not
labelled yet.
