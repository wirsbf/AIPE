#!/usr/bin/env python3
"""Copy the current GNOME appearance and Dash to Dock settings into a local Live profile."""

import argparse
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


DASH = "dash-to-dock@micxgx.gmail.com"
USER_THEME = "user-theme@gnome-shell-extensions.gcampax.github.com"
INTERFACE = "org.gnome.desktop.interface"
SHELL_THEME = "org.gnome.shell.extensions.user-theme"
DOCK = "org.gnome.shell.extensions.dash-to-dock"
DOCK_KEYS = (
    "dock-position", "dock-fixed", "dash-max-icon-size", "extend-height",
    "transparency-mode", "background-opacity", "intellihide",
)


def settings(schema, keys, schemas=None):
    command = ["gsettings"]
    if schemas:
        command += ["--schemadir", str(schemas)]
    return {
        key: subprocess.check_output([*command, "get", schema, key], text=True).strip()
        for key in keys
    }


def copy_asset(category, name, root, required=True):
    if not name or name in {"Adwaita", "hicolor"}:
        return
    if Path(name).name != name:
        raise ValueError(f"Unexpected {category} name: {name!r}")
    destination = root / "usr/share" / category / name
    if destination.exists():
        return
    home = Path.home()
    for directory in (home / ".local/share" / category, home / f".{category}", Path("/usr/share") / category):
        asset = directory / name
        if asset.is_dir():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(asset, destination, symlinks=True)
            if category == "icons" and (asset / "index.theme").is_file():
                for line in (asset / "index.theme").read_text().splitlines():
                    if line.startswith("Inherits="):
                        for inherited in line.split("=", 1)[1].split(","):
                            copy_asset(category, inherited.strip(), root, required=False)
                        break
            return
    if required:
        raise ValueError(f"Could not find installed {category} asset {name!r}")


def export_profile(output):
    if output.exists():
        raise FileExistsError(output)
    extension = Path.home() / ".local/share/gnome-shell/extensions" / DASH
    if not extension.is_dir():
        extension = Path("/usr/share/gnome-shell/extensions") / DASH
    metadata = json.loads((extension / "metadata.json").read_text())
    if "48" not in metadata.get("shell-version", []):
        raise ValueError("The installed Dash to Dock does not declare GNOME 48 support")

    interface = settings(INTERFACE, ("gtk-theme", "icon-theme", "cursor-theme", "color-scheme"))
    shell = settings(SHELL_THEME, ("name",))
    dock = settings(DOCK, DOCK_KEYS, extension / "schemas")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".gnome-profile-", dir=output.parent) as temporary:
        root = Path(temporary) / "profile"
        copy_asset("themes", ast.literal_eval(interface["gtk-theme"]), root)
        copy_asset("themes", ast.literal_eval(shell["name"]), root)
        copy_asset("icons", ast.literal_eval(interface["icon-theme"]), root)
        copy_asset("icons", ast.literal_eval(interface["cursor-theme"]), root)
        destination = root / "usr/share/gnome-shell/extensions" / DASH
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(extension, destination, symlinks=True)

        config = root / "etc/dconf"
        (config / "profile").mkdir(parents=True)
        (config / "profile/user").write_text("user-db:user\nsystem-db:local\n")
        (config / "db/local.d").mkdir(parents=True)
        groups = {
            INTERFACE: interface,
            SHELL_THEME: shell,
            DOCK: dock,
            "org.gnome.shell": {
                "enabled-extensions": repr([DASH, USER_THEME]),
                "disable-user-extensions": "false",
                "favorite-apps": repr(["io.github.wirsbf.AIPE.desktop", "org.gnome.Nautilus.desktop", "org.gnome.Console.desktop"]),
            },
        }
        (config / "db/local.d/20-aipe-appearance").write_text("\n".join(
            "\n".join([f"[{schema.replace('.', '/')}]", *(f"{key}={value}" for key, value in values.items()), ""])
            for schema, values in groups.items()
        ))
        for asset in (root / "usr/share").rglob("*"):
            if not asset.is_symlink():
                asset.chmod(0o755 if asset.is_dir() or asset.stat().st_mode & 0o111 else 0o644)
        os.rename(root, output)
    print(f"Exported GNOME 48 appearance to {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        export_profile(args.output.resolve())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"GNOME profile export failed: {error}\n")


if __name__ == "__main__":
    main()
