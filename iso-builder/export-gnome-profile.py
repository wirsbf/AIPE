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
LIVE_THEME = "AIPE-Live"
SHELL_THEME = "org.gnome.shell.extensions.user-theme"
DOCK = "org.gnome.shell.extensions.dash-to-dock"
DOCK_KEYS = (
    "dock-position", "dock-fixed", "dash-max-icon-size", "extend-height",
    "transparency-mode", "background-opacity", "intellihide", "custom-theme-shrink",
    "show-trash", "show-mounts",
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
            if category == "icons":
                copy_icon_dependencies(asset, destination, root)
            return
    if required:
        raise ValueError(f"Could not find installed {category} asset {name!r}")


def copy_icon_dependencies(asset, destination, root):
    dependencies = set()
    index = asset / "index.theme"
    if index.is_file():
        for line in index.read_text().splitlines():
            if line.startswith("Inherits="):
                dependencies.update(name.strip() for name in line.partition("=")[2].split(","))
                break

    for link in asset.rglob("*"):
        if not link.is_symlink():
            continue
        reference = link.readlink()
        target = Path(os.path.normpath(link.parent / reference))
        if not target.is_relative_to(asset.parent):
            continue
        parts = target.relative_to(asset.parent).parts
        if parts and parts[0] != asset.name:
            dependencies.add(parts[0])
        if reference.is_absolute():
            exported_link = destination / link.relative_to(asset)
            exported_link.unlink()
            exported_link.symlink_to(os.path.relpath(destination.parent.joinpath(*parts), exported_link.parent))

    for name in sorted(dependencies):
        copy_asset("icons", name, root, required=False)


def export_live_icons(root, parent_theme):
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, Gtk

    Gtk.init()
    display = Gdk.Display.get_default()
    if display is None:
        raise ValueError("Open a GNOME session before exporting its application icons")
    theme = Gtk.IconTheme.get_for_display(display)
    if theme.get_theme_name() != parent_theme:
        raise ValueError(f"GNOME is currently rendering the {theme.get_theme_name()!r} icon theme")

    destination = root / "usr/share/icons" / LIVE_THEME
    icons = destination / "scalable/apps"
    icons.mkdir(parents=True)
    (destination / "index.theme").write_text(
        f"[Icon Theme]\nName=AIPE Live\nInherits={parent_theme}\nDirectories=scalable/apps\n\n"
        "[scalable/apps]\nSize=128\nType=Scalable\nMinSize=16\nMaxSize=512\nContext=Applications\n"
    )

    for target, preferred, fallback in (
        ("org.gnome.Console", "com.mitchellh.ghostty", "org.gnome.Console"),
        ("deepseek-harness", "deepseek-harness-desktop-rounded", "applications-development"),
    ):
        name = preferred if theme.has_icon(preferred) else fallback
        if not theme.has_icon(name):
            raise ValueError(f"Could not resolve {target!r} in the current icon theme")
        paintable = theme.lookup_icon(name, None, 64, 1, Gtk.TextDirection.NONE, Gtk.IconLookupFlags.FORCE_REGULAR)
        source = Path(paintable.get_file().get_path())
        shutil.copyfile(source, icons / f"{target}{source.suffix}")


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
        icon_theme = ast.literal_eval(interface["icon-theme"])
        copy_asset("themes", ast.literal_eval(interface["gtk-theme"]), root)
        copy_asset("themes", ast.literal_eval(shell["name"]), root)
        copy_asset("icons", icon_theme, root)
        copy_asset("icons", ast.literal_eval(interface["cursor-theme"]), root)
        export_live_icons(root, icon_theme)
        interface["icon-theme"] = repr(LIVE_THEME)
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
    except (ImportError, OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"GNOME profile export failed: {error}\n")


if __name__ == "__main__":
    main()
