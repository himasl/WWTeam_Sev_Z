# Open-Meteo weather data for the Yana corridor

## Download record

- Download date: **2026-12-05 UTC (fact)**.
- Provider: [Open-Meteo Historical Weather API](https://open-meteo.com/en/docs/historical-weather-api).
- Source reanalysis: ERA5 for daily air temperature, precipitation, snowfall and wind; ERA5-Land is stored separately for snow depth.
- Requested interval: **2003-01-01 through 2026-11-30 (fact of request)**. This contains **23 complete calendar years (2003–2025)** plus a partial 2026 record. The API returns **8,735 daily slots per location**; all requested variables are non-null through **2026-11-29**, while **2026-11-30 is null at all locations**.
- Timezone: UTC/GMT; daily aggregates follow this timezone.
- The dates and values are reanalysis, not observations at the hydrological posts and not forecasts available to dispatchers on those dates.

## Files and variables

### `open_meteo_era5_daily_2003-2026.json`

Three-location response from ERA5, daily resolution:

| API field | Unit | Meaning |
|---|---|---|
| `temperature_2m_mean` | °C | Daily mean 2 m air temperature |
| `precipitation_sum` | mm | Daily precipitation total |
| `snowfall_sum` | cm | Daily snowfall total |
| `wind_speed_10m_max` | km/h | Daily maximum 10 m wind speed |

API URL:

<https://archive-api.open-meteo.com/v1/archive?latitude=69.995918%2C71.442054%2C70.5682327&longitude=135.560194%2C136.163677%2C134.9839242&start_date=2003-01-01&end_date=2026-11-30&daily=temperature_2m_mean%2Cprecipitation_sum%2Csnowfall_sum%2Cwind_speed_10m_max&timezone=UTC&models=era5>

### `open_meteo_era5_land_snow_depth_daily_2003-2026.json`

Three-location ERA5-Land response, daily `snow_depth_mean` in metres. It is intentionally a separate file/model: a probe of ERA5 snow depth returned null values, while ERA5-Land returned snow-depth values. Do not silently merge the ERA5-Land feature into ERA5 as if they were the same product.

API URL:

<https://archive-api.open-meteo.com/v1/archive?latitude=69.995918%2C71.442054%2C70.5682327&longitude=135.560194%2C136.163677%2C134.9839242&start_date=2003-01-01&end_date=2026-11-30&daily=snow_depth_mean&timezone=UTC&models=era5_land>

The JSON retains each API response's returned grid coordinates, elevation, units and daily values. For both files, the final requested date is null across all locations; no value was imputed.

## Locations

| Location | Requested coordinate (latitude, longitude) | Basis | ERA5 returned grid | ERA5-Land returned grid |
|---|---|---|---|---|
| Усть-Куйга | 69.995918, 135.560194 (**fact: existing project request coordinate**) | Existing `data/yana/stage9/weather_reanalysis.json` | 70.0, 135.5 | 70.0, 135.6 |
| Нижнеянск | 71.442054, 136.163677 (**fact: existing project request coordinate**) | Existing `data/yana/stage9/weather_reanalysis.json` | 71.5, 136.25 | 71.40001, 136.20001 |
| Северный | 70.5682327, 134.9839242 (**fact: OSM locality coordinate; proxy, not a post coordinate**) | [OpenStreetMap node 3292337352](https://www.openstreetmap.org/node/3292337352), tagged `place=locality`. Use as a proxy was approved by the user. | 70.5, 135.0 | 70.600006, 135.0 |

The API selects model grid cells; returned grid coordinates can differ from requested coordinates. The Северный point is not confirmed as the RЕЧ-22 measurement post or sounding point and must remain labelled **proxy / допущение**.

## Sources, licence and attribution

- Open-Meteo API data: [CC BY 4.0](https://open-meteo.com/en/licence). Attribution: “Weather data by [Open-Meteo.com](https://open-meteo.com/)”; changes include location selection, UTC daily aggregation and separate ERA5-Land snow-depth data. The free API terms are for non-commercial use.
- Underlying reanalysis: Copernicus Climate Change Service (C3S), ECMWF [ERA5](https://climate.copernicus.eu/climate-reanalysis) and ERA5-Land; see the [C3S data licence](https://object-store.os-api.cci2.ecmwf.int/cci2-prod-catalogue/licenses/licence-to-use-copernicus-products/licence-to-use-copernicus-products_b4b9451f54cffa16ecef5c912c9cebd6979925a956e3fa677976e0cf198c2c18.pdf).
- Северный proxy coordinate: OpenStreetMap contributors, [ODbL 1.0](https://www.openstreetmap.org/copyright).

## Integrity and limitations

| File | SHA-256 |
|---|---|
| `open_meteo_era5_daily_2003-2026.json` | `423ea4a1c050ad19a209191f9e2a018f64a8a688c334b08216eb133271e19804` |
| `open_meteo_era5_land_snow_depth_daily_2003-2026.json` | `b6cd20df723c38a492f5b156edefa9dc62cf2b8d6b443e87dd1ddf97c66de2cc` |

The project ice audit found **19 sparse records across 6 calendar years (facts of the audit)**, all marked `calibration_eligible=false`; these are not 3 complete labelled seasons. Therefore no ice classifier was trained, no probability was connected to the transport adapter, and no ML-based river-vs-road demo was run. The existing temperature degree-day method remains a scenario method, not a validated classifier.
