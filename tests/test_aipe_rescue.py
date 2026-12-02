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
        self.assertIn("ovmfMsCode", adm)
        self.assertIn("ovmfMsVars", adm)
        self.assertIn("regedAvailable", adm)
        self.assertIsInstance(adm["fixturesMounted"], bool)
        self.assertIsInstance(adm["workspaceStorage"]["isRamOverlay"], bool)
        self.assertIsInstance(adm["writableDestinations"], list)

    def test_bsod_ocr_expanded_stopcodes_and_boot_states(self):
        parsed = rescue.parse_bsod_ocr(
            "Stop code: CRITICAL_STRUCTURE_CORRUPTION 0xc000021a iaStorVD.sys"
        )
        self.assertIn("CRITICAL_STRUCTURE_CORRUPTION", parsed["stopCodes"])
        self.assertIn("0xC000021A", parsed["stopCodes"])
        self.assertIn("iaStorVD.sys", parsed["failingDrivers"])

        winre = rescue.parse_bsod_ocr("Recovery: Your PC/Device needs to be repaired winload.efi")
        self.assertTrue(winre["recoveryDetected"])
        self.assertFalse(winre["bitlockerPromptDetected"])

        bitlk = rescue.parse_bsod_ocr("BitLocker: Enter the recovery key for this drive")
        self.assertTrue(bitlk["bitlockerPromptDetected"])

    def test_windows_ovmf_selection_and_boot_classification(self):
        sys.path.insert(0, str(REPO / "qemu-sandbox"))
        import aipe_windows

        code, vars_p, sec = aipe_windows.select_ovmf_firmware({
            "ovmfMsCode": "/usr/share/OVMF/OVMF_CODE_4M.ms.fd",
            "ovmfMsVars": "/usr/share/OVMF/OVMF_VARS_4M.ms.fd",
            "ovmfCode": "/usr/share/OVMF/OVMF_CODE_4M.fd",
            "ovmfVars": "/usr/share/OVMF/OVMF_VARS_4M.fd",
        })
        self.assertEqual(sec, True)
        self.assertTrue(vars_p.endswith(".ms.fd"))

        # Must never enable Secure Boot with blank OVMF_VARS when .ms.fd vars is missing
        code2, vars2, sec2 = aipe_windows.select_ovmf_firmware({
            "ovmfMsCode": None,
            "ovmfMsVars": None,
            "ovmfSecbootCode": "/usr/share/OVMF/OVMF_CODE_4M.secboot.fd",
            "ovmfCode": "/usr/share/OVMF/OVMF_CODE_4M.fd",
            "ovmfVars": "/usr/share/OVMF/OVMF_VARS_4M.fd",
        })
        self.assertEqual(sec2, False)
        self.assertEqual(code2, "/usr/share/OVMF/OVMF_CODE_4M.fd")

        self.assertEqual(
            aipe_windows._classify_boot_outcome(
                {"stopCodes": ["INACCESSIBLE_BOOT_DEVICE"]},
                qemu_exit_code=0, has_screenshot=True, qemu_stderr="",
            ),
            "bsod",
        )
        self.assertEqual(
            aipe_windows._classify_boot_outcome(
                {"stopCodes": [], "recoveryDetected": True},
                qemu_exit_code=None, has_screenshot=True, qemu_stderr="",
            ),
            "winre_recovery",
        )
        self.assertEqual(
            aipe_windows._classify_boot_outcome(
                {"stopCodes": []},
                qemu_exit_code=1, has_screenshot=False, qemu_stderr="qemu failed",
            ),
            "qemu_error",
        )

    def test_system_hive_resolves_current_controlset_sys_and_preserves_siblings(self):
        from unittest import mock
        sys.path.insert(0, str(REPO / "qemu-sandbox"))
        import aipe_windows

        xml_before = """<hive><node name="ROOT">
          <node name="Select"><value key="Current" type="dword" value="2"/></node>
          <node name="ControlSet002">
            <node name="Services">
              <node name="stornvme">
                <value key="Start" type="dword" value="3"/>
                <value key="Type" type="dword" value="1"/>
                <value key="ImagePath" type="expandstring" value="\\SystemRoot\\System32\\drivers\\stornvme.sys"/>
                <node name="StartOverride"><value key="0" type="dword" value="3"/></node>
              </node>
              <node name="MyBadSvc">
                <value key="Start" type="dword" value="1"/>
                <value key="ImagePath" type="expandstring" value="\\SystemRoot\\System32\\drivers\\myfault.sys"/>
              </node>
            </node>
          </node>
        </node></hive>"""

        xml_after = xml_before.replace('value="3"', 'value="0"').replace('<value key="Start" type="dword" value="1"/>', '<value key="Start" type="dword" value="4"/>')
        seen_reg_payloads = []
        xml_calls = [xml_before, xml_after, xml_after, xml_after]

        def fake_sub_run(cmd, **kwargs):
            if cmd[0] == "hivexml":
                out = xml_calls.pop(0)
                return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
            if cmd[0] == "reged":
                seen_reg_payloads.append(Path(cmd[-1]).read_text(encoding="utf-8"))
                return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="")
            raise AssertionError(f"Unexpected cmd: {cmd}")

        with tempfile.TemporaryDirectory() as tmp:
            hive = Path(tmp) / "SYSTEM"
            hive.write_bytes(b"regf")
            with mock.patch("shutil.which", side_effect=lambda x: f"/usr/bin/{x}"), mock.patch("subprocess.run", side_effect=fake_sub_run):
                res1 = aipe_windows._apply_hivex_start_value(hive, "stornvme", 0, clear_start_override=True)
                self.assertEqual(res1["controlSet"], "ControlSet002")
                self.assertTrue(res1["imagePathPreserved"])
                self.assertTrue(res1["clearedStartOverride"])
                self.assertIn("[HKEY_LOCAL_MACHINE\\SYSTEM\\ControlSet002\\Services\\stornvme\\StartOverride]", seen_reg_payloads[0])

                # Resolve myfault.sys via ImagePath to MyBadSvc
                res2 = aipe_windows._apply_hivex_start_value(hive, "myfault.sys", 4)
                self.assertEqual(res2["serviceKey"], "MyBadSvc")
                self.assertIn("[HKEY_LOCAL_MACHINE\\SYSTEM\\ControlSet002\\Services\\MyBadSvc]", seen_reg_payloads[1])

    def test_unlock_volume_zero_argv_bitlocker_and_per_fstype_mount(self):
        from unittest import mock
        recorded = []

        def fake_sudo(cmd, **kwargs):
            recorded.append(list(cmd))
            if cmd[:3] == ["blkid", "-s", "TYPE"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="xfs\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            kf = tmp_path / "recovery.key"
            secret = "111111-222222-333333-444444-555555-666666-777777-888888"
            kf.write_text(secret + "\n", encoding="utf-8")
            os.chmod(kf, 0o600)
            mp = tmp_path / "mnt"
            ns = type("Args", (), {"device": "/dev/sda3", "keyfile": str(kf), "mount_point": str(mp), "type": "bitlocker", "name": "bitlk_test"})()
            with mock.patch.object(rescue, "sudo_cmd", side_effect=fake_sudo), mock.patch("shutil.which", return_value="/usr/sbin/cryptsetup"):
                rc = rescue.cmd_unlock_volume(ns)
            self.assertEqual(rc, 0)
            crypt_cmd = recorded[0]
            self.assertEqual(crypt_cmd[:4], ["cryptsetup", "open", "--type", "bitlk"])
            for arg in crypt_cmd:
                self.assertNotIn(secret, arg)
            mount_cmd = recorded[-1]
            self.assertEqual(mount_cmd[:3], ["mount", "-o", "ro,norecovery"])

    def test_transactional_block_rw_expands_partitions_and_commits_base64(self):
        import base64
        from unittest import mock
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(list(cmd))
            if cmd[:3] == ["lsblk", "-ln", "-o"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="/dev/nvme0n1\n/dev/nvme0n1p1\n/dev/nvme0n1p2\n", stderr="")
            if cmd[:2] == ["findmnt", "-nr"] and cmd[-1] == "/dev/nvme0n1p2":
                return subprocess.CompletedProcess(cmd, 0, stdout="/mnt/busy /dev/nvme0n1p2\n", stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

        with mock.patch("pathlib.Path.is_block_device", return_value=True), \
             mock.patch("shutil.which", return_value="/usr/bin/lsblk"), \
             mock.patch.object(rescue, "run_cmd", side_effect=fake_run):
            with self.assertRaises(RuntimeError):
                with rescue.transactional_block_rw([Path("/dev/nvme0n1")]):
                    pass

        # Binary base64 commit-repair
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target_bin = tmp_path / "BOOTX64.EFI"
            target_bin.write_bytes(b"OLD_EFI")
            manifest = tmp_path / "m.json"
            manifest.write_text(json.dumps({
                "repairId": "rep-bin",
                "target": str(target_bin),
                "sandboxVerified": True,
                "blockDevices": [],
                "changes": [{
                    "destPath": str(target_bin),
                    "afterBase64": base64.b64encode(b"MZ_NEW_EFI").decode("ascii"),
                    "temporaryOverlayOnly": False,
                }],
            }))
            env = dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state"))
            ok = subprocess.run(
                [sys.executable, str(REPO / "qemu-sandbox/aipe_rescue.py"), "commit-repair",
                 "--repair-id", "rep-bin", "--confirm-token", "CONFIRM:rep-bin",
                 "--manifest", str(manifest), "--backup-dir", str(tmp_path / "bkp")],
                capture_output=True, text=True, check=True, env=env,
            )
            self.assertEqual(target_bin.read_bytes(), b"MZ_NEW_EFI")
            out = json.loads(ok.stdout)
            subprocess.run(["sh", out["rollbackScript"]], check=True)
            self.assertEqual(target_bin.read_bytes(), b"OLD_EFI")


    def test_guestfish_find_leading_slash_normalization(self):
        from unittest import mock

        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["qemu-img", "info"]:
                return subprocess.CompletedProcess(cmd, 0, stdout='{"format": "raw"}', stderr="")
            if "list-filesystems" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="/dev/sda1: vfat\n", stderr="")
            if "-find" in cmd:
                # guestfish find / omits leading '/'
                return subprocess.CompletedProcess(cmd, 0, stdout="efi\nefi/microsoft\nefi/microsoft/boot/bootmgfw.efi\nefi/microsoft/boot/bcd\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "disk.raw"
            img.write_bytes(b"\x00" * 1024)
            with mock.patch.object(rescue, "run_cmd", side_effect=fake_run):
                res = rescue.inspect_os_via_guestfish(img)
        self.assertEqual(res["osDetected"], "windows")
        self.assertEqual(res["windows"]["bootmgfwPath"], "/efi/microsoft/boot/bootmgfw.efi")
        self.assertTrue(res["windows"]["hasBcd"])
        self.assertFalse(res["windows"]["hasFallbackBootx64"])


if __name__ == "__main__":
    unittest.main()
