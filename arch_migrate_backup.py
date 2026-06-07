#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""
arch_migrate_backup.py

Collects Arch Linux migration artifacts (package lists, dotfiles, system
configs, systemd unit state, SSH/GPG keys) into a timestamped zip archive,
including a generated README.

Run with:
    uv run arch_migrate_backup.py
or:
    python arch_migrate_backup.py
"""

import os
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from textwrap import dedent


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

HOSTNAME = os.uname().nodename
TIMESTAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
OUTPUT_ZIP = Path(f"arch_migration_{HOSTNAME}_{TIMESTAMP}.zip")

HOME = Path.home()

# System config files/dirs to include (relative to /)
ETC_PATHS: list[str] = [
    "etc/locale.conf",
    "etc/vconsole.conf",
    "etc/hosts",
    "etc/pacman.conf",
    "etc/pacman.d/mirrorlist",
    "etc/fstab",
]

# Home dotfiles/dirs to include (relative to HOME)
HOME_PATHS: list[str] = [
    ".bashrc",
    ".bash_profile",
    ".zshrc",
    ".zprofile",
    ".profile",
    ".gitconfig",
    ".config",          # entire ~/.config tree
    ".local/share",     # app data (selective — large, adjust as needed)
]

# Whether to include SSH keys and GPG keys (sensitive!)
INCLUDE_SSH = True
INCLUDE_GPG = True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def run(cmd: list[str]) -> str:
    """Run a command and return its stdout, or empty string on failure."""
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        return result.stdout
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        print(f"  [warn] command failed: {' '.join(cmd)}: {exc}", file=sys.stderr)
        return ""


def add_text(zf: zipfile.ZipFile, arcname: str, content: str) -> None:
    """Write a plain-text string into the zip as arcname."""
    zf.writestr(arcname, content)


def add_path(zf: zipfile.ZipFile, src: Path, arcprefix: str) -> int:
    """
    Recursively add src into the zip under arcprefix.
    Returns the number of files added.
    """
    count = 0
    if not src.exists():
        return count

    if src.is_file():
        arcname = f"{arcprefix}/{src.name}" if arcprefix else src.name
        try:
            zf.write(src, arcname)
            count += 1
        except PermissionError as exc:
            print(f"  [skip] {src}: {exc}", file=sys.stderr)
        return count

    # Directory — walk it
    for item in src.rglob("*"):
        if item.is_file():
            rel = item.relative_to(src.parent)
            arcname = f"{arcprefix}/{rel}"
            try:
                zf.write(item, arcname)
                count += 1
            except PermissionError as exc:
                print(f"  [skip] {item}: {exc}", file=sys.stderr)
    return count


# ---------------------------------------------------------------------------
# Collection steps
# ---------------------------------------------------------------------------

def collect_package_lists(zf: zipfile.ZipFile) -> dict[str, int]:
    stats: dict[str, int] = {}

    pkgs = run(["pacman", "-Qqe"])
    add_text(zf, "packages/pkglist.txt", pkgs)
    stats["explicit packages"] = pkgs.count("\n")

    aur = run(["pacman", "-Qqm"])
    add_text(zf, "packages/aurlist.txt", aur)
    stats["AUR packages"] = aur.count("\n")

    return stats


def collect_enabled_services(zf: zipfile.ZipFile) -> int:
    output = run([
        "systemctl", "list-unit-files",
        "--state=enabled", "--no-legend", "--no-pager",
    ])
    add_text(zf, "systemd/enabled-services.txt", output)

    user_output = run([
        "systemctl", "--user", "list-unit-files",
        "--state=enabled", "--no-legend", "--no-pager",
    ])
    add_text(zf, "systemd/enabled-user-services.txt", user_output)

    return output.count("\n") + user_output.count("\n")


def collect_etc(zf: zipfile.ZipFile) -> int:
    total = 0
    for rel in ETC_PATHS:
        src = Path("/") / rel
        total += add_path(zf, src, f"etc/{Path(rel).parent}")
    return total


def collect_home(zf: zipfile.ZipFile) -> int:
    total = 0
    for rel in HOME_PATHS:
        src = HOME / rel
        total += add_path(zf, src, f"home/{rel}")
    return total


def collect_ssh(zf: zipfile.ZipFile) -> int:
    return add_path(zf, HOME / ".ssh", "home/.ssh")


def collect_gpg(zf: zipfile.ZipFile) -> int:
    return add_path(zf, HOME / ".gnupg", "home/.gnupg")


# ---------------------------------------------------------------------------
# README generation
# ---------------------------------------------------------------------------

README_TEMPLATE = dedent("""\
    # Arch Linux Migration Backup

    Generated : {timestamp}
    Hostname  : {hostname}

    ## Contents

    ```
    packages/
      pkglist.txt          — explicitly installed packages  ({n_pkgs} entries)
      aurlist.txt          — AUR/foreign packages           ({n_aur} entries)
    systemd/
      enabled-services.txt      — enabled system units
      enabled-user-services.txt — enabled user units        ({n_svc} total)
    etc/                   — selected /etc files            ({n_etc} files)
    home/                  — dotfiles and ~/.config         ({n_home} files)
    {ssh_line}
    {gpg_line}
    ```

    ## Restore instructions

    ### 1 — Install packages

    ```bash
    sudo pacman -S --needed - < packages/pkglist.txt
    # install your AUR helper first, then:
    yay -S --needed - < packages/aurlist.txt
    ```

    ### 2 — System config

    Copy files from `etc/` back to `/etc/` **selectively**.
    ⚠️  Always regenerate `/etc/fstab` UUIDs for the new machine:

    ```bash
    blkid          # find new UUIDs
    nvim /etc/fstab
    ```

    ### 3 — Dotfiles

    ```bash
    rsync -av home/ ~/
    ```

    ### 4 — Fix permissions (SSH)

    ```bash
    chmod 700 ~/.ssh
    chmod 600 ~/.ssh/*
    chmod 644 ~/.ssh/*.pub
    ```

    ### 5 — Re-enable systemd services

    ```bash
    while read -r unit _rest; do
        sudo systemctl enable "$unit"
    done < systemd/enabled-services.txt

    while read -r unit _rest; do
        systemctl --user enable "$unit"
    done < systemd/enabled-user-services.txt
    ```

    ## Notes

    - AUR packages must be rebuilt on the new machine.
    - Hardware-specific config (GPU drivers, display, network interface names)
      will likely need manual adjustment.
    - This archive may contain private keys — store and transfer securely.
