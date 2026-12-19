"""api/routers/help_routes.py -- Help's Ask (prefix /api/help): a question about using the app,
answered by an engine from the user guide only.

`jobs.start` plus the engine check, like the Reader's Q&A: the engine is the one chosen for the
caller (`engine_for_caller`; the request cannot name one), a paid engine needs `engines.paid`, the
monthly cap and a member's own paid limit refuse it, and the call takes one of the shared
synchronous LLM slots (api/llm_slots.py), so a busy server answers 429. The request carries the
question and earlier turns only; the guide text comes from the server (services/help_service.py),
which leaves the PC-only parts out for a caller who is not at the PC.
"""

from fastapi import APIRouter, Request

from api import llm_slots
from api.auth import engine_for_caller, is_at_pc, require_engines_allowed, require_permission
from api.schemas import HelpAnswer, HelpAskRequest, error_responses
from services import help_service, reader_service

router = APIRouter(prefix="/api/help", tags=["help"])

_BUSY = "Help's AI is busy; try again in a moment."


@router.post("/ask", dependencies=[require_permission("jobs.start")], response_model=HelpAnswer,
             summary="One answer from the user guide (stateless; the client sends the history)",
             responses=error_responses(400, 403, 422, 429, 500, 503))
def post_ask(body: HelpAskRequest, request: Request):
    engine, model = engine_for_caller(request, None, reader_service.DEFAULT_LLM_ENGINE, None)
    require_engines_allowed(request, engine, model=model)
    history = [t.model_dump() for t in body.chat_history]
    with llm_slots.llm_slot(request, _BUSY):
        return help_service.ask(body.question, history, engine_name=engine, model=model,
                                at_pc=is_at_pc(request),
                                features_off=request.app.state.settings.features_off)
