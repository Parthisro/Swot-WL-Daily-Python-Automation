import os, re, gc, glob, queue, threading, traceback
from datetime import datetime, timedelta, timezone
import earthaccess
import xarray as xr
import numpy as np
import pandas as pd
import geopandas as gpd
from shapely import points as shapely_points, intersects as shapely_intersects, prepare as shapely_prepare

# --- LOGIN (from GitHub Secrets) ---
earthaccess.login(strategy="environment")

# --- SETTINGS ---
START_INDEX = 0
END_INDEX = 155

SHP_PARTS_GLOB = "input/reservoir_shapefile/Reservoir_Part_*.shp"
CSV_PATH = "input/Swot_tile_pass_no.csv"
OUT_CSV_FOLDER = "output"
TEMP_DOWNLOAD = "temp_download"

start_date = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
end_date = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")

N_DOWNLOAD_THREADS = 4
N_PROCESS_THREADS = 4

DUP_SUBSET = ["date", "mean_wse", "median_wse", "std_wse", "min_wse", "max_wse", "n_points"]
HEADER = "CSV_Row,Index,reservoir,date,cycle,pass,tile,version,mean_wse,median_wse,std_wse,min_wse,max_wse,n_points,filename\n"

os.makedirs(OUT_CSV_FOLDER, exist_ok=True)
os.makedirs(TEMP_DOWNLOAD, exist_ok=True)
print(f"Date range: {start_date} to {end_date}")

_thread_local = threading.local()
_print_lock = threading.Lock()


def log(msg):
    with _print_lock:
        print(msg, flush=True)


def get_thread_download_dir():
    if not hasattr(_thread_local, "dir"):
        d = os.path.join(TEMP_DOWNLOAD, f"w{threading.get_ident()}")
        os.makedirs(d, exist_ok=True)
        _thread_local.dir = d
    return _thread_local.dir


# --- LOAD DATASETS (merged shapefile parts) ---
parts = sorted(glob.glob(SHP_PARTS_GLOB))
if len(parts) != 6:
    raise FileNotFoundError(f"Expected 6 parts, found {len(parts)}: {parts}")

gdf = gpd.GeoDataFrame(
    pd.concat([gpd.read_file(p) for p in parts], ignore_index=True),
    crs=gpd.read_file(parts[0]).crs,
)
print(f"Merged {len(parts)} parts: {len(gdf)} reservoirs")

roi_gdf = gdf
if roi_gdf.crs != "EPSG:4326":
    roi_gdf = roi_gdf.to_crs("EPSG:4326")
roi_gdf["Index"] = roi_gdf["Index"].astype(int)

csv_df = pd.read_csv(CSV_PATH)
csv_df["Index"] = csv_df["Index"].astype(int)


def parse_filename_info(granule_id, short_name):
    parts = granule_id.split("_")
    cycle = int(parts[4])
    pass_no = parts[5]
    tile = parts[6]
    date_match = re.search(r"_(\d{8})T", granule_id)
    date = pd.to_datetime(date_match.group(1), format="%Y%m%d")
    version = "D" if short_name.endswith("_D") else "C"
    return date, cycle, pass_no, tile, version


def dedupe_granules(all_results):
    parsed = []
    for g in all_results:
        try:
            gid = g["umm"]["GranuleUR"]
            sname = g["umm"]["CollectionReference"]["ShortName"]
            date, cycle, pass_g, tile, version = parse_filename_info(gid, sname)
            parsed.append((date, g, gid, cycle, pass_g, tile, version))
        except Exception as e:
            log(f"    [dedupe] could not parse a granule: {e}")

    parsed.sort(key=lambda x: x[0])

    seen_keys = set()
    unique = []
    for date_obj, g, gid, cycle, pass_g, tile, version in parsed:
        key = (date_obj.strftime("%Y-%m-%d"), cycle, version)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        unique.append((date_obj, g, gid, cycle, pass_g, tile, version))
    return unique


def clean_csv(out_csv):
    df = pd.read_csv(out_csv)
    before = len(df)

    df = df.drop_duplicates(subset=["filename"], keep="first")
    df = df.drop_duplicates(subset=DUP_SUBSET, keep="first")

    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values(["date", "cycle"]).reset_index(drop=True)
    df["date"] = df["date"].dt.strftime("%Y-%m-%d")
    df["CSV_Row"] = np.arange(1, len(df) + 1)

    df.to_csv(out_csv, index=False)
    date_min = df["date"].min() if len(df) else "-"
    date_max = df["date"].max() if len(df) else "-"
    return before - len(df), len(df), date_min, date_max


def next_scene_number(stats):
    with stats["lock"]:
        stats["done"] += 1
        return stats["done"], stats["total"]


