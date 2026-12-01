#!/usr/bin/env bash
set -euo pipefail

echo "=== AIPE_GUEST_E2E_START ==="
uname -a
cat /etc/os-release
echo "AIPE_VERSION=$(cat /usr/local/share/aipe/version 2>/dev/null || echo MISSING)"

echo "=== [1/8] Verify required binaries & configs ==="
for bin in \
  aipe-rescue aipe-linux-mvp aipe-workbuddy aipe-update dsh \
  plymouth chntpw dislocker hivexget hivexsh usbmuxd idevicepair \
  ddrescue smartctl nvme gparted testdisk photorec tesseract swtpm \
  qemu-system-x86_64 guestfish lvm mdadm cryptsetup ibus-daemon; do
  p=$(command -v "$bin" || true)
  if [ -z "$p" ]; then
    echo "MISSING_BIN: $bin"; exit 1
  fi
  echo "  BIN $bin -> $p"
done
test -f /home/user/.dsh/AGENTS.md || test -f /etc/skel/.dsh/AGENTS.md
test -f /usr/share/applications/workbuddy.desktop
test -f /usr/share/applications/deepseek-harness.desktop
ls /usr/share/xsessions/gnome*.desktop >/dev/null
test -f /usr/share/plymouth/themes/aipe-twilight/aipe-twilight.plymouth
test -f /usr/share/themes/WhiteSur-Light-pink/index.theme
test -f /usr/share/themes/WhiteSur-Dark-solid/index.theme
test -f /usr/share/icons/Colloid/index.theme
test -f /usr/share/icons/AIPE-Live/index.theme
grep -q 'vmd' /etc/initramfs-tools/modules
grep -q 'ipheth' /etc/initramfs-tools/modules
echo "--- Icon & Plymouth & Initrd Diagnostics ---"
ls -la /usr/share/icons/AIPE-Live/scalable/apps/deepseek* /usr/share/icons/hicolor/*/apps/deepseek* /opt/aipe/deepseek-harness/resources/ 2>&1 || true
cat /usr/share/applications/deepseek-harness.desktop
readlink -f /usr/share/icons/AIPE-Live/scalable/apps/deepseek-harness.svg 2>&1 || true
plymouth-set-default-theme || true
lsinitramfs /run/live/medium/live/initrd.img* 2>/dev/null | grep -E 'aipe-twilight|vmd\.ko|ipheth\.ko' | head -n 15 || true
echo "CHECK_BINARIES_CONFIG_OK"

echo "=== [2/7] Verify kernel RO=1 lock on attached NVMe/SATA/USB disks & zero auto-mount ==="
lsblk -o NAME,PATH,RO,TYPE,FSTYPE,MOUNTPOINTS
for dev in /dev/nvme0n1 /dev/sda; do
  test -b "$dev"
  ro=$(lsblk -dn -o RO "$dev" | tr -d ' ')
  test "$ro" = "1" || { echo "EXPECTED_RO_1 on $dev, got $ro"; exit 1; }
  mounts=$(lsblk -ln -o MOUNTPOINT "$dev" | grep -v '^$' || true)
  test -z "$mounts" || { echo "UNEXPECTED_AUTOMOUNT on $dev: $mounts"; exit 1; }
done
echo "CHECK_RO_AND_NO_AUTOMOUNT_OK"

echo "=== [3/7] Verify Stage 0/1 hardware triage on NVMe Linux + SATA disks ==="
aipe-rescue triage /dev/nvme0n1 /dev/sda > /tmp/triage.json
python3 - <<'PY'
import json
data = json.load(open('/tmp/triage.json'))
assert data['stage0']['circuitBreaker'] == 'OK', data
assert data['admission']['kvmAvailable'] or data['admission']['availableRamMib'] > 0
assert len(data['stage1']['blockDevices']) >= 2
print("TRIAGE_JSON_OK")
PY

echo "=== [4/7] Verify Stage 0 SMART circuit breaker trips and blocks inspection ==="
aipe-rescue triage --simulate-smart-fault "Reallocated_Sector_Ct=16" /dev/nvme0n1 > /tmp/triage_bad.json
python3 - <<'PY'
import json
data = json.load(open('/tmp/triage_bad.json'))
assert data['stage0']['circuitBreaker'] == 'TRIPPED'
assert data['stage1']['skipped'] is True
print("STAGE0_CIRCUIT_BREAKER_OK")
PY

echo "=== [5/7] Verify NTFS RO mount, write-denial, and rw-rejection ==="
truncate -s 32M /var/tmp/ntfs-probe.img
mkntfs -F -Q -L AIPE_NTFS /var/tmp/ntfs-probe.img >/dev/null
printf 'AIPE NTFS probe\n' > /var/tmp/probe.txt
ntfscp -f /var/tmp/ntfs-probe.img /var/tmp/probe.txt /probe.txt >/dev/null
sha_before=$(sha256sum /var/tmp/ntfs-probe.img | awk '{print $1}')
loop_dev=$(sudo losetup --find --show --read-only --partscan /var/tmp/ntfs-probe.img)
trap 'sudo losetup -d "$loop_dev" 2>/dev/null || true' EXIT
sudo blockdev --setro "$loop_dev"
udisksctl mount -b "$loop_dev" >/tmp/udisk_mount.txt
mnt=$(findmnt -nr -S "$loop_dev" -o TARGET)
grep -q 'AIPE NTFS probe' "$mnt/probe.txt"
if touch "$mnt/should_fail" 2>/dev/null; then
  echo "NTFS_WRITE_SHOULD_HAVE_FAILED"; exit 1
fi
udisksctl unmount -b "$loop_dev" >/dev/null
if udisksctl mount -b "$loop_dev" -o rw 2>/dev/null; then
  echo "NTFS_RW_MOUNT_SHOULD_HAVE_FAILED"; exit 1
fi
sudo losetup -d "$loop_dev"
trap - EXIT
sha_after=$(sha256sum /var/tmp/ntfs-probe.img | awk '{print $1}')
test "$sha_before" = "$sha_after"
echo "CHECK_NTFS_RO_OK"

echo "=== [6/8] Verify DSH bundled plugins, Skills, Client UI, Main WMClass/Icon, and WorkBuddy API probe ==="
ELECTRON_RUN_AS_NODE=1 /opt/aipe/deepseek-harness/deepseek-harness -e '
const fs = require("fs");
const path = require("path");
const base = "/opt/aipe/deepseek-harness/resources/app.asar";
console.log("APP_PACKAGE_JSON:", fs.readFileSync(path.join(base, "package.json"), "utf8").trim());
for (const sub of ["dsh/node_modules/@aipe/dsh-repair", "dsh/node_modules/@aipe/dsh-repair-tool", "dsh/node_modules/dsh-ccsub"]) {
  const full = path.join(base, sub);
  console.log("DIR:", sub, fs.readdirSync(full));
}
const patchYml = fs.readFileSync(path.join(base, "dsh/node_modules/@aipe/dsh-repair/cordis.patch.yml"), "utf8");
for (const k of ["aipe-repair-ui", "tool-skill", "dsh-repair-tool", "preset-repair"]) {
  if (!patchYml.includes(k)) throw new Error("Missing in cordis.patch.yml: " + k);
}
const toolsMjs = fs.readFileSync(path.join(base, "dsh/node_modules/@aipe/dsh-repair-tool/rescue-tools.mjs"), "utf8");
for (const t of ["hardware_triage", "inspect_windows_boot", "commit_physical_repair", "aipe-rescue", "tools/pre-execute", "additionalProperties: true"]) {
  if (!toolsMjs.includes(t)) throw new Error("Missing in rescue-tools.mjs: " + t);
}
const clientJs = fs.readFileSync(path.join(base, "dsh/node_modules/@aipe/dsh-repair/client.js"), "utf8");
for (const s of ["tool.call.toolview", "sidebar.right.pane.tab", "shell.overlay"]) {
  if (!clientJs.includes(s)) throw new Error("Missing in client.js: " + s);
}
const welcomeJs = fs.readFileSync(path.join(base, "lib/welcome/welcome.js"), "utf8");
if (!welcomeJs.includes("skip-entry")) throw new Error("Missing skip-entry in lib/welcome/welcome.js");
const aipeProfile = fs.readFileSync("/opt/aipe/deepseek-harness/aipe-profile.json", "utf8");
if (!aipeProfile.includes("dsh-ccsub")) throw new Error("Missing dsh-ccsub in aipe-profile.json");
const mainJs = fs.readFileSync(path.join(base, "lib/main.js"), "utf8");
console.log("MAIN_JS_TAIL:\n" + mainJs.slice(-5000));
const dshPkg = JSON.parse(fs.readFileSync(path.join(base, "dsh/node_modules/@deepseek-ai/dsh/package.json"), "utf8"));
for (const dep of ["@aipe/dsh-repair", "dsh-ccsub"]) {
  if (!dshPkg.dependencies?.[dep]) throw new Error("Missing bundled plugin dependency in @deepseek-ai/dsh/package.json: " + dep);
}
(async () => {
  const { default: SkillService } = await import("file://" + path.join(base, "dsh/node_modules/@deepseek-ai/dsh-skill/lib/index.js"));
  const { registerAipeSkills } = await import("file://" + path.join(base, "dsh/node_modules/@aipe/dsh-repair-tool/skills.mjs"));
  const { Context } = await import("file://" + path.join(base, "dsh/node_modules/@deepseek-ai/cordis/lib/index.js"));
  const rootCtx = new Context();
  await rootCtx.plugin(SkillService);
  registerAipeSkills(rootCtx);
  const loaded = await Promise.all([
    "hardware-triage", "linux-boot-repair", "windows-boot-rescue",
    "data-salvage", "encrypted-volume", "network-rescue", "unattended-deploy"
  ].map(name => rootCtx.skills.get(name)));
  for (const def of loaded) {
    if (!def || typeof def.source !== "string" || typeof def.content !== "string") {
      throw new Error("Skill failed upstream SkillRegistry validation: " + JSON.stringify(def));
    }
  }
  console.log("DSH_SKILLS_REGISTRY_ALL_7_OK");
  await rootCtx.fiber.dispose();
  console.log("DSH_BUNDLED_REPAIR_PLUGINS_IN_ASAR_OK");
})().catch(err => { console.error(err); process.exit(1); });
'
test -f /etc/gai.conf
grep -q 'NODE_OPTIONS=.*ipv4first' /etc/environment.d/50-aipe-path.conf
grep -Fq 'XDG_DOCUMENTS_DIR="$HOME/Documents"' /etc/skel/.config/user-dirs.dirs
dsh --help 2>&1 | head -n 15 || true
mkdir -p "$HOME/.dsh/profiles/e2e-check"
cp /opt/aipe/deepseek-harness/aipe-profile.json "$HOME/.dsh/profiles/e2e-check/package.json"
dsh --profile e2e-check --host 127.0.0.1 --port 14569 --no-open >/tmp/dsh_e2e_check.log 2>&1 &
DSH_CHECK_PID=$!
for _ in $(seq 1 20); do
  if grep -q "dsh web:" /tmp/dsh_e2e_check.log 2>/dev/null; then break; fi
  sleep 0.5
done
cat /tmp/dsh_e2e_check.log
if grep -E "did not activate|ModuleNotFoundError|Cannot find package" /tmp/dsh_e2e_check.log; then
  kill "$DSH_CHECK_PID" 2>/dev/null || true
  exit 1
fi
ccsub_code=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:14569/plugins/dsh-ccsub/status || echo 000)
kill "$DSH_CHECK_PID" 2>/dev/null || true
wait "$DSH_CHECK_PID" 2>/dev/null || true
test "$ccsub_code" = "200" -o "$ccsub_code" = "401"
rm -rf "$HOME/.dsh/profiles/e2e-check" /tmp/dsh_e2e_check.log
python3 - <<'PY'
import importlib.machinery, importlib.util
loader = importlib.machinery.SourceFileLoader("wb", "/usr/local/bin/aipe-workbuddy")
spec = importlib.util.spec_from_loader("wb", loader)
mod = importlib.util.module_from_spec(spec)
loader.exec_module(mod)
ver, url, sha = mod.fetch_release_metadata()
print(f"WORKBUDDY_METADATA_OK {ver} {sha[:12]}")
PY

echo "=== [7/8] Verify non-root physical disk inspection, Tier 2 commit & report export ==="
test -f /etc/profile.d/aipe-path.sh
test -f /etc/environment.d/50-aipe-path.conf
aipe-rescue inspect-windows /dev/sda > /tmp/win_inspect.json
python3 - <<'PY'
import json
d = json.load(open('/tmp/win_inspect.json'))
assert d['probe']['osDetected'] == 'windows', d
assert d['probe']['windows']['efiPartition'] == '/dev/sda1', d
print("NONROOT_WINDOWS_DISK_INSPECT_OK")
PY
aipe-rescue salvage-plan /dev/nvme0n1 /var/tmp/salvage-test
echo "=== [7b/8] Verify swtpm TPM2 startup & Tesseract BSOD OCR pipeline ==="
mkdir -p /var/tmp/tpm-test
swtpm socket --daemon --pid file=/var/tmp/tpm-test/swtpm.pid --tpmstate dir=/var/tmp/tpm-test --ctrl type=unixio,path=/var/tmp/tpm-test/swtpm.sock --tpm2
test -S /var/tmp/tpm-test/swtpm.sock
kill "$(cat /var/tmp/tpm-test/swtpm.pid)" 2>/dev/null || true
aipe-rescue ocr-screen /mnt/t/bsod_probe.png > /tmp/ocr.json
python3 - <<'PY'
import json
d = json.load(open('/tmp/ocr.json'))
assert 'INACCESSIBLE_BOOT_DEVICE' in d['stopCodes'], d
assert '0x0000007B' in d['stopCodes'], d
assert any(x.lower() == 'storahci.sys' for x in d['failingDrivers']), d
print("SWTPM_AND_BSOD_OCR_OK")
PY

echo "=== [7c/8] Verify Tier 2 commit, rollback & report export ==="
cat > /var/tmp/test-target.conf <<'EOF'
UUID=1111 / ext4 defaults 0 0
EOF
cat > /var/tmp/test-manifest.json <<'EOF'
{
  "repairId": "e2e-rep-01",
  "target": "/var/tmp/test-target.conf",
  "sandboxVerified": true,
  "blockDevices": [],
  "changes": [
    {
      "destPath": "/var/tmp/test-target.conf",
      "afterContent": "UUID=1111 / ext4 defaults,nofail 0 0\n",
      "temporaryOverlayOnly": false
    }
  ]
}
EOF
aipe-rescue commit-repair --repair-id e2e-rep-01 --confirm-token CONFIRM:e2e-rep-01 --manifest /var/tmp/test-manifest.json --backup-dir /var/tmp/e2e-bkp >/tmp/commit.json
grep -q 'nofail' /var/tmp/test-target.conf
sh /var/tmp/e2e-bkp/rollback.sh
! grep -q 'nofail' /var/tmp/test-target.conf
echo '{"target":"/dev/nvme0n1","status":"passed","baseSha256":"0000","summary":"E2E verified"}' > /var/tmp/rep_in.json
aipe-rescue export-report --report-id e2e-report /var/tmp/rep_in.json
test -f "${XDG_STATE_HOME:-$HOME/.local/state}/aipe/reports/e2e-report.md"
ls "${XDG_STATE_HOME:-$HOME/.local/state}/aipe/telemetry/"*.json >/dev/null

if [ -f /mnt/t/debian13-seed.qcow2 ]; then
  echo "=== [8/8] Verify real Debian 13 fstab & grub boot failure CoW sandbox repair inside Live ==="
  mkdir -p /var/tmp/fx/qemu-sandbox /var/tmp/fx/test-fixtures
  cp /mnt/t/linux_mvp.py /var/tmp/fx/qemu-sandbox/linux_mvp.py
  cp /mnt/t/prepare-linux-fixture.py /var/tmp/fx/test-fixtures/prepare-linux-fixture.py
  python3 /var/tmp/fx/test-fixtures/prepare-linux-fixture.py --seed /mnt/t/debian13-seed.qcow2 --case fstab /var/tmp/fx/fstab.qcow2
  aipe-linux-mvp --collect-evidence --timeout 90 /var/tmp/fx/fstab.qcow2 /var/tmp/fx/fstab-inspect
  test -f /var/tmp/fx/fstab-inspect/evidence.json
  aipe-linux-mvp --case fstab --strategy mount-nofail --timeout 90 /var/tmp/fx/fstab.qcow2 /var/tmp/fx/fstab-repair
  rm -rf /var/tmp/fx/fstab*
  python3 /var/tmp/fx/test-fixtures/prepare-linux-fixture.py --seed /mnt/t/debian13-seed.qcow2 --case grub /var/tmp/fx/grub.qcow2
  aipe-linux-mvp --case grub --strategy restore-kernel-path --timeout 90 /var/tmp/fx/grub.qcow2 /var/tmp/fx/grub-repair
fi

echo "AIPE_GUEST_E2E_ALL_PASS"
