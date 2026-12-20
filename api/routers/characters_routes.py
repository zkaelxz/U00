"""
api/routers/characters_routes.py -- per-drama characters and voice config.

Speaker labels can contain spaces, unicode or slashes, so they travel in
JSON bodies, never path segments. Only fields the client actually sets
are forwarded to the service (omitted = leave alone, "" = clear).

Also here: recurring-voice suggestions (list, accept, reject) and
"remember as a known series character".

Reference clips and voice-bank save: voice_clone_routes.py. Narration generation:
listen_routes.py.
"""

from typing import List

from fastapi import APIRouter, Path, Request
from api.auth import principal_user_id, require_permission
from api.schemas import (CastApplyRequest, CastApplyResult, CastProposal, CharactersCloneEngines, CharactersEntry, CharactersRememberRequest,
                         CharactersRememberResult, CharactersRenameRequest,
                         CharactersMergeRequest, CharactersMergeResult, CharactersSetLineSpeakerRequest,
                         CharactersSpeakerChangeResult, CharactersSpeakerChangeUndoRequest,
                         CharactersSwapSpeakersRequest, CharactersMergeUndoRequest,
                         CharactersRenameResult, CharactersRenameUndoRequest, CharactersSeriesEntry,
                         CharactersUpdateRequest, CharactersVoiceBankApply,
                         CharactersVoiceBankEntry, CharactersVoiceSuggestion,
                         CharactersVoiceSuggestionRequest, CharactersVoiceSuggestionResult,
                         error_responses)
from services import characters_service, novel_cast_service

router = APIRouter(prefix="/api/characters", tags=["characters"])


@router.get("/dramas/{drama_id}", dependencies=[require_permission("library.read", "lines.read")], response_model=List[CharactersEntry],
            summary="Speakers of one drama with their character/voice settings",
            responses=error_responses(404))
def get_characters(drama_id: int = Path(ge=1)):
    return characters_service.list_characters(drama_id)


@router.get("/dramas/{drama_id}/cast-proposal", dependencies=[require_permission("library.read", "lines.read")],
            response_model=CastProposal,
            summary="The people the glossary scan found, with the pronouns it read, for approval",
            responses=error_responses(404))
def get_cast_proposal(drama_id: int = Path(ge=1)):
    return novel_cast_service.proposal(drama_id)


@router.post("/dramas/{drama_id}/cast-proposal/apply", dependencies=[require_permission("lines.edit")],
             response_model=CastApplyResult,
             summary="Set the chosen pronouns where none are set (never replaces existing ones)",
             responses=error_responses(404, 422))
def post_cast_proposal_apply(payload: CastApplyRequest, drama_id: int = Path(ge=1)):
    return novel_cast_service.apply(drama_id, [p.model_dump() for p in payload.people])


@router.post("/dramas/{drama_id}/character", dependencies=[require_permission("lines.edit", "lines.read")], response_model=CharactersEntry,
             summary="Partially update one speaker's character/voice settings",
             responses=error_responses(404, 422))
def post_character(payload: CharactersUpdateRequest, drama_id: int = Path(ge=1)):
    fields = payload.model_dump(exclude_unset=True)
    speaker_label = fields.pop("speaker_label")
    return characters_service.update_character(drama_id, speaker_label, **fields)


@router.get("/dramas/{drama_id}/clone-engines", dependencies=[require_permission("library.read")], response_model=CharactersCloneEngines,
            summary="Clone engines usable for this drama's source language",
            responses=error_responses(404))
def get_clone_engines(drama_id: int = Path(ge=1)):
    return characters_service.get_clone_engine_options(drama_id)


@router.get("/series/{series_id}/characters", dependencies=[require_permission("library.read")], response_model=List[CharactersSeriesEntry],
            summary="A series' characters")
def get_series_characters(series_id: int = Path(ge=1)):
    return characters_service.list_series_characters(series_id)


@router.get("/voice-bank", dependencies=[require_permission("library.read")], response_model=List[CharactersVoiceBankEntry],
            summary="Voice bank picklist (metadata only)")
def get_voice_bank(request: Request):
    return characters_service.list_voice_bank(principal=request.state.principal)


@router.post("/dramas/{drama_id}/voice-bank/apply", dependencies=[require_permission("lines.edit", "lines.read")], response_model=CharactersEntry,
             summary="Apply a voice bank entry to one speaker of this drama",
             responses=error_responses(404, 422))
def post_voice_bank_apply(payload: CharactersVoiceBankApply, request: Request, drama_id: int = Path(ge=1)):
    return characters_service.apply_voice_bank_entry(
        drama_id, payload.speaker_label, payload.voice_bank_id, principal=request.state.principal)


@router.get("/dramas/{drama_id}/voice-suggestions", dependencies=[require_permission("library.read")],
            response_model=List[CharactersVoiceSuggestion],
            summary="Experimental 'sounds like' matches against the series cast (empty when unavailable)",
            responses=error_responses(404))
def get_voice_suggestions(drama_id: int = Path(ge=1)):
    return characters_service.list_voice_suggestions(drama_id)