# ============================================================
# DOWNLOAD THREAD
# ============================================================
def download_worker(dl_queue, process_queue, stats):
    while True:
        task = dl_queue.get()
        try:
            if task is None:
                return
            try:
                local_dir = get_thread_download_dir()
                downloaded = earthaccess.download(task["granule"], local_path=local_dir)
                if downloaded:
                    task["nc_path"] = str(downloaded[0])
                    process_queue.put(task)
                else:
                    next_scene_number(stats)
                    with stats["lock"]:
                        stats["failed"] += 1
                    log(f"    [failed] {task['reservoir_name']} | {task['date_str']} | download returned empty")
            except Exception as e:
                next_scene_number(stats)
                with stats["lock"]:
                    stats["failed"] += 1
                log(f"    [failed] {task['reservoir_name']} | {task['date_str']} | download error: {e}")
        finally:
            dl_queue.task_done()


# ============================================================
# PROCESS THREAD (compute + save row + delete .nc)
# ============================================================
def process_worker(process_queue, counter, counter_lock, out_csv, file_lock, stats):
    while True:
        task = process_queue.get()
        try:
            if task is None:
                return

            nc_path = task["nc_path"]
            ds = None
            status = "failed"
            reason = ""
            try:
                ds = xr.open_dataset(nc_path, group="pixel_cloud", engine="h5netcdf")

                lon = ds.longitude.values
                lat = ds.latitude.values
                h = ds.height.values
                geoid = ds.geoid.values
                setide = ds.solid_earth_tide.values
                load = ds.load_tide_fes.values
                pole = ds.pole_tide.values

                cls = ds.classification.values
                sig0 = ds.sig0.values
                iq = ds.interferogram_qual.values
                sq = ds.sig0_qual.values

                qmask = (
                    np.isfinite(lon) &
                    np.isfinite(lat) &
                    (iq == 0) &
                    (sq == 0) &
                    (sig0 > 10 ** 1.5) &
                    ((cls == 3) | (cls == 4))
                )

                if np.sum(qmask) < 1:
                    status, reason = "skipped", "no pixels passed quality filter"
                    continue

                lon = lon[qmask]
                lat = lat[qmask]
                h = h[qmask]
                geoid = geoid[qmask]
                setide = setide[qmask]
                load = load[qmask]
                pole = pole[qmask]

                pts = shapely_points(lon, lat)
                inside_mask = shapely_intersects(pts, task["roi_geom"])

                if np.sum(inside_mask) < 1:
                    status, reason = "skipped", "no pixels inside reservoir polygon"
                    continue

                wse = (
                    h[inside_mask]
                    - geoid[inside_mask]
                    - setide[inside_mask]
                    - load[inside_mask]
                    - pole[inside_mask]
                )

                if wse.size == 0:
                    status, reason = "skipped", "empty WSE array"
                    continue

                mean_wse = np.mean(wse)
                median_wse = np.median(wse)
                std_wse = np.std(wse)
                min_wse = np.min(wse)
                max_wse = np.max(wse)
                n_points = wse.size

                with counter_lock:
                    counter[0] += 1
                    row_num = counter[0]

                line = (
                    f"{row_num},{task['shp_index']},{task['reservoir_name']},{task['date_str']},"
                    f"{task['cycle']},{task['pass_g']},{task['tile']},{task['version']},"
                    f"{mean_wse:.3f},{median_wse:.3f},{std_wse:.3f},{min_wse:.3f},{max_wse:.3f},"
                    f"{n_points},{task['gid']}\n"
                )
                with file_lock:
                    with open(out_csv, "a") as f:
                        f.write(line)
                        f.flush()
                        os.fsync(f.fileno())

                status = "saved"
                next_scene_number(stats)
                with stats["lock"]:
                    stats["saved"] += 1

                log(f"    [saved] row {row_num} | {task['reservoir_name']} | {task['date_str']} | "
                    f"mean_wse={mean_wse:.3f} | n_points={n_points}")

            except Exception as e:
                status, reason = "failed", f"processing error: {e}"
                traceback.print_exc()
            finally:
                if status != "saved":
                    next_scene_number(stats)
                    with stats["lock"]:
                        stats["skipped" if status == "skipped" else "failed"] += 1
                    label = "skipped" if status == "skipped" else "failed"
                    log(f"    [{label}] {task['reservoir_name']} | {task['date_str']} | {reason}")

                if ds is not None:
                    ds.close()
                if nc_path and os.path.exists(nc_path):
                    try:
                        os.remove(nc_path)
                    except OSError as e:
                        log(f"    [delete] could not remove {nc_path}: {e}")
                gc.collect()
        finally:
            process_queue.task_done()


def run_reservoir(tasks, out_csv, start_row=0):
    dl_queue = queue.Queue()
    process_queue = queue.Queue()

    counter = [start_row]
    counter_lock = threading.Lock()
    file_lock = threading.Lock()

    stats = {"lock": threading.Lock(), "done": 0, "total": len(tasks),
             "saved": 0, "skipped": 0, "failed": 0}

    dl_threads = [threading.Thread(target=download_worker, args=(dl_queue, process_queue, stats), daemon=True)
                  for _ in range(N_DOWNLOAD_THREADS)]
    process_threads = [threading.Thread(target=process_worker,
                                         args=(process_queue, counter, counter_lock, out_csv, file_lock, stats),
                                         daemon=True)
                        for _ in range(N_PROCESS_THREADS)]

    for t in dl_threads + process_threads:
        t.start()

    for task in tasks:
        dl_queue.put(task)
    for _ in range(N_DOWNLOAD_THREADS):
        dl_queue.put(None)
    dl_queue.join()

    for _ in range(N_PROCESS_THREADS):
        process_queue.put(None)
    process_queue.join()

    return stats


