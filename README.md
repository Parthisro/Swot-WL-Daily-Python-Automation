# SWOT Reservoir Water-Level Daily Automation

Automatically extracts water surface elevation (WSE) from NASA SWOT satellite data (`SWOT_L2_HR_PIXC_D`, Version D) for 155 Indian reservoirs. Runs daily on GitHub Actions. No Google Colab or Google Drive needed.

## How it works

1. GitHub Actions starts the workflow on a daily schedule (or manually).
2. `main.py` logs in to NASA Earthdata using GitHub Secrets.
3. The 6 shapefile parts are merged in memory into one reservoir layer.
4. For each reservoir, SWOT granules from the last 30 days are searched using its pass and tile number.
5. Granules already in the reservoir's CSV are skipped. Only new ones are downloaded.
6. Each new granule is quality-filtered, clipped to the reservoir polygon, and WSE statistics are computed. The downloaded `.nc` file is deleted after processing.
7. New rows are appended to `output/<RESERVOIR>_water_level.csv`. Duplicates are removed and rows are sorted by date.
8. If any CSV changed, the workflow commits and pushes it. If nothing changed, no commit is made.
9. The run log is saved as an artifact (`run-log`, kept 14 days).

## Repository structure

```text
Swot-WL-Daily-Python-Automation/
├── main.py                          # Full processing script
├── requirements.txt                 # Python dependencies
├── README.md
├── input/
│   ├── reservoir_shapefile/         # Shapefile split in 6 parts (GitHub 25 MB upload limit)
│   │   └── Reservoir_Part_01 ... 06 (.shp .shx .dbf .prj .cpg)
│   └── Swot_tile_pass_no.csv        # Reservoir index -> SWOT pass and tile
├── output/
│   └── <RESERVOIR>_water_level.csv  # One CSV per reservoir (history + new data)
└── .github/workflows/daily-run.yml  # Schedule and automation
```

## Output CSV columns

`CSV_Row, Index, reservoir, date, cycle, pass, tile, version, mean_wse, median_wse, std_wse, min_wse, max_wse, n_points, filename`

## Schedule

- Cron: `17 0 * * *` = 00:17 UTC = 05:47 AM IST.
- GitHub cron uses UTC (IST = UTC + 5:30).
- GitHub may delay scheduled runs by up to a few hours at busy times. This is normal.
- Manual run: **Actions > Daily SWOT Python Automation > Run workflow**.
- Typical run time: about 7 to 8 minutes.

## Setup (one time)

1. **Secrets:** Settings > Secrets and variables > Actions > New repository secret. Add:
   - `EARTHDATA_USERNAME`
   - `EARTHDATA_PASSWORD`
2. **Write permission:** the workflow file already has `permissions: contents: write`. If pushes fail, check Settings > Actions > General > Workflow permissions > Read and write.
3. Never put passwords in code or commit them to the repo.

## Key settings in `main.py`

| Setting | Value | Meaning |
|---|---|---|
| `start_date` | today minus 30 days | Rolling search window. Catches late-published granules. |
| `end_date` | tomorrow (UTC) | Grows automatically each day. |
| `SHP_PARTS_GLOB` | `input/reservoir_shapefile/Reservoir_Part_*.shp` | Expects exactly 6 parts. |
| `OUT_CSV_FOLDER` | `output` | Where reservoir CSVs are saved. |

## Notes

- The merged shapefile gives 156 features. This was checked against the original shapefile.
- The `FutureWarning` from `earthaccess` and the Node.js deprecation warning are harmless.
- If a reservoir shows `NEW scenes: 0`, no new granule has been published yet. It will be picked up on a later run.
- If the workflow is down for more than 30 days, older scenes are missed. Raise the 30-day window in `main.py` if needed.

## Limits

- Private repo free tier: 2,000 Actions minutes per month. Daily runs of about 8 minutes use about 240 minutes.
- GitHub disables scheduled workflows after 60 days with no repository activity. If this happens: **Actions > Daily SWOT Python Automation > Enable workflow**.
- Do not store `.nc` files in the repo. They are deleted after processing.

## Troubleshooting

| Problem | Fix |
|---|---|
| `No module named ...` | Add the package to `requirements.txt`. |
| `Expected 6 parts` | Check all 6 shapefile parts are in `input/reservoir_shapefile/`. |
| Login error | Re-check both Secrets. |
| `KeyError: 'Index'` or `'Reservoir'` | Shapefile column names differ from the script. |
| Run not starting at set time | GitHub scheduler delay. Not an error. |
| Schedule stopped | Click **Enable workflow** in the Actions tab. |
