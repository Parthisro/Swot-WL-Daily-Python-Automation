
import datetime
import os

print("=" * 50)
print("DAILY SWOT AUTOMATION STARTED")
print("Date:", datetime.datetime.now())
print("Python automation is working!")
print("=" * 50)

os.makedirs("data/input", exist_ok=True)
os.makedirs("data/output", exist_ok=True)
os.makedirs("logs", exist_ok=True)

with open("data/output/test.txt", "w") as f:
    f.write("Automation successful!")

print("Output file created successfully.")