# --- MAIN LOOP: ONE RESERVOIR AT A TIME ---
BAR = "=" * 60
LINE = "-" * 60

for _, roi_row in roi_gdf.iterrows():
    try:
        shp_index = int(roi_row["Index"])
        if shp_index < START_INDEX or shp_index > END_INDEX:
            continue

        match = csv_df[csv_df["Index"] == shp_index]
        if match.empty:
            continue

        pass_no = str(int(float(match.iloc[0]["pass_no"]))).zfill(3)
        tile_no = str(match.iloc[0]["tile_no"])
        reservoir_name = str(roi_row["Reservoir"])

        roi_geom = roi_row.geometry
        shapely_prepare(roi_geom)

        out_csv = os.path.join(OUT_CSV_FOLDER, f"{reservoir_name}_water_level.csv")

        # ---- APPEND MODE ----
        done_filenames = set()
        start_row = 0
        existing_rows = 0

        if os.path.exists(out_csv) and os.path.getsize(out_csv) > 0:
            try:
                old_df = pd.read_csv(out_csv)
                done_filenames = set(old_df["filename"].astype(str))
                start_row = int(old_df["CSV_Row"].max()) if len(old_df) else 0
                existing_rows = len(old_df)
            except Exception as e:
                log(f"  [warn] could not read existing file ({e}). Backing it up and starting fresh.")
                os.rename(out_csv, out_csv + ".bak")
                with open(out_csv, "w") as f:
                    f.write(HEADER)
        else:
            with open(out_csv, "w") as f:
                f.write(HEADER)

        prefix = f"SWOT_L2_HR_PIXC*_{pass_no}_{tile_no}_*"

        # VERSION D ONLY
        all_results = list(earthaccess.search_data(
            short_name="SWOT_L2_HR_PIXC_D",
            granule_name=prefix,
            temporal=(start_date, end_date)
        ))
        n_found = len(all_results)

        unique_granules = dedupe_granules(all_results) if all_results else []
        n_unique = len(unique_granules)

        new_granules = [u for u in unique_granules if u[2] not in done_filenames]
        n_new = len(new_granules)
        n_already = n_unique - n_new

        log(f"\n{BAR}\n"
            f"RESERVOIR {shp_index}: {reservoir_name}  (pass {pass_no}, tile {tile_no})\n"
            f"{BAR}\n"
            f"  Existing CSV rows      : {existing_rows}\n"
            f"  Granules found (D)     : {n_found}\n"
            f"  After de-duplication   : {n_unique}\n"
            f"  Already in CSV         : {n_already}\n"
            f"  NEW scenes to process  : {n_new}\n"
            f"{LINE}")

        if n_found == 0:
            log("  No granules found. Skipping.")
            continue

        if n_new == 0:
            log("  Nothing new. Skipping download.")
            removed, total, dmin, dmax = clean_csv(out_csv)
            log(f"\n{LINE}\n"
                f"SUMMARY: {reservoir_name}\n"
                f"  Scenes attempted   : 0\n"
                f"  Duplicates removed : {removed}\n"
                f"  Total rows in CSV  : {total}\n"
                f"  Date range in CSV  : {dmin}  to  {dmax}\n"
                f"{BAR}")
            continue

        tasks = [
            {
                "shp_index": shp_index,
                "reservoir_name": reservoir_name,
                "roi_geom": roi_geom,
                "granule": g,
                "gid": gid,
                "date_str": date_obj.strftime("%Y-%m-%d"),
                "cycle": cycle,
                "pass_g": pass_g,
                "tile": tile,
                "version": version,
            }
            for date_obj, g, gid, cycle, pass_g, tile, version in new_granules
        ]

        stats = run_reservoir(tasks, out_csv, start_row)

        removed, total, dmin, dmax = clean_csv(out_csv)

        log(f"\n{LINE}\n"
            f"SUMMARY: {reservoir_name}\n"
            f"  Scenes attempted   : {len(tasks)}\n"
            f"  Saved to CSV       : {stats['saved']}\n"
            f"  Skipped            : {stats['skipped']}\n"
            f"  Failed             : {stats['failed']}\n"
            f"  Duplicates removed : {removed}\n"
            f"  Total rows in CSV  : {total}\n"
            f"  Date range in CSV  : {dmin}  to  {dmax}\n"
            f"{BAR}")

        gc.collect()

    except Exception as e:
        log(f"  [reservoir loop] ERROR: {e}")
        traceback.print_exc()
        gc.collect()
        continue

print("\nDone -- all reservoirs processed.")