""")


def build_readme(**kwargs: object) -> str:
    return README_TEMPLATE.format(**kwargs)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    print(f"Creating {OUTPUT_ZIP} …\n")

    with zipfile.ZipFile(OUTPUT_ZIP, "w", compression=zipfile.ZIP_DEFLATED) as zf:

        print("📦  Package lists …")
        pkg_stats = collect_package_lists(zf)

        print("⚙️   Systemd services …")
        n_svc = collect_enabled_services(zf)

        print("📁  /etc files …")
        n_etc = collect_etc(zf)

        print("🏠  Home dotfiles …")
        n_home = collect_home(zf)

        n_ssh = n_gpg = 0
        ssh_line = gpg_line = ""

        if INCLUDE_SSH:
            print("🔑  SSH keys …")
            n_ssh = collect_ssh(zf)
            ssh_line = f"home/.ssh/                — SSH keys                     ({n_ssh} files)"

        if INCLUDE_GPG:
            print("🔐  GPG keyring …")
            n_gpg = collect_gpg(zf)
            gpg_line = f"home/.gnupg/              — GPG keyring                  ({n_gpg} files)"

        readme = build_readme(
            timestamp=datetime.now().isoformat(timespec="seconds"),
            hostname=HOSTNAME,
            n_pkgs=pkg_stats.get("explicit packages", 0),
            n_aur=pkg_stats.get("AUR packages", 0),
            n_svc=n_svc,
            n_etc=n_etc,
            n_home=n_home,
            ssh_line=ssh_line,
            gpg_line=gpg_line,
        )
        add_text(zf, "README.md", readme)

    size_mb = OUTPUT_ZIP.stat().st_size / 1_048_576
    print(f"\n✅  Done → {OUTPUT_ZIP}  ({size_mb:.1f} MB)")
    print("⚠️   This archive may contain private keys — transfer it securely!")


if __name__ == "__main__":
    main()
