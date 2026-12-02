#!/usr/bin/env python3
"""Unit tests for tools/aipe-usb.py dual-partition USB provisioning and base/app separation."""

import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("aipe_usb", REPO / "tools/aipe-usb.py")
aipe_usb = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(aipe_usb)


class AipeUsbTests(unittest.TestCase):
    def test_compute_p3_start_sector_respects_headroom_and_bounds(self):
        # 64 GiB USB + 2 GiB ISO -> defaults to 3072 MiB (6291456 sectors)
        sec = aipe_usb.compute_p3_start_sector(2 * 1024**3, 60 * 1024**3)
        self.assertEqual(sec, (3072 * 1024 * 1024) // 512)

        # Tiny 3.2 GiB USB + 2.0 GiB ISO -> shrinks reserve below 3072 MiB to keep >= 512 MiB p3
        sec_small = aipe_usb.compute_p3_start_sector(2 * 1024**3, int(3.2 * 1024**3))
        self.assertLess(sec_small, (3072 * 1024 * 1024) // 512)
        self.assertGreater(sec_small, (2 * 1024 * 1024 * 1024) // 512)

        with self.assertRaises(ValueError):
            aipe_usb.compute_p3_start_sector(2 * 1024**3, int(2.2 * 1024**3))

    def test_verify_target_device_rejects_internal_and_mounted_disks(self):
        nvme_json = json.dumps({"blockdevices": [{"name": "nvme0n1", "path": "/dev/nvme0n1", "size": 10**12, "tran": "nvme", "rm": False, "type": "disk", "mountpoints": [None], "children": [{"mountpoints": ["/"]}]}]})
        usb_root_json = json.dumps({"blockdevices": [{"name": "sda", "path": "/dev/sda", "size": 60 * 10**9, "tran": "usb", "rm": True, "type": "disk", "mountpoints": [None], "children": [{"mountpoints": ["/home"]}]}]})
        with mock.patch("pathlib.Path.is_block_device", return_value=True):
            with mock.patch.object(aipe_usb, "run_cmd", return_value=subprocess.CompletedProcess([], 0, stdout=nvme_json, stderr="")):
                with self.assertRaises(PermissionError):
                    aipe_usb._verify_target_device(Path("/dev/nvme0n1"))
            with mock.patch.object(aipe_usb, "run_cmd", return_value=subprocess.CompletedProcess([], 0, stdout=usb_root_json, stderr="")):
                with self.assertRaises(PermissionError):
                    aipe_usb._verify_target_device(Path("/dev/sda"))

    def test_stage_persistence_tree_and_sfdisk_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = Path(tmp)
            dsh_src = w / "dsh_src"
            dsh_src.mkdir()
            (dsh_src / "marker.txt").write_text("v2", encoding="utf-8")
            p3_root = w / "p3"
            p3_root.mkdir()
            aipe_usb._stage_persistence_tree(p3_root, dsh_dir=dsh_src)

            conf = (p3_root / "persistence.conf").read_text(encoding="utf-8")
            self.assertIn("/home union", conf)
            self.assertIn("/opt union", conf)
            self.assertIn("/etc/NetworkManager/system-connections union", conf)
            self.assertTrue((p3_root / "aipe-data").is_dir())
            self.assertTrue((p3_root / "aipe-apps").is_dir())
            self.assertEqual((p3_root / "opt/rw/aipe/deepseek-harness/marker.txt").read_text(encoding="utf-8"), "v2")

        iso_dump = (
            "label: gpt\n"
            "device: /tmp/new.iso\n"
            "first-lba: 64\n"
            "last-lba: 4140048\n"
            '/tmp/new.iso1 : start= 64, size= 4133328, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7, name="ISO9660"\n'
            '/tmp/new.iso2 : start= 4133392, size= 6656, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, name="Appended2"\n'
        )
        p3_line = '/dev/sda3 : start= 6291456, size= 10000000, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4, uuid=11111111-2222-3333-4444-555555555555, name="AIPE_PERSIST"'
        merged = aipe_usb.merge_base_iso_with_p3(iso_dump, Path("/tmp/new.iso"), Path("/dev/sda"), p3_line)
        self.assertNotIn("last-lba:", merged)
        self.assertIn("/dev/sda1 : start= 64", merged)
        self.assertIn("/dev/sda2 : start= 4133392", merged)
        self.assertIn("uuid=11111111-2222-3333-4444-555555555555", merged)

    def test_synthetic_install_and_upgrade_base_preserves_p3_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = Path(tmp)
            # Create two synthetic GPT ISOs (v1 = 12 MiB, v2 = 14 MiB) + 128 MiB sparse USB image
            iso1 = w / "v1.iso"
            iso2 = w / "v2.iso"
            for idx, (iso, sz_mib) in enumerate(((iso1, 12), (iso2, 14)), start=1):
                subprocess.run(["truncate", "-s", f"{sz_mib}M", str(iso)], check=True)
                p1_sz = (sz_mib - 4) * 2048
                script = (
                    "label: gpt\n"
                    f"size={p1_sz}, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7, name=\"ISO9660\"\n"
                    'size=2048, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, name="Appended2"\n'
                )
                subprocess.run(["sfdisk", str(iso)], input=script, text=True, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with iso.open("r+b") as fh:
                    fh.seek(1024 * 1024)
                    fh.write(f"BASE_ISO_V{idx}".encode("ascii"))

            usb = w / "usb.img"
            subprocess.run(["truncate", "-s", "256M", str(usb)], check=True)

            ns1 = type("Args", (), {"iso": str(iso1), "device": str(usb), "reserve_mib": 32, "workbuddy_deb": None, "dsh_dir": None, "yes": True})()
            # Bypass >512MiB check helper only via small reserve_mib check: wait 256M - 32M = 224M < 512M -> use 640M sparse file!
            subprocess.run(["truncate", "-s", "640M", str(usb)], check=True)
            self.assertEqual(aipe_usb.cmd_install(ns1), 0)
            subprocess.run(["sfdisk", "--verify", str(usb)], check=True, stdout=subprocess.DEVNULL)

            # Read Partition 3 raw ext4 superblock/data before upgrade-base
            layout1 = json.loads(subprocess.check_output(["sfdisk", "--json", str(usb)], text=True))["partitiontable"]
            self.assertEqual(len(layout1["partitions"]), 3)
            p3_uuid_before = layout1["partitions"][2]["uuid"]
            p3_start = layout1["partitions"][2]["start"] * 512
            with usb.open("rb") as fh:
                fh.seek(p3_start)
                p3_head_before = fh.read(4096)

            ns2 = type("Args", (), {"iso": str(iso2), "device": str(usb), "refresh_dsh": False, "yes": True})()
            self.assertEqual(aipe_usb.cmd_upgrade_base(ns2), 0)
            subprocess.run(["sfdisk", "--verify", str(usb)], check=True, stdout=subprocess.DEVNULL)

            layout2 = json.loads(subprocess.check_output(["sfdisk", "--json", str(usb)], text=True))["partitiontable"]
            self.assertEqual(layout2["partitions"][2]["uuid"], p3_uuid_before)
            with usb.open("rb") as fh:
                fh.seek(1024 * 1024)
                self.assertEqual(fh.read(11), b"BASE_ISO_V2")
                fh.seek(p3_start)
                self.assertEqual(fh.read(4096), p3_head_before)

            # Stage self-upgrade targeting usb image and verify templated sfdisk & checksum metadata
            stage_root = w / "mnt_aipe_usb"
            stage_root.mkdir()
            ns_stg = type("Args", (), {"iso": str(iso2), "disk": str(usb), "stage_dir": str(stage_root), "refresh_dsh": True})()
            self.assertEqual(aipe_usb.cmd_stage_self_upgrade(ns_stg), 0)
            up_dir = stage_root / ".aipe-upgrade"
            self.assertTrue((up_dir / "pending.iso").is_file())
            meta = (up_dir / "pending.meta").read_text(encoding="utf-8")
            self.assertIn("REFRESH_DSH=1", meta)
            self.assertIn(f"EXPECTED_SIZE={iso2.stat().st_size}", meta)
            tmpl = (up_dir / "pending.sfdisk").read_text(encoding="utf-8")
            self.assertIn("device: __DISK_DEV__", tmpl)
            self.assertIn("__P1_DEV__ :", tmpl)
            self.assertIn("__P3_DEV__ :", tmpl)
            self.assertIn(p3_uuid_before, tmpl)


if __name__ == "__main__":
    unittest.main()
