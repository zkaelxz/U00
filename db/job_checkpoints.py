"""Job checkpoint helpers that code below services/ needs: the one write of a unit
(shared by the checkpoint service and the process-job watcher) and the settings hash."""

import contextlib
import hashlib
import json
import time

import db


def settings_hash(settings) -> str:
    """Stable hash of a JSON-able settings value (dict key order ignored)."""
    blob = json.dumps(settings if settings is not None else {}, sort_keys=True,
                      ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def record_checkpoint_unit(scope: str, unit_id, payload) -> None:
    with contextlib.closing(db.get_conn()) as conn:
        with conn:
            # Units are written in order, so any later one is from an earlier attempt that
            # decoded a different cut; keeping it would leave a gap in the resumed text.
            conn.execute("DELETE FROM job_checkpoints WHERE scope = ? AND CAST(unit_id AS INTEGER) > ?",
                         (scope, int(unit_id)))
            conn.execute(
                "INSERT OR REPLACE INTO job_checkpoints (scope, unit_id, payload_json, created_at) "
                "VALUES (?, ?, ?, ?)",
                (scope, str(unit_id), json.dumps(payload, ensure_ascii=False), time.time()))
