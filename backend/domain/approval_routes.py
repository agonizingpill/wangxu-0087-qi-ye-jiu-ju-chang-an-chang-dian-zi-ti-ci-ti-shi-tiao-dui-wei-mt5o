"""Expose alignment jobs, on-site calibrations and final cue-sheet acceptance."""
from fastapi import APIRouter, Depends, Response

from core.access import allow
from core.db import transaction
from domain import approvals

router = APIRouter(tags=["Cue timing acceptance"])


@router.post("/replays/{code}/alignment", status_code=202)
def align(code: str, _actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return {"job": approvals.queue(conn, code)}


@router.get("/replays/{code}/alignment")
def result(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return approvals.result(conn, code)


@router.post("/replays/{code}/calibration", status_code=201)
def calibrate(code: str, form: approvals.CalibrationForm, response: Response,
              actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        accepted = approvals.submit_calibration(conn, code, form, actor["username"])
    if accepted["duplicate"]:
        response.status_code = 200
    return accepted


@router.get("/replays/{code}/calibration")
def inspect_calibration(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return approvals.calibration(conn, code)


@router.post("/stage-runs/{code}/cues/{cue_code}/{revision}/approval", status_code=201)
def release(code: str, cue_code: str, revision: int, form: approvals.Approval, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return approvals.approve(conn, code, cue_code, revision, form, actor["username"])


@router.get("/stage-runs/{code}/cues/{cue_code}/{revision}/approval")
def confirm(code: str, cue_code: str, revision: int, _actor=Depends(allow())):
    with transaction() as conn:
        return approvals.read(conn, code, cue_code, revision)
