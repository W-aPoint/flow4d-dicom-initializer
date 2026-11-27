#!/usr/bin/env python3
"""Copy only the four Philips Classic 4D Flow image series into a sibling folder.

Examples (PowerShell):
  python -B sort_flow4d.py --source 'G:\\ExampleCaseA'
  python -B sort_flow4d.py --source 'G:\\ExampleCaseA' --copy
  python -B sort_flow4d.py --source 'G:\\' --batch --case ExampleCaseA --case ExampleCaseB

No source files are renamed, saved, moved, deleted, linked, or rewritten.
All copied files retain their exact original bytes, including DICOM UIDs.
Requires Python >= 3.10 and pydicom >= 3.0. Only Classic MR is supported.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import stat
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pydicom
from pydicom.errors import InvalidDicomError
from pydicom.uid import MRImageStorage

AXES = ("M", "AP", "FH", "RL")
INITIALIZE_SUFFIX = "_Initialize"
# Verified against the source DICOMDIR PRIVATE records, including XX objects
# that carry Rows/Columns despite not being MR Image Storage instances.
PHILIPS_PRIVATE_OBJECT_SOP_CLASSES = {"1.3.46.670589.11.0.0.12.2"}
HEADER_TAGS = [
    "SOPClassUID", "SOPInstanceUID", "StudyInstanceUID", "SeriesInstanceUID",
    "Manufacturer", "Modality", "ImageType", "SeriesDescription", "ProtocolName",
    "ComplexImageComponent", "SeriesNumber", "InstanceNumber", "NumberOfFrames",
    "Rows", "Columns", "ImagePositionPatient", "ImageOrientationPatient",
    "PixelSpacing", "TriggerTime", "VelocityEncodingDirection",
    (0x2001, 0x0010), (0x2001, 0x1008), (0x2001, 0x100A),
    (0x2001, 0x1017), (0x2001, 0x1018), (0x2001, 0x101A),
    (0x2005, 0x0010), (0x2005, 0x0014), (0x2005, 0x1011), (0x2005, 0x140F),
]


@dataclass
class Record:
    path: Path
    relative: str
    size: int
    mtime_ns: int
    category: str
    reason: str
    metadata: dict = field(default_factory=dict)


@dataclass
class Entry:
    record: Record
    destination: str


@dataclass
class Plan:
    source: Path
    records: list[Record]
    entries: list[Entry]
    errors: list[str]
    summary: dict


def _value(ds, tag, default=None):
    element = ds.get(tag)
    return element.value if element is not None else default


def _integer(value):
    try:
        return int(value) if value is not None and str(value).strip() else None
    except (TypeError, ValueError, OverflowError):
        return None


def _vector(value):
    try:
        result = tuple(float(v) for v in value)
        return result if all(math.isfinite(v) for v in result) else ()
    except (TypeError, ValueError, OverflowError):
        return ()


def _axis(value):
    vector = _vector(value)
    if len(vector) != 3:
        return None
    nonzero = [i for i, v in enumerate(vector) if abs(v) > 1e-5]
    return ("RL", "AP", "FH")[nonzero[0]] if len(nonzero) == 1 else None


def _linked(path: Path):
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def walk_files(source: Path):
    """Include files in the source root; do not follow junctions or symlinks."""
    source = Path(source).absolute()
    if _linked(source):
        raise ValueError(f"Source must not be a symlink/junction: {source}")
    def onerror(error):
        raise error
    for current, dirs, files in os.walk(source, followlinks=False, onerror=onerror):
        dirs.sort(key=str.casefold)
        for name in dirs + files:
            if _linked(Path(current) / name):
                raise ValueError(f"Refusing symlink/junction/reparse point: {Path(current) / name}")
        for name in sorted(files, key=str.casefold):
            yield Path(current) / name


def inspect_file(source: Path, path: Path) -> Record:
    """Only parse selected header tags. Never request PixelData or pixel_array."""
    source, path = Path(source).resolve(), Path(path).absolute()
    relative = path.relative_to(source).as_posix()
    if _linked(path):
        raise ValueError(f"Refusing linked file: {path}")
    before = path.stat()
    record = Record(path, relative, before.st_size, before.st_mtime_ns, "OTHER", "")
    if path.name.casefold() == "dicomdir":
        record.category, record.reason = "INDEX", "Original source index remains at its source location; not copied"
        return record
    try:
        with path.open("rb") as handle:
            ds = pydicom.dcmread(handle, stop_before_pixels=True, specific_tags=HEADER_TAGS)
    except InvalidDicomError:
        record.category = "REVIEW" if path.name.upper().startswith("IM_") or path.suffix.lower() == ".dcm" else "NON_DICOM"
        record.reason = "Not a recognized DICOM file (force=False); original will be preserved"
        return record
    except (OSError, ValueError, EOFError, NotImplementedError) as error:
        record.category, record.reason = "REVIEW", f"Header read failed: {type(error).__name__}: {error}"
        return record
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(f"Source changed while reading: {path}")

    philips1 = str(_value(ds, (0x2001, 0x0010), "")) == "Philips Imaging DD 001"
    philips5 = str(_value(ds, (0x2005, 0x0014), "")) == "Philips MR Imaging DD 005"
    nested_vector = ()
    seq = _value(ds, (0x2005, 0x140F)) if philips5 else None
    if seq:
        nested_vector = _vector(seq[0].get("VelocityEncodingDirection", ()))
    pc = _vector(_value(ds, (0x2001, 0x101A), ())) if philips1 else ()
    image_type = [str(v).upper() for v in ds.get("ImageType", [])]
    description = str(ds.get("SeriesDescription", ""))
    protocol = str(ds.get("ProtocolName", ""))
    metadata = {
        "study_uid": str(ds.get("StudyInstanceUID", "")),
        "series_uid": str(ds.get("SeriesInstanceUID", "")),
        "sop_uid": str(ds.get("SOPInstanceUID", "")),
        "series_number": str(ds.get("SeriesNumber", "")),
        "description": description, "protocol": protocol, "image_type": image_type,
        "instance": _integer(ds.get("InstanceNumber")),
        "slice": _integer(_value(ds, (0x2001, 0x100A))) if philips1 else None,
        "phase": _integer(_value(ds, (0x2001, 0x1008))) if philips1 else None,
        "declared_phases": _integer(_value(ds, (0x2001, 0x1017))) if philips1 else None,
        "declared_slices": _integer(_value(ds, (0x2001, 0x1018))) if philips1 else None,
        "rows": _integer(ds.get("Rows")), "columns": _integer(ds.get("Columns")),
        "position": _vector(ds.get("ImagePositionPatient", ())),
        "orientation": _vector(ds.get("ImageOrientationPatient", ())),
        "spacing": _vector(ds.get("PixelSpacing", ())),
        "trigger": _vector([ds.get("TriggerTime")]),
        "pc_velocity": pc, "velocity_direction": nested_vector,
    }
    record.metadata = metadata
    is_flow = bool(re.search(r"4d[\s_-]*(?:q[\s_-]*)?flow", description + " " + protocol, re.I))
    if not is_flow:
        record.reason = "Not a recognized 4D Flow sequence"
        return record
    if str(ds.get("SOPClassUID", "")) in PHILIPS_PRIVATE_OBJECT_SOP_CLASSES:
        record.reason = "Philips private non-image object stays in the original source; not copied"
        return record
    if str(ds.get("SOPClassUID", "")) != str(MRImageStorage):
        # Raw/private/PS objects may also mention 4D Flow: they are not MR images.
        record.category = "REVIEW" if ds.get("Rows") and ds.get("Columns") else "OTHER"
        record.reason = "Not Classic MR Image Storage (raw/private/PS/enhanced objects are not flattened)"
        return record
    if (_integer(ds.get("NumberOfFrames")) or 1) != 1:
        record.category, record.reason = "REVIEW", "Multiframe image is not supported by this Classic sorter"
        return record
    if "PHILIPS" not in str(ds.get("Manufacturer", "")).upper():
        record.category, record.reason = "REVIEW", "Direction conventions verified only for Philips Classic MR"
        return record
    component = image_type[3] if len(image_type) > 3 else ""
    standard_component = str(ds.get("ComplexImageComponent", "")).upper()
    if standard_component and standard_component not in {"MAGNITUDE" if component == "M" else "PHASE"}:
        record.category, record.reason = "REVIEW", "Conflicting complex image components"
        return record
    label_matches = re.findall(r"(?:^|[\s_\-])(RL|AP|FH|HF)(?=$|[\s_\-])", description.upper())
    labels = {"FH" if x == "HF" else x for x in label_matches}
    if component == "M":
        if labels:
            record.category, record.reason = "REVIEW", "Magnitude image has a directional series label"
        else:
            record.category, record.reason = "M", "4D Flow magnitude; ImageType[3]=M"
        return record
    if component != "P":
        record.category, record.reason = "REVIEW", "ImageType[3] is neither M nor P"
        return record
    vectors = [v for v in (pc, nested_vector, _vector(ds.get("VelocityEncodingDirection", ()))) if v]
    axes = [_axis(v) for v in vectors]
    votes = set(axes) | labels
    if not axes or None in axes or len(votes) != 1:
        record.category, record.reason = "REVIEW", "Missing, oblique, or conflicting velocity axis / series label"
        return record
    record.category = votes.pop()
    record.reason = "Phase image; velocity direction agrees with all available direction fields and series label"
    return record


def scan(source: Path, max_files: int | None = None, progress=False) -> list[Record]:
    source = Path(source).absolute()
    if not source.is_dir():
        raise NotADirectoryError(source)
    result = []
    started = time.perf_counter()
    for path in walk_files(source):
        if max_files is not None and len(result) >= max_files:
            break
        result.append(inspect_file(source, path))
        if progress and len(result) % 500 == 0:
            print(f"[headers] {source.name}: {len(result)} files, {time.perf_counter()-started:.1f}s", file=sys.stderr, flush=True)
    return result


def _close(a, b, tolerance=1e-4):
    return len(a) == len(b) and bool(a) and all(abs(x-y) <= tolerance for x, y in zip(a, b))


def _validate_folder_name(name: str) -> str:
    if (not name or name in (".", "..") or name != name.strip()
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.endswith(".")):
        raise ValueError(f"Invalid output folder name: {name!r}")
    return name


def case_folder_name(source: Path) -> str:
    """Preserve the original case name and append exactly _Initialize."""
    source = Path(source)
    original = source.parent.name if source.name.casefold() == "dicom" else source.name
    _validate_folder_name(original)
    if original.casefold().endswith(INITIALIZE_SUFFIX.casefold()):
        raise ValueError("Do not initialize an existing _Initialize output as a source")
    return original + INITIALIZE_SUFFIX


def build_plan(source: Path, records: list[Record], *, expected_phases=25,
               selected: dict[str, str] | None = None, partial=False) -> Plan:
    source = Path(source).resolve()
    if not isinstance(expected_phases, int) or expected_phases < 1:
        raise ValueError("expected_phases must be a positive integer")
    selected = selected or {}
    errors = []
    if partial:
        errors.append("Partial header sample; copy is disabled")
    groups = {axis: [] for axis in AXES}
    series_inventory = {axis: {} for axis in AXES}
    for axis in AXES:
        candidates = [r for r in records if r.category == axis]
        counts = Counter(r.metadata.get("series_uid", "") for r in candidates)
        series_inventory[axis] = dict(counts)
        if axis in selected:
            candidates = [r for r in candidates if r.metadata.get("series_uid") == selected[axis]]
        elif len(counts) > 1:
            errors.append(f"{axis}: multiple series; use --select-series {axis}=SERIES_UID; never mixed automatically")
        groups[axis] = candidates
        if not candidates:
            errors.append(f"{axis}: no selected images")
    if any(r.category == "REVIEW" for r in records):
        errors.append("REVIEW files present; resolve unsupported/conflicting/corrupted image headers before copying")

    sop_seen = set()
    selected_records = [r for group in groups.values() for r in group]
    for r in selected_records:
        m = r.metadata
        if not all(m.get(k) for k in ("study_uid", "series_uid", "sop_uid")):
            errors.append(f"Missing DICOM UID: {r.relative}")
        if m.get("sop_uid") in sop_seen:
            errors.append(f"duplicate SOP instance: {r.relative}")
        sop_seen.add(m.get("sop_uid"))
    studies = {r.metadata.get("study_uid") for r in selected_records}
    if len(studies) != 1:
        errors.append("Selected images must belong to exactly one StudyInstanceUID")
    counts = {axis: len(group) for axis, group in groups.items()}
    if len(set(counts.values())) != 1:
        errors.append(f"Unequal direction counts: {counts}")

    grids = {}
    for axis, group in groups.items():
        cells = {}
        for r in group:
            m = r.metadata
            if axis != "M" and _axis(m.get("velocity_direction", ())) != axis:
                errors.append(f"{axis}: missing/inconsistent legacy loader direction (2005,140F): {r.relative}")
            if any(len(m.get(k, ())) != n for k, n in (("position", 3), ("orientation", 6), ("spacing", 2))):
                errors.append(f"{axis}: missing/invalid geometry: {r.relative}")
            if not m.get("rows") or not m.get("columns"):
                errors.append(f"{axis}: missing image dimensions: {r.relative}")
            s, p = m.get("slice"), m.get("phase")
            if not s or not p or s < 1 or p < 1:
                errors.append(f"Missing/invalid Philips slice or cardiac phase index: {r.relative}")
                continue
            if (s, p) in cells:
                errors.append(f"{axis}: duplicate slice/phase cell {(s, p)}")
            cells[s, p] = r
        grids[axis] = cells
        if not cells:
            continue
        slices = max(s for s, p in cells)
        declared_slices = {r.metadata.get("declared_slices") for r in group}
        declared_phases = {r.metadata.get("declared_phases") for r in group}
        if declared_slices != {slices}:
            errors.append(f"{axis}: declared slices do not match full grid: {declared_slices} vs {slices}")
        if declared_phases != {expected_phases}:
            errors.append(f"{axis}: expected {expected_phases} cardiac phases; header declares {declared_phases}")
        expected = {(s, p) for s in range(1, slices + 1) for p in range(1, expected_phases + 1)}
        if set(cells) != expected:
            errors.append(f"{axis}: incomplete slice/phase grid ({len(cells)} cells, expected {len(expected)})")
        # Geometry must be constant across phases within each slice, even if
        # every direction has the same bad drift. All slices share orientation.
        first_by_slice = {}
        reference_meta = group[0].metadata
        for (s, p), r in sorted(cells.items()):
            m = r.metadata
            first = first_by_slice.setdefault(s, m)
            if not _close(m.get("position", ()), first.get("position", ())):
                errors.append(f"{axis}: geometry changes within slice {s}")
            for key in ("orientation", "spacing"):
                if not _close(m.get(key, ()), reference_meta.get(key, ())):
                    errors.append(f"{axis}: {key} varies within series")
            if (m.get("rows"), m.get("columns")) != (reference_meta.get("rows"), reference_meta.get("columns")):
                errors.append(f"{axis}: matrix dimensions vary within series")
        positions = [m.get("position", ()) for m in first_by_slice.values()]
        if len(set(positions)) != len(positions):
            errors.append(f"{axis}: different slice indexes refer to identical positions")
    reference = grids["M"]
    for axis in AXES:
        if set(grids[axis]) != set(reference):
            errors.append(f"{axis}: slice/phase grid differs from M")
        for cell in set(grids[axis]) & set(reference):
            a, b = grids[axis][cell].metadata, reference[cell].metadata
            if (a.get("rows"), a.get("columns")) != (b.get("rows"), b.get("columns")):
                errors.append(f"{axis}: image matrix differs from M at {cell}")
            for key in ("position", "orientation", "spacing"):
                if not _close(a.get(key, ()), b.get(key, ())):
                    errors.append(f"{axis}: {key} differs/missing at {cell}")
            if not _close(a.get("trigger", ()), b.get("trigger", ())):
                errors.append(f"{axis}: TriggerTime differs from M at {cell}")

    entries = []
    for axis, group in groups.items():
        ordered = sorted(group, key=lambda r: (r.metadata.get("slice") or 0,
                         r.metadata.get("phase") or 0, r.metadata.get("instance") or 0, r.relative))
        width = max(5, len(str(len(ordered))))
        for index, r in enumerate(ordered, 1):
            entries.append(Entry(r, f"4D_Qflow_{axis}/PC{index:0{width}d}.dcm"))
    summary = {
        "source": str(source), "mode": "PREVIEW_ONLY", "files_scanned": len(records),
        "layout": "FOUR_SERIES_DIRECTLY_IN_CASE_Initialize",
        "classification_counts": dict(Counter(r.category for r in records)),
        "direction_counts": counts, "series_inventory": series_inventory,
        "expected_phases": expected_phases, "partial_sample": partial,
        "header_grid_checks_passed": not errors,
        "pipeline_execution_tested": False, "copy_verified": False,
        "images_to_copy": len(entries), "skipped_source_files": len(records)-len(entries),
        "bytes_to_copy": sum(e.record.size for e in entries),
        "source_bytes_scanned": sum(r.size for r in records),
        "errors": list(dict.fromkeys(errors)),
        "notes": ["Only selected M/AP/FH/RL images are copied; all other files remain exclusively in the source.",
                  "Output contains exactly four series directories; no wrapper, mask, root, index or report files.",
                  "No pixel conversion, phase sign change, rescale editing, or DICOM UID rewrite.",
                  "Header checks do not establish image quality or full pipeline numerical validity."],
    }
    return Plan(source, records, entries, summary["errors"], summary)


def validate_destination(source: Path, destination: Path) -> Path:
    source, destination = Path(source).resolve(), Path(destination).resolve()
    # Selecting the DICOM subfolder must not permit writing into its enclosing
    # original case (which also owns DICOMDIR and other source material).
    if source.name.casefold() == "dicom":
        source = source.parent
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError("Source and destination must be disjoint: neither may contain the other")
    return destination


def _unchanged(record):
    if _linked(record.path):
        raise ValueError(f"Source replaced by linked file: {record.path}")
    info = record.path.stat()
    if (info.st_size, info.st_mtime_ns) != (record.size, record.mtime_ns):
        raise ValueError(f"Source changed since scan: {record.path}")


def _json_new(path, data):
    with Path(path).open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def _hash_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def copy_plan(plan: Plan, destination: Path, progress=False, report_directory: Path | None = None):
    """Copy images only. Optional audit files must live outside the four-folder output."""
    destination = validate_destination(plan.source, destination)
    if plan.errors:
        raise ValueError("Copy blocked by header/grid checks: " + "; ".join(plan.errors[:8]))
    if destination.exists():
        raise FileExistsError(f"Destination already exists; nothing overwritten: {destination}")
    if report_directory is not None:
        report_directory = validate_destination(plan.source, report_directory)
        if (report_directory == destination or report_directory in destination.parents
                or destination in report_directory.parents):
            raise ValueError("Report directory must be separate from the classified image output")
        if report_directory.exists():
            raise FileExistsError(f"Report directory already exists: {report_directory}")
    # Check the entire source tree before creating any output.
    actual_paths = {p.relative_to(plan.source).as_posix() for p in walk_files(plan.source)}
    if actual_paths != {r.relative for r in plan.records}:
        raise ValueError("Source file list changed or plan does not cover every source file")
    for record in plan.records:
        _unchanged(record)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir(exist_ok=False)
    if report_directory is not None:
        report_directory.mkdir(parents=True, exist_ok=False)
        _json_new(report_directory / "INCOMPLETE.json", {"state": "INCOMPLETE", "source": str(plan.source), "destination": str(destination)})
    started = time.perf_counter()
    for axis in AXES:
        (destination / f"4D_Qflow_{axis}").mkdir()
    columns = ["source_relative", "destination_relative", "category", "reason", "series_uid", "sop_uid",
               "slice", "phase", "instance", "size", "source_mtime_ns", "sha256"]
    rows = []
    for index, entry in enumerate(plan.entries, 1):
        record = entry.record
        _unchanged(record)
        target = destination / entry.destination
        digest = hashlib.sha256()
        with record.path.open("rb") as src, target.open("xb") as dst:
            for block in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(block)
                dst.write(block)
        _unchanged(record)
        checksum = digest.hexdigest()
        if target.stat().st_size != record.size or _hash_file(target) != checksum:
            raise OSError(f"SHA-256/size verification failed: {target}")
        m = record.metadata
        rows.append({"source_relative": record.relative, "destination_relative": entry.destination,
                     "category": record.category, "reason": record.reason,
                     **{k: m.get(k, "") for k in ("series_uid", "sop_uid", "slice", "phase", "instance")},
                     "size": record.size, "source_mtime_ns": record.mtime_ns, "sha256": checksum})
        if progress and index % 500 == 0:
            print(f"[copy+SHA256] {index}/{len(plan.entries)} images", file=sys.stderr, flush=True)
    for record in plan.records:
        _unchanged(record)
    if {p.relative_to(plan.source).as_posix() for p in walk_files(plan.source)} != actual_paths:
        raise ValueError("Source tree changed during copy; classified output is incomplete")
    summary = dict(plan.summary, mode="COPIED", copy_verified=True,
                   elapsed_copy_seconds=round(time.perf_counter()-started, 3), destination=str(destination),
                   copied_images=len(rows))
    if report_directory is not None:
        with (report_directory / "manifest.csv").open("x", encoding="utf-8-sig", newline="") as manifest:
            writer = csv.DictWriter(manifest, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)
        _json_new(report_directory / "summary.json", summary)
        (report_directory / "INCOMPLETE.json").unlink()
    return summary


def discover_cases(source: Path, names: list[str] | None = None):
    """Batch = immediate case subfolders with DICOM/DICOMDIR; no system folders."""
    source = Path(source).resolve()
    if names:
        result = []
        for name in names:
            # --case is a single child name, never an arbitrary traversal path.
            if Path(name).name != name or name in (".", "..") or ":" in name or "/" in name or "\\" in name:
                raise ValueError(f"Invalid --case child name: {name}")
            result.append(source / name)
    else:
        result = [p for p in sorted(source.iterdir(), key=lambda p: p.name.casefold())
                  if not p.name.startswith((".", "$"))
                  and p.name.casefold() != "system volume information"
                  and p.is_dir() and not _linked(p) and (p / "DICOMDIR").is_file()]
    if not result:
        raise ValueError("No immediate case folders with DICOMDIR found; point --source at their parent")
    for path in result:
        if _linked(path) or not (path / "DICOMDIR").is_file():
            raise ValueError(f"Not a supported batch case directory: {path}")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", required=True, type=Path, help="One original case directory (or its DICOM directory)")
    parser.add_argument("--destination", type=Path, help="Optional output parent; default is beside each original case")
    parser.add_argument("--report-directory", type=Path, help="Optional separate audit parent; no reports are written inside image outputs")
    parser.add_argument("--copy", action="store_true", help="Explicitly enable byte-copy to a separate new directory")
    parser.add_argument("--batch", action="store_true", help="Process immediate case subfolders containing DICOMDIR")
    parser.add_argument("--case", action="append", dest="cases", help="Batch only: restrict to named case subfolder(s)")
    parser.add_argument("--max-files", type=int, help="Read-only sample limit; incompatible with --copy")
    parser.add_argument("--select-series", action="append", default=[], metavar="AXIS=UID", help="Resolve multiple series for one direction (single-case only)")
    args = parser.parse_args(argv)
    if args.max_files is not None and args.max_files < 1:
        parser.error("--max-files must be positive")
    if args.copy and args.max_files is not None:
        parser.error("--copy forbids --max-files")
    if args.cases and not args.batch:
        parser.error("--case requires --batch")
    if args.batch and args.select_series:
        parser.error("--select-series is single-case only")
    selected = {}
    for item in args.select_series:
        axis, sep, uid = item.partition("=")
        axis = "FH" if axis.upper() == "HF" else axis.upper()
        if not sep or axis not in AXES or not uid or axis in selected:
            parser.error(f"Invalid/repeated --select-series: {item}")
        selected[axis] = uid
    source = args.source.absolute()
    if not source.is_dir() or _linked(source):
        parser.error("--source must be an existing, non-linked directory")
    cases = discover_cases(source, args.cases) if args.batch else [source]
    targets = {}
    for case in cases:
        case_parent = case.parent.parent if case.name.casefold() == "dicom" else case.parent
        targets[case] = (args.destination or case_parent) / case_folder_name(case)
    if len(set(str(p.resolve()).casefold() for p in targets.values())) != len(targets):
        raise ValueError("Output case names collide; no output created")
    for target in targets.values():
        for original in cases:
            validate_destination(original, target)
    if args.report_directory:
        for original in cases:
            validate_destination(original, args.report_directory)
    failed = 0
    for case in cases:
        try:
            case_started = time.perf_counter()
            records = scan(case, args.max_files, progress=True)
            plan = build_plan(case, records, selected=selected, partial=args.max_files is not None)
            summary = plan.summary
            summary["elapsed_header_seconds"] = round(time.perf_counter()-case_started, 3)
            if args.copy:
                report_directory = args.report_directory / targets[case].name if args.report_directory else None
                summary = copy_plan(plan, targets[case], progress=True, report_directory=report_directory)
            print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
            if plan.errors:
                failed += 1
        except (OSError, ValueError) as error:
            failed += 1
            print(json.dumps({"source": str(case), "error": str(error), "mode": "FAILED"}, ensure_ascii=False), flush=True)
    return 2 if failed else 0


if __name__ == "__main__":
    if getattr(sys, "frozen", False):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Interrupted. Originals were not changed. Partial new outputs may remain; existing outputs are never overwritten.", file=sys.stderr)
        raise SystemExit(130)
