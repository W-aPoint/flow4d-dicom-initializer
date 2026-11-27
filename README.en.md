# 4D Flow DICOM Initializer · 4D Flow DICOM 初始化工具

[简体中文](README.md)

Organize Philips Classic 4D Flow MRI DICOM images into magnitude (M) and three velocity directions (AP, FH, RL) for downstream processing.

## Windows desktop app

1. Download the Windows x64 ZIP from [GitHub Releases](https://github.com/W-aPoint/flow4d-dicom-initializer/releases/latest). Extract it and keep both EXEs in the same folder.
2. Open `Flow4D-DICOM-Initializer.exe` and select the original case folder or its `DICOM` subfolder.
3. Choose **Preview** to check the four series. Choose **Create copy** to create a sibling `<case-name>_Initialize` folder. Optionally select an output parent folder. Batch mode scans immediate case folders within the selected source.

The output contains four folders named `4D_Qflow_M`, `4D_Qflow_AP`, `4D_Qflow_FH`, and `4D_Qflow_RL`. Images are ordered by slice and cardiac phase, starting at `PC00001.dcm` in each folder. The originals are preserved and SHA-256 is checked for each copy. Copying stops if the output folder already exists. This version checks for 25 cardiac phases in Philips Classic MR.

## Command line

```powershell
.\Flow4D-DICOM-Sorter.exe --source 'G:\ExampleCase'
.\Flow4D-DICOM-Sorter.exe --source 'G:\ExampleCase' --copy
.\Flow4D-DICOM-Sorter.exe --source 'G:\' --batch --case ExampleCase --copy
.\Flow4D-DICOM-Sorter.exe --help
```

For multiple series in the same direction, use `--select-series AXIS=UID` in single-case mode. Use `--report-directory` to save audit reports outside the case. Keep reports and previews local if they contain case paths or DICOM UIDs. An interrupted run may leave a partial copy. To rerun, select a new output parent folder.

## Source, tests, and build

The source requires Python 3.10+ and pydicom 3.x. Building on Windows requires a Python installation with Tkinter.

```powershell
python -m pip install -r requirements-build.txt
python -B -m unittest discover -v
python -B desktop.py
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
```

Both EXEs are written to `dist`. Run `python -B sort_flow4d.py --help` to use the script directly.