@router.post("/dramas/{drama_id}/voice-suggestions/accept", dependencies=[require_permission("lines.edit", "lines.read")],
             response_model=CharactersVoiceSuggestionResult,
             summary="Accept an offered voice suggestion: name and link the speaker",
             responses=error_responses(404, 422))
def post_voice_suggestion_accept(payload: CharactersVoiceSuggestionRequest, drama_id: int = Path(ge=1)):
    return characters_service.accept_voice_suggestion(
        drama_id, payload.speaker_label, payload.series_character_id)


@router.post("/dramas/{drama_id}/voice-suggestions/reject", dependencies=[require_permission("lines.edit", "lines.read")],
             response_model=CharactersVoiceSuggestionResult,
             summary="Dismiss a voice suggestion for this drama",
             responses=error_responses(404, 422))
def post_voice_suggestion_reject(payload: CharactersVoiceSuggestionRequest, drama_id: int = Path(ge=1)):
    return characters_service.reject_voice_suggestion(
        drama_id, payload.speaker_label, payload.series_character_id)


@router.post("/dramas/{drama_id}/remember-series-character", dependencies=[require_permission("lines.edit", "lines.read")],
             response_model=CharactersRememberResult,
             summary="Add a speaker's saved name to the drama's series cast and link it",
             responses=error_responses(404, 409, 422))
def post_remember_series_character(payload: CharactersRememberRequest, drama_id: int = Path(ge=1)):
    return characters_service.remember_series_character(drama_id, payload.speaker_label)


@router.post("/dramas/{drama_id}/rename-speaker", dependencies=[require_permission("lines.edit", "lines.read")],
             response_model=CharactersRenameResult,
             summary="Name a speaker once: every one of its lines and its Characters row",
             responses=error_responses(404, 409, 422))
def post_rename_speaker(payload: CharactersRenameRequest, drama_id: int = Path(ge=1)):
    return characters_service.rename_speaker(drama_id, payload.speaker_label, payload.new_name)


@router.post("/dramas/{drama_id}/rename-speaker/undo", dependencies=[require_permission("lines.edit", "lines.read")],
             response_model=CharactersRenameResult,
             summary="Undo a speaker rename from the undo it returned",
             responses=error_responses(404, 409, 422))
def post_undo_rename_speaker(payload: CharactersRenameUndoRequest, drama_id: int = Path(ge=1)):
    return characters_service.undo_rename_speaker(drama_id, payload.undo.model_dump())


@router.post("/dramas/{drama_id}/set-line-speaker", dependencies=[require_permission("lines.edit")],
             response_model=CharactersSpeakerChangeResult,
             summary="Give the chosen lines one speaker, with an undo",
             responses=error_responses(404, 409, 422))
def post_set_line_speaker(payload: CharactersSetLineSpeakerRequest, drama_id: int = Path(ge=1)):
    return characters_service.set_line_speaker(drama_id, payload.line_ids, payload.speaker)


@router.post("/dramas/{drama_id}/swap-speakers", dependencies=[require_permission("lines.edit")],
             response_model=CharactersSpeakerChangeResult,
             summary="Trade the lines of two speakers, with an undo",
             responses=error_responses(404, 409, 422))
def post_swap_speakers(payload: CharactersSwapSpeakersRequest, drama_id: int = Path(ge=1)):
    return characters_service.swap_speakers(drama_id, payload.first, payload.second)


@router.post("/dramas/{drama_id}/speaker-change/undo", dependencies=[require_permission("lines.edit")],
             response_model=CharactersSpeakerChangeResult,
             summary="Undo a set-speaker or swap from the undo it returned",
             responses=error_responses(404, 409, 422))
def post_undo_speaker_change(payload: CharactersSpeakerChangeUndoRequest, drama_id: int = Path(ge=1)):
    return characters_service.undo_speaker_change(
        drama_id, [e.model_dump() for e in payload.undo])


@router.post("/dramas/{drama_id}/merge-speakers", dependencies=[require_permission("lines.edit", "lines.read")],
             response_model=CharactersMergeResult,
             summary="Merge one speaker into another: its lines and its Characters row",
             responses=error_responses(404, 409, 422))
def post_merge_speakers(payload: CharactersMergeRequest, request: Request,
                        drama_id: int = Path(ge=1)):
    return characters_service.merge_speakers(drama_id, payload.source_label, payload.target_label,
                                             user_id=principal_user_id(request))


@router.post("/dramas/{drama_id}/merge-speakers/undo", dependencies=[require_permission("lines.edit", "lines.read")],
             response_model=CharactersMergeResult,
             summary="Undo a speaker merge from the undo id it returned (once, before it expires)",
             responses=error_responses(404, 409, 422))
def post_undo_merge_speakers(payload: CharactersMergeUndoRequest, request: Request,
                             drama_id: int = Path(ge=1)):
    return characters_service.undo_merge_speakers(drama_id, payload.undo_id,
                                                  user_id=principal_user_id(request))
