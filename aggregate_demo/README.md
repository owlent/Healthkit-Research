# Aggregate-to-trends demo

This folder contains five anonymized dummy participants derived from the real HealthKit CSV schema. Values, timestamps, and sampling density vary by participant; source, device, identifiers, and metadata are replaced with synthetic values.

## Try the combined notebook workflow

1. Start Jupyter with this folder as the working directory.
2. Open `healthkit_aggregate_demo.ipynb` and choose **Run All**.
3. The aggregate table and all five participant plot sections are generated in that one run.
4. Click any participant ID in the aggregate table to jump to its section in the same notebook.

The notebook uses the plotting definitions in `healthkit_trends.ipynb`, but all completed 1-, 3-, and 7-day outputs appear inline in the aggregate notebook. No separate drill-down notebook or HTML report is created.

Aggregate CSVs and plot PNGs are written under `outputs/`; the entire output directory is disposable and regenerated as needed.

## Rebuild the dummy data

From the repository root, run:

```powershell
.\.venv\Scripts\python.exe aggregate_demo\build_demo_data.py
```

The generator reads `inputs/real/participant_001/{quantity,sleep}.csv` and deterministically rebuilds all five demo participant folders.

Execution requires the Python packages imported by the notebooks, including Jupyter, pandas, NumPy, and Matplotlib.
