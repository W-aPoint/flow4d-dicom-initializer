"""Run with: python -B -m unittest -v test_sort_flow4d.py (synthetic data only)."""
import hashlib
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

import pydicom
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, MRImageStorage, generate_uid

import sort_flow4d as sorter


def make_image(path, axis="M", *, study=None, series=None, slice_no=1, phase=1,
               phases=2, description=None, pc=None, frames=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.MediaStorageSOPClassUID = MRImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID = MRImageStorage
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = study or generate_uid()
    ds.SeriesInstanceUID = series or generate_uid()
    ds.Modality = "MR"
    ds.Manufacturer = "Philips"
    ds.SeriesDescription = description or ("DelRec - 4D_Qflow_TFEPI" + ("-" + axis if axis != "M" else ""))
    ds.ImageType = ["ORIGINAL", "PRIMARY", "M_FFE" if axis == "M" else "PHASE CONTRAST M", "M" if axis == "M" else "P", "FFE"]
    ds.InstanceNumber = (slice_no - 1) * phases + phase
    ds.Rows = ds.Columns = 2
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.BitsAllocated = ds.BitsStored = 16
    ds.HighBit = 15
    ds.PixelRepresentation = 0
    ds.ImagePositionPatient = [0, 0, float(slice_no)]
    ds.ImageOrientationPatient = [1, 0, 0, 0, 1, 0]
    ds.PixelSpacing = [1, 1]
    ds.TriggerTime = (phase - 1) * 40
    ds.add_new((0x2001, 0x0010), "LO", "Philips Imaging DD 001")
    for tag, value in [(0x1008, phase), (0x100A, slice_no), (0x1017, phases), (0x1018, 1)]:
        ds.add_new((0x2001, tag), "IS", value)
    vector = {"M": [90, 90, 90], "RL": [90, 0, 0], "AP": [0, 90, 0], "FH": [0, 0, 90], "HF": [0, 0, 90]}[axis]
    ds.add_new((0x2001, 0x101A), "FL", pc if pc is not None else vector)
    ds.add_new((0x2005, 0x0014), "LO", "Philips MR Imaging DD 005")
    item = Dataset()
    item.VelocityEncodingDirection = [v / 90 for v in vector]
    ds.add_new((0x2005, 0x140F), "SQ", [item])
    if frames is not None:
        ds.NumberOfFrames = frames
    ds.PixelData = bytes([phase, 0]) * 4
    ds.save_as(path, enforce_file_format=True)
    return path


def snapshot(root):
    return {str(p.relative_to(root)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in root.rglob("*") if p.is_file()}


class SorterTests(unittest.TestCase):
    def setUp(self):
        test_root = Path(os.environ.get("FLOW4D_TEST_WORKDIR", str(Path(__file__).resolve().parent / "_test_work")))
        test_root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="flow4d_sort_test_", dir=test_root)
        def cleanup():
            # Confirm the recursive cleanup stays in this workspace's test area.
            Path(self.temp.name).resolve().relative_to(test_root.resolve())
            self.temp.cleanup()
        self.addCleanup(cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base / "original"
        self.source.mkdir()

    def complete_case(self):
        study = generate_uid()
        for axis in ["M", "AP", "FH", "RL"]:
            series = generate_uid()
            # Reverse path order deliberately: output must use phase metadata.
            make_image(self.source / "DICOM" / "IM_0001" if axis == "M" else self.source / axis / "IM_0001",
                       axis, study=study, series=series, phase=2)
            make_image(self.source / "00000001" / (axis + "_IM_0001"), axis,
                       study=study, series=series, phase=1)
        return sorter.build_plan(self.source, sorter.scan(self.source), expected_phases=2)

    def test_phase_contrast_m_is_phase_not_magnitude(self):
        p = make_image(self.source / "IM_0001", "RL")
        self.assertEqual(sorter.inspect_file(self.source, p).category, "RL")

    def test_hf_alias_becomes_fh_without_editing_bytes(self):
        p = make_image(self.source / "IM_0001", "HF")
        before = p.read_bytes()
        self.assertEqual(sorter.inspect_file(self.source, p).category, "FH")
        self.assertEqual(p.read_bytes(), before)

    def test_conflicting_direction_is_review(self):
        p = make_image(self.source / "IM_0001", "RL", pc=[0, 90, 0])
        self.assertEqual(sorter.inspect_file(self.source, p).category, "REVIEW")

    def test_nonflow_magnitude_is_other(self):
        p = make_image(self.source / "IM_0001", description="SURVEY")
        self.assertEqual(sorter.inspect_file(self.source, p).category, "OTHER")

    def test_multiframe_is_not_silently_flattened(self):
        p = make_image(self.source / "IM_0001", "RL", frames=2)
        self.assertEqual(sorter.inspect_file(self.source, p).category, "REVIEW")

    def test_preview_includes_root_files_and_writes_nothing(self):
        plan = self.complete_case()
        before = snapshot(self.source)
        self.assertEqual(plan.summary["direction_counts"], {"M": 2, "AP": 2, "FH": 2, "RL": 2})
        self.assertFalse(plan.errors, plan.errors)
        self.assertEqual(snapshot(self.source), before)
        self.assertFalse((self.base / "output").exists())

    def test_copy_is_byte_identical_sorted_and_output_has_only_four_folders(self):
        self.complete_case()
        (self.source / "DICOMDIR").write_bytes(b"original index")
        (self.source / "notes.txt").write_text("keep this", encoding="utf-8")
        before = snapshot(self.source)
        plan = sorter.build_plan(self.source, sorter.scan(self.source), expected_phases=2)
        target = self.base / "output"
        reports = self.base / "reports"
        sorter.copy_plan(plan, target, report_directory=reports)
        self.assertEqual(snapshot(self.source), before)
        for axis in ["M", "AP", "FH", "RL"]:
            first = target / ("4D_Qflow_" + axis) / "PC00001.dcm"
            self.assertEqual(int(pydicom.dcmread(first).InstanceNumber), 1)
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["4D_Qflow_AP", "4D_Qflow_FH", "4D_Qflow_M", "4D_Qflow_RL"])
        self.assertFalse(any(p.is_file() for p in target.iterdir()))
        self.assertTrue((reports / "manifest.csv").is_file())
        self.assertTrue(json.loads((reports / "summary.json").read_text(encoding="utf-8"))["copy_verified"])
        self.assertEqual(plan.summary["images_to_copy"], 8)
        self.assertEqual(plan.summary["skipped_source_files"], 2)
        for entry in plan.entries:
            self.assertEqual((target / entry.destination).read_bytes(), entry.record.path.read_bytes())

    def test_output_inside_source_or_source_inside_output_is_rejected(self):
        plan = self.complete_case()
        for bad in [self.source, self.source / "sorted", self.base]:
            with self.subTest(target=bad):
                with self.assertRaises(ValueError):
                    sorter.validate_destination(self.source, bad)
        self.assertFalse((self.source / "sorted").exists())

    def test_dicom_subfolder_input_still_protects_the_whole_original_case(self):
        dicom = self.source / "DICOM"
        dicom.mkdir()
        with self.assertRaises(ValueError):
            sorter.validate_destination(dicom, self.source / "new_output")
        self.assertFalse((self.source / "new_output").exists())

    def test_optional_reports_cannot_write_into_source_or_image_output(self):
        plan = self.complete_case()
        target = self.base / "output"
        for report in [self.source / "report", target, target / "report"]:
            with self.subTest(report=report), self.assertRaises(ValueError):
                sorter.copy_plan(plan, target, report_directory=report)
            self.assertFalse(target.exists())

    def test_existing_destination_is_never_overwritten(self):
        plan = self.complete_case()
        target = self.base / "existing"
        target.mkdir()
        (target / "keep").write_text("unchanged", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            sorter.copy_plan(plan, target)
        self.assertEqual((target / "keep").read_text(), "unchanged")

    def test_duplicate_sop_is_rejected_instead_of_double_counted(self):
        self.complete_case()
        p = self.source / "DICOM" / "IM_0001"
        (self.source / "duplicate").write_bytes(p.read_bytes())
        plan = sorter.build_plan(self.source, sorter.scan(self.source), expected_phases=2)
        self.assertTrue(any("duplicate SOP" in e for e in plan.errors), plan.errors)

    def test_multiple_series_per_direction_refuses_mixing(self):
        self.complete_case()
        make_image(self.source / "extra_RL", "RL")
        plan = sorter.build_plan(self.source, sorter.scan(self.source), expected_phases=2)
        self.assertTrue(any("multiple series" in e for e in plan.errors), plan.errors)
        with self.assertRaises(ValueError):
            sorter.copy_plan(plan, self.base / "output")
        self.assertFalse((self.base / "output").exists())

    def test_missing_grid_cell_blocks_copy(self):
        self.complete_case()
        (self.source / "00000001" / "RL_IM_0001").unlink()
        plan = sorter.build_plan(self.source, sorter.scan(self.source), expected_phases=2)
        self.assertTrue(plan.errors)
        with self.assertRaises(ValueError):
            sorter.copy_plan(plan, self.base / "output")

    def test_source_change_after_preview_blocks_copy(self):
        plan = self.complete_case()
        p = self.source / "DICOM" / "IM_0001"
        p.write_bytes(p.read_bytes() + b"changed")
        with self.assertRaises(ValueError):
            sorter.copy_plan(plan, self.base / "output")
        self.assertFalse((self.base / "output").exists())

    def test_missing_nested_direction_blocks_legacy_loader_input(self):
        self.complete_case()
        p = self.source / "RL" / "IM_0001"
        ds = pydicom.dcmread(p)
        del ds[(0x2005, 0x140F)]
        ds.save_as(p, enforce_file_format=True)
        plan = sorter.build_plan(self.source, sorter.scan(self.source), expected_phases=2)
        self.assertTrue(any("loader direction" in e for e in plan.errors), plan.errors)

    def test_matching_geometry_drift_in_all_directions_still_blocks_copy(self):
        self.complete_case()
        # The same wrong position in all four phase-2 files must not pass
        # simply because each direction agrees with magnitude.
        for p in list(self.source.rglob("*")):
            if p.is_file():
                ds = pydicom.dcmread(p)
                if int(ds.InstanceNumber) == 2:
                    ds.ImagePositionPatient = [0, 0, 9]
                    ds.save_as(p, enforce_file_format=True)
        plan = sorter.build_plan(self.source, sorter.scan(self.source), expected_phases=2)
        self.assertTrue(any("within slice" in e for e in plan.errors), plan.errors)

    def test_explicit_series_selection_leaves_unselected_images_only_in_source(self):
        self.complete_case()
        original = sorter.scan(self.source)
        chosen = next(r.metadata["series_uid"] for r in original if r.category == "RL")
        make_image(self.source / "extra_RL", "RL")
        plan = sorter.build_plan(self.source, sorter.scan(self.source), expected_phases=2, selected={"RL": chosen})
        self.assertFalse(plan.errors, plan.errors)
        sorter.copy_plan(plan, self.base / "selected_output")
        self.assertFalse((self.base / "selected_output" / "_other").exists())
        self.assertTrue((self.source / "extra_RL").is_file())
        self.assertEqual(len(list((self.base / "selected_output" / "4D_Qflow_RL").glob("*.dcm"))), 2)

    def test_cli_preview_writes_nothing_even_with_destination_argument(self):
        self.complete_case()
        before = snapshot(self.source)
        output = self.base / "preview_only"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            # The fixture intentionally has only 2 phases, so the CLI's strict
            # legacy-25-phase check returns 2 while remaining entirely read-only.
            code = sorter.main(["--source", str(self.source), "--destination", str(output)])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(stdout.getvalue())["mode"], "PREVIEW_ONLY")
        self.assertFalse(output.exists())
        self.assertEqual(snapshot(self.source), before)

    def test_cli_refuses_copy_when_only_sampled(self):
        self.complete_case()
        output = self.base / "sample_output"
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            sorter.main(["--source", str(self.source), "--destination", str(output), "--max-files", "2", "--copy"])
        self.assertEqual(caught.exception.code, 2)
        self.assertFalse(output.exists())

    def test_batch_discovery_excludes_system_and_nested_collections(self):
        for name in ["case_one", "$RECYCLE.BIN", ".Spotlight-V100", "System Volume Information"]:
            folder = self.source / name
            folder.mkdir()
            (folder / "DICOMDIR").write_bytes(b"index")
        nested = self.source / "collection" / "nested_case"
        nested.mkdir(parents=True)
        (nested / "DICOMDIR").write_bytes(b"index")
        self.assertEqual([p.name for p in sorter.discover_cases(self.source)], ["case_one"])

    def test_initialize_suffix_preserves_original_case_name(self):
        self.assertEqual(sorter.case_folder_name(Path("G:/ExampleCaseA")), "ExampleCaseA_Initialize")
        self.assertEqual(sorter.case_folder_name(Path("G:/Example_CaseA/DICOM")), "Example_CaseA_Initialize")
        self.assertEqual(sorter.case_folder_name(self.source), "original_Initialize")
        with self.assertRaises(ValueError):
            sorter.case_folder_name(Path("G:/ExampleCaseA_Initialize"))

    def test_batch_can_create_copies_next_to_originals_without_changing_them(self):
        # Small real DICOM files, with a full 25-phase grid for the CLI.
        study, series_ids = generate_uid(), {axis: generate_uid() for axis in ["M", "AP", "FH", "RL"]}
        case = self.source / "20261109ABC"
        for axis, series in series_ids.items():
            for phase in range(1, 26):
                make_image(case / "DICOM" / f"IM_{axis}_{phase:04d}", axis,
                           study=study, series=series, phase=phase, phases=25)
        (case / "DICOMDIR").write_bytes(b"index retained as source metadata")
        before = snapshot(case)
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = sorter.main(["--source", str(self.source), "--batch", "--copy"])
        self.assertEqual(code, 0, stdout.getvalue())
        self.assertEqual(snapshot(case), before)
        target = self.source / "20261109ABC_Initialize"
        self.assertEqual(len(list((target / "4D_Qflow_M").glob("*.dcm"))), 25)
        self.assertEqual(len(list(target.iterdir())), 4)
        self.assertFalse((self.source / "classified").exists())
        self.assertTrue(case.exists())

    def test_batch_output_cannot_be_inside_any_other_original_case(self):
        for name in ["20261109ABC", "20261109DEF"]:
            case = self.source / name
            case.mkdir()
            (case / "DICOMDIR").write_bytes(b"index")
        target = self.source / "20261109DEF" / "classified"
        with self.assertRaises(ValueError):
            sorter.main(["--source", str(self.source), "--batch", "--destination", str(target), "--copy"])
        self.assertFalse(target.exists())

    def test_philips_private_object_with_rows_is_archived_not_misread_as_image(self):
        p = make_image(self.source / "XX_0001", "RL")
        ds = pydicom.dcmread(p)
        ds.SOPClassUID = "1.3.46.670589.11.0.0.12.2"
        ds.file_meta.MediaStorageSOPClassUID = ds.SOPClassUID
        del ds.ImageType
        ds.save_as(p, enforce_file_format=True)
        self.assertEqual(sorter.inspect_file(self.source, p).category, "OTHER")


if __name__ == "__main__":
    unittest.main()
