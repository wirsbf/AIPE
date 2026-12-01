#!/usr/bin/env python3
"""Unit and workflow tests for AIPE rescue engine."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "qemu-sandbox"))

import aipe_rescue as rescue  # noqa: E402


class AipeRescueTests(unittest.TestCase):
    def test_smart_evaluation_healthy_and_faulty(self):
        self.assertTrue(rescue.evaluate_smart_payload({"smart_status": {"passed": True}})["healthy"])
        bad_ata = {
            "smart_status": {"passed": True},
            "ata_smart_attributes": {"table": [{"id": 5, "name": "Reallocated_Sector_Ct", "raw": {"value": 3}}]},
        }
        verdict = rescue.evaluate_smart_payload(bad_ata)
        self.assertFalse(verdict["healthy"])
        self.assertIn("Reallocated_Sector_Ct", verdict["reasons"][0])

        bad_nvme = {"critical_warning": 1, "media_errors": 2}
        verdict2 = rescue.evaluate_smart_payload(bad_nvme)
        self.assertFalse(verdict2["healthy"])
        self.assertEqual(len(verdict2["reasons"]), 2)

    def test_encryption_magic_and_bsod_ocr_parser(self):
        self.assertEqual(rescue.detect_encryption_magic(b"LUKS\xba\xbe" + b"\x00" * 506), "luks")
        self.assertEqual(rescue.detect_encryption_magic(b"\xeb\x58\x90-FVE-FS-" + b"\x00" * 501), "bitlocker")
        self.assertIsNone(rescue.detect_encryption_magic(b"\x00" * 512))

        parsed = rescue.parse_bsod_ocr("Your PC ran into a problem\nStop code: INACCESSIBLE_BOOT_DEVICE\n0x0000007B\nWhat failed: vmd.sys")
        self.assertIn("0x0000007B", parsed["stopCodes"])
        self.assertIn("INACCESSIBLE_BOOT_DEVICE", parsed["stopCodes"])
        self.assertIn("vmd.sys", parsed["failingDrivers"])

    def test_stage0_circuit_breaker_blocks_triage_and_windows_inspect(self):
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "disk.img"
            img.write_bytes(b"\x00" * 1024 * 1024)
            env = {**os.environ, "XDG_STATE_HOME": str(Path(tmp) / "state")}
            res = subprocess.run(
                [sys.executable, str(REPO / "qemu-sandbox/aipe_rescue.py"), "triage", "--simulate-smart-fault", "Pending sector=12", str(img)],
                capture_output=True, text=True, check=True, env=env,
            )
            data = json.loads(res.stdout)
            self.assertEqual(data["stage0"]["circuitBreaker"], "TRIPPED")
            self.assertTrue(data["stage1"]["skipped"])

            res_win = subprocess.run(
                [sys.executable, str(REPO / "qemu-sandbox/aipe_rescue.py"), "inspect-windows", "--simulate-smart-fault", "SMART FAILED", str(img)],
                capture_output=True, text=True, env=env,
            )
            self.assertNotEqual(res_win.returncode, 0)
            self.assertIn("circuit breaker tripped", res_win.stderr)

    def test_secret_keyfile_permission_enforcement(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "recovery.key"
            key.write_text("123456-123456-123456-123456-123456-123456-123456-123456\n")
            key.chmod(0o644)
            with self.assertRaises(PermissionError):
                rescue._validate_secret_file(key)
            key.chmod(0o600)
            self.assertEqual(rescue._validate_secret_file(key), key.resolve())

    def test_salvage_plan_and_commit_repair_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env = {**os.environ, "XDG_STATE_HOME": str(tmp_path / "state")}
            src = tmp_path / "source.img"
            src.write_bytes(b"\x00" * 4096)
            out_dir = tmp_path / "salvage"
            res_sal = subprocess.run(
                [sys.executable, str(REPO / "qemu-sandbox/aipe_rescue.py"), "salvage-plan", str(src), str(out_dir)],
                capture_output=True, text=True, check=True, env=env,
            )
            plan = json.loads(res_sal.stdout)
            self.assertTrue(plan["spaceSufficient"])

            # Tier 2 transactional commit test (filtering temporaryOverlayOnly patches + rollback)
            target_cfg = tmp_path / "fstab"
            target_cfg.write_text("UUID=deadbeef /mnt/bad ext4 defaults 0 0\n")
            manifest = tmp_path / "manifest.json"
            manifest.write_text(json.dumps({
                "repairId": "rep-001",
                "target": str(src),
                "sandboxVerified": True,
                "blockDevices": [],
                "changes": [
                    {"destPath": str(tmp_path / "temp_vmd"), "afterContent": "skip", "temporaryOverlayOnly": True},
                    {"destPath": str(target_cfg), "afterContent": "UUID=deadbeef /mnt/bad ext4 defaults,nofail 0 0\n", "temporaryOverlayOnly": False},
                ],
            }))
            backup_dir = tmp_path / "backups"

            # Wrong confirmation token must fail
            bad_commit = subprocess.run(
                [sys.executable, str(REPO / "qemu-sandbox/aipe_rescue.py"), "commit-repair",
                 "--repair-id", "rep-001", "--confirm-token", "WRONG", "--manifest", str(manifest), "--backup-dir", str(backup_dir)],
                capture_output=True, text=True, env=env,
            )
            self.assertNotEqual(bad_commit.returncode, 0)

            ok_commit = subprocess.run(
                [sys.executable, str(REPO / "qemu-sandbox/aipe_rescue.py"), "commit-repair",
                 "--repair-id", "rep-001", "--confirm-token", "CONFIRM:rep-001", "--manifest", str(manifest), "--backup-dir", str(backup_dir)],
                capture_output=True, text=True, check=True, env=env,
            )
            commit_res = json.loads(ok_commit.stdout)
            self.assertEqual(commit_res["appliedCount"], 1)
            self.assertFalse((tmp_path / "temp_vmd").exists())
            self.assertIn("nofail", target_cfg.read_text())

            # Rollback must restore original
            subprocess.run(["sh", commit_res["rollbackScript"]], check=True)
            self.assertNotIn("nofail", target_cfg.read_text())

            # Report export
            rep_input = tmp_path / "rep_input.json"
            rep_input.write_text(json.dumps({"target": str(src), "status": "verified", "baseSha256": "abc", "summary": "Test ok", "diff": "-old\n+new\n"}))
            rep_res = subprocess.run(
                [sys.executable, str(REPO / "qemu-sandbox/aipe_rescue.py"), "export-report", str(rep_input)],
                capture_output=True, text=True, check=True, env=env,
            )
            rep_out = json.loads(rep_res.stdout)
            self.assertTrue(Path(rep_out["markdown"]).is_file())
            self.assertTrue(Path(rep_out["json"]).is_file())

    def test_admission_reports_ram_storage_and_fixtures(self):
        adm = rescue.admission_status()
        self.assertGreater(adm["totalRamMib"], 0)
        self.assertIn("windowsGuestRamMib", adm)
        self.assertIsInstance(adm["fixturesMounted"], bool)
        self.assertIsInstance(adm["workspaceStorage"]["isRamOverlay"], bool)
        self.assertIsInstance(adm["writableDestinations"], list)


if __name__ == "__main__":
    unittest.main()
