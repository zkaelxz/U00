"""
api/routers/review_lines_routes.py -- the Review stage's READ-ONLY line
views for one drama: paginated/filtered line list,
transcript search, find-and-replace PREVIEW, coverage check, pacing check,
lines whose source changed after translation, per-line provenance,
original-transcript text and word timings, and speaker guesses for lines with none.

Every route here only reads. The find-and-replace preview is a POST solely
because it takes a request body; it writes nothing. Lines are addressed by
permanent line id, never by position.
"""

from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, Path, Query
from pydantic import Field
from api.auth import require_permission
from api.schemas import (ReviewLinesCoverage, ReviewLinesFindReplaceRequest,
                         ReviewLineIndexEntry, ReviewLinesLine, ReviewLinesMatch, ReviewLinesOriginalText,
                         ReviewLinesPacing, ReviewLinesPage, ReviewLinesProvenance,
                         ReviewLinePosition, ReviewLineWords, ReviewSourceChanged, ReviewSpeakerSuggestions,
                         error_responses)
from services import review_lines_service, source_change_service, speaker_suggest_service

router = APIRouter(prefix="/api/review", tags=["review"])

_404 = error_responses(404)
_404_422 = error_responses(404, 422)


@router.get("/dramas/{drama_id}/lines", dependencies=[require_permission("lines.read")], response_model=ReviewLinesPage,
            summary="One page of a drama's lines, optionally only flagged/untranslated/unreviewed/shaky/risk/marked",
            responses=_404_422)
def get_review_lines(drama_id: int = Path(ge=1), page: int = Query(1, ge=1),
                     page_size: int = Query(40, ge=1, le=200), only: str = "all"):
    return review_lines_service.list_review_lines(drama_id, page, page_size, only)


@router.get("/dramas/{drama_id}/line-index", dependencies=[require_permission("lines.read")],
            response_model=List[ReviewLineIndexEntry],
            summary="Every line in order: id, position and times only", responses=_404)
def get_review_line_index(drama_id: int = Path(ge=1)):
    return review_lines_service.list_line_index(drama_id)


@router.get("/dramas/{drama_id}/all-lines", dependencies=[require_permission("lines.read")],
            response_model=List[ReviewLinesLine],
            summary="Every line in order, as the paged list returns them but without the counts",
            responses=_404)
def get_review_all_lines(drama_id: int = Path(ge=1)):
    return review_lines_service.list_all_lines(drama_id)


@router.get("/dramas/{drama_id}/search", dependencies=[require_permission("lines.read")], response_model=List[ReviewLinesLine],
            summary="Lines whose source or translation contains a term",
            responses=_404_422)
def search_review_lines(drama_id: int = Path(ge=1),
                        term: str = Query(..., min_length=1, max_length=500),
                        limit: int = Query(50, ge=1, le=200),
                        after: Optional[int] = Query(None, ge=-1, description="Only lines after this line "
                                                                                 "position (Load more).")):
    return review_lines_service.search_lines(drama_id, term, limit, after)


@router.post("/dramas/{drama_id}/find-replace/preview", dependencies=[require_permission("lines.read")], response_model=List[ReviewLinesMatch],
             summary="Preview a find-and-replace over translated text (writes nothing)",
             responses=_404_422)
def post_find_replace_preview(body: ReviewLinesFindReplaceRequest, drama_id: int = Path(ge=1)):
    """POST only because of the request body; nothing is applied or saved."""
    return review_lines_service.preview_find_replace(
        drama_id, body.find, body.replace, case_sensitive=body.case_sensitive,
        use_regex=body.use_regex, whole_word=body.whole_word)


@router.get("/dramas/{drama_id}/source-changed", dependencies=[require_permission("lines.read")],
            response_model=ReviewSourceChanged,
            summary="Lines whose source text changed after they were translated",
            responses=_404)
def get_review_source_changed(drama_id: int = Path(ge=1)):
    return source_change_service.get_source_changed(drama_id)


@router.get("/dramas/{drama_id}/coverage", dependencies=[require_permission("lines.read")], response_model=ReviewLinesCoverage,
            summary="Coverage check: long lines, large gaps, blank source/translation",
            responses=_404)
def get_review_coverage(drama_id: int = Path(ge=1)):
    return review_lines_service.get_coverage_report(drama_id)


@router.get("/dramas/{drama_id}/pacing-flags", dependencies=[require_permission("lines.read")], response_model=ReviewLinesPacing,
            summary="Lines whose translation is a poor fit for their time slot",
            responses=_404)
def get_review_pacing_flags(drama_id: int = Path(ge=1)):
    return review_lines_service.get_pacing_flags(drama_id)


@router.get("/dramas/{drama_id}/lines/{line_id}/provenance", dependencies=[require_permission("lines.read")],
            response_model=ReviewLinesProvenance,
            summary="Read-only 'What happened here?' view for one line",
            responses=_404)
def get_review_line_provenance(drama_id: int = Path(ge=1), line_id: int = Path(ge=1)):
    return review_lines_service.get_line_provenance(drama_id, line_id)


@router.get("/dramas/{drama_id}/lines/{line_id}/original-text", dependencies=[require_permission("lines.read")],
            response_model=ReviewLinesOriginalText,
            summary="What the latest raw transcription originally said for one line",
            responses=_404)
def get_review_line_original_text(drama_id: int = Path(ge=1), line_id: int = Path(ge=1)):
    return review_lines_service.get_original_text(drama_id, line_id)


@router.get("/dramas/{drama_id}/lines/{line_id}/words", dependencies=[require_permission("lines.read")],
            response_model=ReviewLineWords,
            summary="One line's word timings for the waveform (empty when they don't fit its text)",
            responses=_404)
def get_review_line_words(drama_id: int = Path(ge=1), line_id: int = Path(ge=1)):
    return review_lines_service.get_line_words(drama_id, line_id)


@router.get("/dramas/{drama_id}/flagged-adjacent", dependencies=[require_permission("lines.read")],
            response_model=ReviewLinePosition,
            summary="The nearest flagged (unreviewed, no-speaker, or marked) line before/after a line, across pages",
            responses=_404_422)
def get_review_flagged_adjacent(drama_id: int = Path(ge=1),
                                direction: Literal["next", "prev"] = "next",
                                from_line_id: Optional[int] = Query(None, ge=1),
                                page_size: int = Query(40, ge=1, le=200), only: str = "all",
                                kind: Literal["flagged", "unreviewed", "no_speaker", "marked",
                                              "flagged_or_marked"] = "flagged"):
    return review_lines_service.adjacent_flagged(drama_id, direction == "next", from_line_id,
                                                 page_size, only, kind)


@router.get("/dramas/{drama_id}/speaker-suggestions", dependencies=[require_permission("lines.read")],
            response_model=ReviewSpeakerSuggestions,
            summary="Speakers to offer for lines that have none (nothing is applied)",
            responses=_404_422)
def get_review_speaker_suggestions(drama_id: int = Path(ge=1),
                                   line_id: List[Annotated[int, Field(ge=1)]] = Query(..., max_length=200)):
    return speaker_suggest_service.suggest_speakers(drama_id, line_id)
