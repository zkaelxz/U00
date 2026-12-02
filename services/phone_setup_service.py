"""services/phone_setup_service.py -- the one file that moves the owner's phone sites and sites allowed from away between installs.

PC-only by route: the file widens what a signed-in device may import from, which is otherwise settable at the PC alone.
"""

import json

from lib.errors import InvalidInputError
from services import auth_service, phone_sites_service, private_sites_service, sources_registry_service, sources_url_service
from sources import phone_sites, store

FORMAT_VERSION = 1


def export_setup() -> dict:
    """Only the four fields per site and the host list: ids and timestamps stay behind, and nothing else is read."""
    return {
        "version": FORMAT_VERSION,
        "phone_sites": [{"name": r["name"], "popular_url": r["popular_url"], "latest_url": r["latest_url"],
                         "lang": r["lang"]} for r in phone_sites.rows()],
        "allowed_hosts": list(store.get_setting(sources_url_service.IMPORT_HOSTS_SETTING) or []),
        "extension_sites": private_sites_service.entries(),
    }


def import_setup(sites: list, hosts: list, replace: bool, extension_sites: list = ()) -> dict:
    """Checks the whole file, then applies it in one transaction, so a bad row or a failed write leaves the PC as it was."""
    cleaned = [phone_sites_service.clean_site(s["name"], s["popular_url"], s["latest_url"], s["lang"]) for s in sites]
    new_hosts = sources_registry_service.clean_import_hosts(hosts)
    new_private = [private_sites_service.clean_entry(e) for e in extension_sites]

    # One transaction for the reads, the limit checks and the writes: a storage failure part-way rolls back, and
    # another change made at the same moment cannot slip past a limit.
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        kept = [] if replace else phone_sites.rows(conn)
        taken = [dict(r) for r in kept]
        to_add, skipped = [], 0
        for name, popular, latest, lang in cleaned:
            if phone_sites_service.address_taken(taken, popular, latest):
                skipped += 1
                continue
            taken.append({"id": None, "url": popular or latest, "popular_url": popular, "latest_url": latest})
            to_add.append((name, popular, latest, lang))
        if len(kept) + len(to_add) > phone_sites_service.MAX_SITES:
            raise InvalidInputError(f"At most {phone_sites_service.MAX_SITES} phone sites can be saved.")

        row = conn.execute("SELECT value FROM settings WHERE key=?", (sources_url_service.IMPORT_HOSTS_SETTING,)).fetchone()
        saved = json.loads(row["value"]) if row else []
        current = [] if replace else list(saved)
        merged = current + [h for h in new_hosts if h not in current]
        if len(merged) > sources_registry_service.MAX_IMPORT_HOSTS:
            raise InvalidInputError(f"At most {sources_registry_service.MAX_IMPORT_HOSTS} sites can be allowed from away.")

        row = conn.execute("SELECT value FROM settings WHERE key=?", (private_sites_service.SETTING,)).fetchone()
        saved_private = [] if replace or not row else [e for e in json.loads(row["value"]) if isinstance(e, dict) and "url" in e]
        merged_private = private_sites_service.merge(saved_private, new_private)

        if replace:
            phone_sites.remove_all(conn)
        for name, popular, latest, lang in to_add:
            phone_sites.add(name, popular, latest, lang, conn)
        conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (sources_url_service.IMPORT_HOSTS_SETTING, json.dumps(merged)))
        conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (private_sites_service.SETTING, json.dumps(merged_private)))

    result = {"sites_added": len(to_add), "sites_skipped": skipped, "hosts_added": len(merged) - len(current),
              "extension_sites_added": len(merged_private) - len(saved_private)}
    # Counts only: the addresses are the owner's and the audit log is shown to other admins.
    auth_service.write_audit(None, "phone_setup.import",
                             f"sites +{result['sites_added']} skipped {skipped} hosts +{result['hosts_added']} "
                             f"extension +{result['extension_sites_added']}"
                             f"{' (replaced)' if replace else ''}")
    return result
