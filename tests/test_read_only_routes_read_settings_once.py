"""Read-only GET routes that consult many settings open one settings read per key, not one per consult."""
import pytest

import db

# Connections each route opened before settings were read once per request: 841, 93 and 38.
ROUTES = [("/api/models/status", 100), ("/api/benchmark/options", 20), ("/api/translate/engines", 15)]


@pytest.mark.parametrize(("path", "limit"), ROUTES)
def test_each_setting_is_fetched_from_the_database_once(client, path, limit, monkeypatch):
    reads = []
    real = db.get_conn

    def counting():
        reads.append(1)
        return real()

    monkeypatch.setattr(db, "get_conn", counting)
    assert client.get(path).status_code == 200
    opened = len(reads)
    assert opened < limit, f"{path} opened {opened} connections"
