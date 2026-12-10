"""
api/routers/jobs_routes.py -- read-only job-list endpoints, reading
`db.job_records` (the cross-process mirror) through `services.jobs_service`.

Also POST /{job_id}/cancel (cross-process: flags the DB row, the
owning process notices via a throttled check) and POST /{job_id}/force-stop
(closes the record of a thread job that ignored Cancel for a minute).

POST /clear-finished and POST /{job_id}/delete permanently erase finished
jobs' history: `local_only()` plus `confirm=true`, so a remote or household
user can never erase it.
"""

from fastapi import APIRouter, Header, Path, Request, Response
from api.auth import local_only, require_permission
from api.schemas import (DeleteConfirm, JobCancelResult, JobDeleteResult, JobForceStopResult,
                         JobListResponse, JobQueueSummary, JobRecord, JobsClearFinishedResult,
                         QuickReadDropResult, QuickReadRecent, QuickReadRun, QuickReadRunList, error_responses)
from lib.errors import NotFoundError
from services import jobs_service, quick_read_runs

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.get("", dependencies=[require_permission("library.read")], response_model=JobListResponse,
            summary="Every job this app knows about, cross-process, newest-started first")
def list_jobs(request: Request):
    items = [JobRecord(**r) for r in jobs_service.list_jobs(principal=request.state.principal)]
    return JobListResponse(items=items, count=len(items))


# Declared before /{job_id}, which would otherwise take this path.
@router.get("/queue-summary", dependencies=[require_permission("library.read")],
            response_model=JobQueueSummary,
            summary="How many jobs run and wait, and the caller's own places in the GPU queue")
def queue_summary(request: Request):
    return JobQueueSummary(**jobs_service.queue_summary(principal=request.state.principal))


@router.get("/quick-reads", dependencies=[require_permission("library.read")],
            response_model=QuickReadRunList,
            summary="Quick read runs still working (site, chapter, pages left), for the Jobs tab")
def list_quick_reads(request: Request):
    items = [QuickReadRun(**r) for r in quick_read_runs.list_runs(principal=request.state.principal)]
    recent = [QuickReadRecent(**r) for r in quick_read_runs.recent_runs(principal=request.state.principal)]
    return QuickReadRunList(items=items, count=len(items), recent=recent)


@router.post("/quick-reads/drop-all", dependencies=[require_permission("jobs.cancel")],
             response_model=QuickReadDropResult,
             summary="Drop every Quick read run the caller may see: queued pages are not worked on")
def drop_all_quick_reads(request: Request):
    return QuickReadDropResult(**quick_read_runs.drop_all(principal=request.state.principal))


@router.post("/quick-reads/{run_id}/drop", dependencies=[require_permission("jobs.cancel")],
             response_model=QuickReadDropResult, summary="Drop one Quick read run",
             responses=error_responses(404))
def drop_quick_read(request: Request, run_id: str = Path(min_length=8, max_length=64, pattern="^[A-Za-z0-9-]+$")):
    result = quick_read_runs.drop_run(run_id, principal=request.state.principal)
    return QuickReadDropResult(dropped_runs=1, dropped_pages=result["dropped_pages"])


@router.get("/{job_id}", dependencies=[require_permission("library.read")], response_model=JobRecord, summary="One job's cross-process record",
            responses={**error_responses(404), 204: {"description": "X-Baihe-Probe sent and no such job"}})
def get_job(request: Request, job_id: str = Path(min_length=1), x_baihe_probe: str = Header(None)):
    # The page asks after jobs that usually don't exist yet (a stage's fixed per-title id);
    # a 404 there is logged as a red console error, so a probe gets an empty 204 instead.
    # The header, not a query string, keeps the URL the same as a plain read. A job the caller may not see answers the same way, so a probe tells nothing more than a 404 did.
    try:
        return JobRecord(**jobs_service.get_job(job_id, principal=request.state.principal))
    except NotFoundError:
        if not x_baihe_probe:
            raise
        return Response(status_code=204)


@router.post("/{job_id}/cancel", dependencies=[require_permission("jobs.cancel")], response_model=JobCancelResult,
             summary="Request cancellation of a queued/running job (any process)",
             responses=error_responses(404, 409))
def cancel_job(request: Request, job_id: str = Path(min_length=1)):
    return JobCancelResult(**jobs_service.cancel_job(job_id, principal=request.state.principal))


@router.post("/{job_id}/force-stop", dependencies=[require_permission("jobs.cancel")], response_model=JobForceStopResult,
             summary="Close the record of a thread job that ignored Cancel for over a minute",
             responses=error_responses(404, 409))
def force_stop_job(request: Request, job_id: str = Path(min_length=1)):
    return JobForceStopResult(**jobs_service.force_stop_job(job_id, principal=request.state.principal))


@router.post("/clear-finished", dependencies=[local_only()], response_model=JobsClearFinishedResult,
             summary="PC only: permanently delete every finished job record (confirm=true)",
             responses=error_responses(422))
def clear_finished_jobs(body: DeleteConfirm):
    return JobsClearFinishedResult(**jobs_service.clear_finished_jobs(confirm=body.confirm))


@router.post("/{job_id}/delete", dependencies=[local_only()], response_model=JobDeleteResult,
             summary="PC only: permanently delete one finished job record (confirm=true)",
             responses=error_responses(404, 409, 422))
def delete_job(request: Request, body: DeleteConfirm, job_id: str = Path(min_length=1)):
    return JobDeleteResult(**jobs_service.delete_job(
        job_id, confirm=body.confirm, principal=request.state.principal))
