
# import datetime
# import os

# print("=" * 50)
# print("DAILY SWOT AUTOMATION STARTED")
# print("Date:", datetime.datetime.now())
# print("Python automation is working!")
# print("=" * 50)

# os.makedirs("data/input", exist_ok=True)
# os.makedirs("data/output", exist_ok=True)
# os.makedirs("logs", exist_ok=True)

# with open("data/output/test.txt", "w") as f:
#     f.write("Automation successful!")

# print("Output file created successfully.")
import glob
import pandas as pd
import geopandas as gpd

parts = sorted(glob.glob("input/reservoir_shapefile/Reservoir_Part_*.shp"))
if len(parts) != 6:
    raise FileNotFoundError(f"Expected 6 parts, found {len(parts)}: {parts}")

gdf = gpd.GeoDataFrame(
    pd.concat([gpd.read_file(p) for p in parts], ignore_index=True),
    crs=gpd.read_file(parts[0]).crs,
)
print(f"Merged {len(parts)} parts: {len(gdf)} reservoirs")
