"""The Caddy config files Setup writes: a main Caddyfile that only imports, and Baihe's own site file."""

import hashlib
import re
from pathlib import Path

from installer.service_config import GENERATED_HEADER
from installer.service_layout import ServiceError

MAIN_HEADER = ("# Caddy loads this file. Setup writes it when it is missing or still as Setup\n"
               "# wrote it; once you edit it, Setup leaves it alone. Baihe's own site is in\n"
               "# baihe-site.caddy, which Setup rewrites when it changes.\n")
SITE_HEADER = ("# Written by Setup (installer/service.py) from deploy/caddy/Caddyfile.template;\n"
               "# Setup rewrites this file, so edit the main Caddyfile or extra-sites.caddy instead.\n")


def split_rendered(rendered: str, domain: str, site_path, sites_import: str = "") -> tuple:
    """(main, site) from render_caddyfile's output. The site is the block for
    the domain; everything before it (Caddy's options, the other sites) stays in
    the main file, which then imports the site file."""
    body = rendered[len(GENERATED_HEADER):] if rendered.startswith(GENERATED_HEADER) else rendered
    starts = [m.start() for m in re.finditer(r"^" + re.escape(domain) + r" \{$", body, re.M)]
    if len(starts) != 1:
        raise ServiceError("The Caddy template no longer has one site block for the domain.")
    site_end = body.find("\n}\n", starts[0])
    if site_end < 0:
        raise ServiceError("The Caddy template's site block is not closed.")
    site_end += len("\n}\n")
    rest = (body[site_end:]).strip("\n")
    main = (MAIN_HEADER + body[:starts[0]].rstrip("\n") + "\n\n"
            + f'import "{str(site_path).replace(chr(92), "/")}"\n'
            + (("\n" + rest + "\n") if rest else ""))
    return main, SITE_HEADER + body[starts[0]:site_end]


def _read(path: Path):
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _paths(lay) -> tuple:
    return lay.caddyfile, lay.caddy_site, lay.caddyfile_bak, lay.caddy_main_sha


def snapshot(lay) -> dict:
    return {p: _read(p) for p in _paths(lay)}


def restore(snap: dict) -> None:
    """Puts the files back as snapshot() saw them; best effort, as it runs
    while an earlier error is on its way out."""
    for path, text in snap.items():
        try:
            if text is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
        except OSError:
            pass


def apply(lay, main: str, site: str) -> tuple:
    """Writes the site file when its text changed, and the main Caddyfile when
    it is missing or still exactly as Setup wrote it. A Caddyfile from before
    the split (Setup's own, one file) is kept as Caddyfile.bak and replaced; any
    other main file is the owner's and is kept. Returns (changed, notes)."""
    changed, notes = False, []
    if _read(lay.caddy_site) != site:
        lay.caddy_site.write_text(site, encoding="utf-8")
        changed = True
    current, written = _read(lay.caddyfile), _read(lay.caddy_main_sha)
    owned = current is not None and written is not None and _sha(current) == written.strip()
    migrate = current is not None and written is None and current.startswith(GENERATED_HEADER)
    if current is None or ((owned or migrate) and current != main):
        if migrate:
            lay.caddyfile_bak.write_text(current, encoding="utf-8")
            notes.append("The old Caddyfile was kept as Caddyfile.bak; Setup now writes a small "
                         "Caddyfile that imports Baihe's site file.")
        lay.caddyfile.write_text(main, encoding="utf-8")
        lay.caddy_main_sha.write_text(_sha(main), encoding="utf-8")
        changed = True
    elif not owned and not migrate:
        notes.append("The main Caddyfile was edited, so Setup left it as it is (Baihe's site is in "
                     "baihe-site.caddy, which the file has to import).")
    return changed, notes


def remove_managed(lay) -> None:
    """Remote access off: Baihe's site file goes, and the main Caddyfile too
    unless the owner edited it."""
    current, written = _read(lay.caddyfile), _read(lay.caddy_main_sha)
    lay.caddy_site.unlink(missing_ok=True)
    if current is None or (written is not None and _sha(current) == written.strip()):
        lay.caddyfile.unlink(missing_ok=True)
        lay.caddy_main_sha.unlink(missing_ok=True)
