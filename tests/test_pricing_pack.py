"""Prices from a signed content pack: they win when clean, and a bad or absurd pack never lowers a spend cap."""

import copy
import datetime
import hashlib
import json
import os
from pathlib import Path

import pytest

from engine_backends import pricing
from lib import release_signature as rs
from services import content_pack_service as cps
from services import pricing_pack_service as svc
from services import update_service as us
from tools.build_content_pack import build_pack

MODEL = "claude-sonnet-4-6"
TODAY = datetime.datetime.now(datetime.timezone.utc).date().isoformat()


def _doc(**extra):
    doc = {"verified_on": TODAY, "prices": {MODEL: {"input": 4.0, "output": 20.0}}}
    doc.update(extra)
    return doc


@pytest.fixture
def env(isolated_db, tmp_path, monkeypatch):
    monkeypatch.setenv("BAIHE_DATA_DIR", str(tmp_path / "data"))
    seed = rs.parse_private_key(rs.generate()[0])
    key = rs.parse_public_key(rs.public_key_for(seed))
    monkeypatch.setattr(us, "_release_public_key", lambda: key)
    monkeypatch.setattr(cps, "_verified_memo", {})
    svc.invalidate()
    return {"tmp": tmp_path, "seed": seed}


def _install(env, document, version=1):
    src = env["tmp"] / "pricing.json"
    src.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
    zip_path, sig_path = cps._paths("current")
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    build_pack(Path(zip_path), version, {svc.KIND: src})
    digest = hashlib.sha256(open(zip_path, "rb").read()).hexdigest()
    open(sig_path, "w").write(rs.format_signature(rs.sign(env["seed"], cps.zip_name(version), digest)))
    cps._verified_memo.clear()
    svc.invalidate()


def _cost():
    return pricing.estimate_cost(MODEL, 1_000_000, 1_000_000)


def test_no_pack_means_shipped_prices(env):
    shipped = pricing.PRICING_PER_MILLION_TOKENS[MODEL]
    assert _cost() == shipped["input"] + shipped["output"]


def test_pack_price_replaces_the_shipped_one(env):
    _install(env, _doc())
    assert _cost() == 24.0


def test_switch_off_returns_to_shipped(env):
    _install(env, _doc())
    cps.set_enabled(False)
    svc.invalidate()
    assert _cost() == sum(pricing.PRICING_PER_MILLION_TOKENS[MODEL].values())


def test_shipped_tables_are_never_modified(env):
    before = copy.deepcopy(pricing.PRICING_PER_MILLION_TOKENS)
    _install(env, _doc())
    _cost()
    assert pricing.PRICING_PER_MILLION_TOKENS == before


def test_pack_can_add_a_model_and_other_models_stay(env):
    _install(env, _doc(prices={"claude-sonnet-9-9": {"input": 3.0, "output": 15.0}}))
    assert pricing.is_priced("claude-sonnet-9-9") and pricing.is_priced(MODEL)
    assert pricing.estimate_cost("claude-sonnet-9-9", 1_000_000, 0) == 3.0


def test_scheduled_change_in_a_pack_takes_effect_on_its_date(env):
    past = (datetime.date.today() - datetime.timedelta(days=2)).isoformat()
    _install(env, _doc(scheduled_changes={MODEL: [{"on": past, "input": 6.0, "output": 30.0}]}))
    assert _cost() == 36.0


def test_cache_read_factor_from_a_pack(env):
    _install(env, _doc(cache_read_factor_by_model={MODEL: 0.05}))
    assert pricing.estimate_cost(MODEL, 1_000_000, 0, cache_read_tokens=1_000_000) == pytest.approx(4.0 * 0.05)


@pytest.mark.parametrize("bad", [
    "not json", [], {"prices": {}}, _doc(verified_on="nope"),
    _doc(prices={MODEL: {"input": 0.01, "output": 15.0}}),          # far below shipped
    _doc(prices={MODEL: {"input": 3.0 * 25, "output": 15.0}}),      # far above shipped
    _doc(prices={MODEL: {"input": 0, "output": 15.0}}),
    _doc(prices={MODEL: {"input": float("nan"), "output": 15.0}}),
    _doc(prices={MODEL: {"input": True, "output": 15.0}}),
    _doc(prices={MODEL: {"input": 3.0, "output": 15.0, "extra": 1}}),
    _doc(prices={"claude-sonnet-9-9": {"input": 0.001, "output": 0.001}}),   # new model priced near free
    _doc(prices={"bad name!": {"input": 3.0, "output": 15.0}}),
    _doc(cache_read_factor_by_model={MODEL: 2.0}),
    _doc(cache_read_factor_by_model={"claude-sonnet-5-5": 1e-9}),
    _doc(prices={MODEL: {"input": 3.0 / 20, "output": 15.0 / 20}},       # base at the floor
         scheduled_changes={MODEL: [{"on": "2000-01-01", "input": 3.0 / 400, "output": 15.0 / 400}]}),  # no second cut
    _doc(scheduled_changes={MODEL: [{"on": "2027-13-40", "input": 3.0, "output": 15.0}]}),
    _doc(scheduled_changes={MODEL: [{"on": "2027-01-01", "input": 0.01, "output": 15.0}]}),
    _doc(haiku_long_rates={"input": 0.0001, "output": 2.5}),
    _doc(unknown=1)])
def test_unclean_pack_is_ignored_whole(env, bad):
    _install(env, bad)
    assert cps.read_file(svc.KIND) is None
    assert _cost() == sum(pricing.PRICING_PER_MILLION_TOKENS[MODEL].values())


def test_a_future_verified_date_does_not_refuse_the_pack(env):
    _install(env, _doc(verified_on="2999-01-01"))
    assert _cost() == 24.0


def test_bad_overlay_source_leaves_shipped_prices(env, monkeypatch):
    def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(pricing, "_overlay_source", boom)
    assert _cost() == sum(pricing.PRICING_PER_MILLION_TOKENS[MODEL].values())


def test_a_process_that_never_imported_the_service_still_uses_the_pack(env, monkeypatch):
    _install(env, _doc())
    monkeypatch.setattr(pricing, "_overlay_source", None)
    monkeypatch.setattr(pricing, "_overlay_load_tried", False)
    monkeypatch.delitem(__import__("sys").modules, "services.pricing_pack_service")
    assert _cost() == 24.0


def test_a_kind_registered_after_the_first_check_is_still_read(env, monkeypatch):
    _install(env, _doc())
    kinds = dict(cps._KINDS)
    monkeypatch.setattr(cps, "_KINDS", {k: v for k, v in kinds.items() if k != svc.KIND})
    cps._verified_memo.clear()
    cps._check_pack(*cps._paths("current"))
    monkeypatch.setattr(cps, "_KINDS", kinds)
    assert cps.read_file(svc.KIND) is not None
