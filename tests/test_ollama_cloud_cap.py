"""The monthly spending cap covers Ollama's hosted (-cloud) tags."""
import contextlib

import pytest

import db
from story import qa
from engine_backends import local
from lib.errors import UnsupportedOperationError
from services import translate_run_service, translate_service

CLOUD = "gemma4:31b-cloud"


def _rows():
    with contextlib.closing(db.get_conn()) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT engine, model, operation, input_tokens, output_tokens, estimated_cost_usd "
            "FROM usage_log ORDER BY id")]


@pytest.fixture
def cap_spent(isolated_db, monkeypatch):
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 1.0)
    db.log_usage(None, "claude", "claude-sonnet-5-5", "other", 1, 1, 5.0)


def test_the_cap_covers_every_ollama_call():
    assert translate_run_service.engine_cap_applies("ollama", False, CLOUD)
    assert translate_run_service.engine_cap_applies("ollama", False, "qwen3-coder:cloud")
    assert translate_run_service.engine_cap_applies("ollama", False, None)


def test_a_cloud_tag_is_refused_once_the_cap_is_spent(cap_spent):
    with pytest.raises(UnsupportedOperationError):
        translate_run_service.refuse_when_cap_spent("ollama", False, CLOUD)


def test_a_pasted_text_translation_on_a_cloud_tag_stops_at_the_cap(cap_spent):
    class Engine:
        model = CLOUD
        free_tier = False

        def translate_batch(self, texts, context=None):
            raise AssertionError("a request was sent past the cap")

    with pytest.raises(UnsupportedOperationError):
        translate_service.translate_metered(Engine(), "ollama", "你好", "zh", "en")


def test_a_line_tool_and_help_stop_at_the_members_own_limit(isolated_db, monkeypatch):
    from services import auth_service, help_service, line_ai_service, reader_service
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 0.0)
    monkeypatch.setattr(auth_service.paid_limits, "paid_limit_reached", lambda user_id: user_id == 7)
    monkeypatch.setattr(reader_service, "llm_engine", lambda name, model: local.OllamaEngine(model=CLOUD))
    monkeypatch.setattr(help_service, "pick_parts",
                        lambda *a, **k: [{"id": "a/b", "title": "T", "within": "", "text": "Press Translate."}])
    monkeypatch.setattr(qa, "dispatch_chat", lambda *a, **k: "Press Translate.")
    question = "How do I translate a title?"
    with db.spending_for(7):
        with pytest.raises(UnsupportedOperationError):
            help_service.ask(question)
        with pytest.raises(UnsupportedOperationError):
            line_ai_service.engine_for({}, "ollama", CLOUD, False, check_cap=True)
    with db.spending_for(8):
        assert "Press Translate" in help_service.ask(question)["answer"]


def test_the_estimate_for_a_cloud_tag_says_the_cap_applies(isolated_db, monkeypatch):
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 1.0)
    assert translate_run_service.refuse_when_cap_spent("ollama", False, CLOUD) is None
    db.log_usage(None, "claude", "claude-sonnet-5-5", "other", 1, 1, 5.0)
    with pytest.raises(UnsupportedOperationError):
        translate_run_service.refuse_when_cap_spent("ollama", False, CLOUD)


class _Engine:
    supports_reference = True

    def __init__(self, name, model):
        self.name, self.model = name, model


def test_dispatch_chat_reports_each_providers_tokens(monkeypatch):
    seen = []
    monkeypatch.setattr(qa, "post_json", lambda *a, **k: (
        {"message": {"content": " hi "}, "prompt_eval_count": 7, "eval_count": 3}, {}))
    engine = local.OllamaEngine(model=CLOUD)
    assert qa.dispatch_chat("s", [{"role": "user", "content": "q"}], engine,
                            usage_cb=seen.append) == "hi"
    assert seen == [{"input_tokens": 7, "output_tokens": 3}]


def test_every_cap_check_names_the_model():
    """A hosted Ollama tag is capped only when the caller says which model it
    runs, so no call to a cap check may leave the model out. (Retire this when
    the signatures stop being the only thing that enforces it.)"""
    import ast
    import pathlib
    needed = {"engine_cap_applies": 3, "refuse_when_cap_spent": 3,
              "require_cap_for_unattended": 3,
              "_cap_applies": 2, "effective_cap": 3}
    root = pathlib.Path(__file__).resolve().parent.parent
    bad = []
    for folder in ("services", "api", "tools"):
        for path in (root / folder).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "attr", getattr(node.func, "id", None))
                if name in needed and len(node.args) + len(node.keywords) < needed[name]:
                    bad.append(f"{path.relative_to(root)}:{node.lineno} {name}")
    assert not bad, bad


def test_an_unattended_run_on_a_cloud_tag_needs_a_cap(isolated_db, monkeypatch):
    from services import paid_job_service
    monkeypatch.setattr(translate_run_service, "month_cap_usd", lambda: 0.0)
    with pytest.raises(UnsupportedOperationError):
        paid_job_service.require_cap_for_unattended("ollama", False, CLOUD)


def test_the_retired_gemma4_cloud_tag_stays_priced_for_the_caps():
    from engine_backends import pricing
    assert "gemma4:cloud" in pricing.PRICING_PER_MILLION_TOKENS
    assert "gemma4:cloud" not in local.OLLAMA_CLOUD_MODELS


def test_an_unpriced_cloud_tag_is_costed_at_the_dearest_known_cloud_rate():
    from engine_backends import pricing
    cost = pricing.estimate_cost("qwen3-coder:cloud", 1_000_000, 1_000_000)
    assert cost == pytest.approx(0.14 + 0.40)
    assert pricing.estimate_cost("gemma4:12b", 1_000_000, 1_000_000) == 0.0
