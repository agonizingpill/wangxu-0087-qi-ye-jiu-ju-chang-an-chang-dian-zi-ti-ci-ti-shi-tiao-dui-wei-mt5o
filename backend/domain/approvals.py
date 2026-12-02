"""Bind in-window rehearsal evidence to exactly one independent cue approval.

Calibrations are the on-site pinning of a cue mark to an observed mark. Only
one calibration is ever accepted per replay; retries with the same calibration
return the accepted record without queueing another job. Alignment results are
stored per calibration generation, so a pre-calibration calculation that
finishes late can never be used once a calibration has been accepted.
"""
from hashlib import sha256
import json

from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from core.errors import DomainError
from core.jobs import enqueue
from domain.alignment import warp
from domain.cues import current, replay, verify_display
from domain.rosters import Ref, active, run


class Approval(BaseModel):
    replay_code: Ref
    certificate_ref: Ref


class CalibrationForm(BaseModel):
    reference_index: int = Field(ge=0)
    replay_index: int = Field(ge=0)


def result(conn, code, *, required=True):
    """Return the alignment result for the currently accepted generation."""
    row = conn.execute(
        "SELECT ar.* FROM alignment_results ar "
        "LEFT JOIN calibrations c ON c.id = ar.calibration_id "
        "WHERE ar.replay_code=%s AND ar.scope = (CASE WHEN c.id IS NULL THEN 0 ELSE 1 END)",
        (code,),
    ).fetchone()
    if required and row is None:
        raise DomainError(409, "Replay alignment is required")
    return row


def calibration(conn, code, *, required=True):
    row = conn.execute("SELECT * FROM calibrations WHERE replay_code=%s", (code,)).fetchone()
    if required and row is None:
        raise DomainError(404, "No on-site calibration has been accepted for this replay")
    return row


def current_replay(conn, code):
    event = replay(conn, code)
    cue = current(conn, event["run_code"], event["cue_code"], event["revision"])
    verify_display(conn, event["run_code"], cue["character_code"], event["screen_code"])
    return event, cue


def _open_job(conn, code, calibration_id):
    return conn.execute(
        "SELECT id, kind, status FROM jobs WHERE status='queued' "
        "AND payload @> %s::jsonb ORDER BY id DESC LIMIT 1",
        (Jsonb({"code": code, "calibration_id": calibration_id}),),
    ).fetchone()


def queue(conn, code):
    current_replay(conn, code)
    accepted = calibration(conn, code, required=False)
    return enqueue(conn, "align_cue", {
        "code": code,
        "calibration_id": None if accepted is None else accepted["id"],
    })


def submit_calibration(conn, code, form, actor):
    """Accept one calibration per replay; identical retries do not re-order."""
    event, _cue = current_replay(conn, code)
    # Locking the replay serialises two technicians submitting at once.
    conn.execute("SELECT code FROM cue_replays WHERE code=%s FOR UPDATE", (code,))
    ref_len = len(_cue["reference_marks"])
    obs_len = len(event["observed_marks"])
    if form.reference_index >= ref_len or form.replay_index >= obs_len:
        raise DomainError(422, "Calibration point is outside the mark sequences")

    existing = calibration(conn, code, required=False)
    if existing is not None:
        if (existing["reference_index"], existing["replay_index"]) != (
            form.reference_index, form.replay_index
        ):
            raise DomainError(409, "A calibration has already been accepted for this replay")
        # The calibration was already accepted, so this is a retry: never open
        # a second order. A still-queued job is returned for tracking only.
        return {"calibration": existing, "job": _open_job(conn, code, existing["id"]),
                "duplicate": True}

    accepted = conn.execute(
        "INSERT INTO calibrations(replay_code,reference_index,replay_index,created_by) "
        "VALUES (%s,%s,%s,%s) RETURNING *",
        (code, form.reference_index, form.replay_index, actor),
    ).fetchone()
    job = enqueue(conn, "align_cue", {"code": code, "calibration_id": accepted["id"]})
    return {"calibration": accepted, "job": job, "duplicate": False}


def calculate(conn, code, calibration_id=None):
    event, cue = current_replay(conn, code)
    accepted = calibration(conn, code, required=False)
    if calibration_id is None:
        # A queued pre-calibration job that wakes after a calibration was
        # accepted must fail: its generation can never back a signature.
        if accepted is not None:
            raise DomainError(409, "Calibration accepted before this alignment ran")
    elif accepted is None or accepted["id"] != calibration_id:
        raise DomainError(409, "Calibration is no longer accepted for this replay")

    scope = 0 if calibration_id is None else 1
    stored = conn.execute(
        "SELECT * FROM alignment_results WHERE replay_code=%s AND scope=%s",
        (code, scope),
    ).fetchone()
    if stored:
        return stored

    pin = None if accepted is None else (accepted["reference_index"], accepted["replay_index"])
    try:
        model = warp(cue["reference_marks"], event["observed_marks"], pin=pin)
    except (ValueError, RuntimeError) as exc:
        raise DomainError(409, str(exc)) from None
    digest = sha256(json.dumps(cue["reference_marks"], sort_keys=True).encode()).hexdigest()
    row = conn.execute(
        "INSERT INTO alignment_results(replay_code,result,cue_digest,calibration_id,scope) "
        "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (replay_code, scope) DO NOTHING RETURNING *",
        (code, Jsonb(model), digest, calibration_id, scope),
    ).fetchone()
    if row is None:  # Another worker finished this generation first.
        return conn.execute(
            "SELECT * FROM alignment_results WHERE replay_code=%s AND scope=%s",
            (code, scope),
        ).fetchone()
    return row


def _within_tolerances(measured, max_lag_ms):
    return all(
        0 <= path["median_lag_ms"] <= max_lag_ms
        and path["maximum_jitter_ms"] <= 45
        and path["average_cost"] <= .20
        for path in measured["paths"]
    )


def read(conn, code, cue_code, revision):
    row = conn.execute(
        "SELECT ac.*, c.reference_index, c.replay_index, c.created_by AS calibration_by, "
        "ar.result AS alignment_result, ar.scope AS alignment_scope, ar.cue_digest "
        "FROM accepted_cues ac "
        "LEFT JOIN calibrations c ON c.id = ac.calibration_id "
        "JOIN alignment_results ar ON ar.id = ac.alignment_id "
        "WHERE ac.run_code=%s AND ac.cue_code=%s AND ac.revision=%s",
        (code, cue_code, revision),
    ).fetchone()
    if row is None:
        raise DomainError(404, "This cue revision has no accepted replay")
    return row


def approve(conn, code, cue_code, revision, form, actor):
    selected = current(conn, code, cue_code, revision)
    batch = run(conn, code)
    evidence = replay(conn, form.replay_code)
    if (evidence["run_code"], evidence["cue_code"], evidence["revision"]) != (code, cue_code, revision):
        raise DomainError(409, "Replay belongs to another cue or show revision")
    verify_display(conn, code, selected["character_code"], evidence["screen_code"])
    active(conn, evidence["window_code"], code, evidence["captured_by"])
    if actor == evidence["captured_by"]:
        raise DomainError(409, "Replay and cue acceptance need independent staff")

    # Only the currently accepted generation may back a signature. A late
    # pre-calibration row is rejected even if its job finished successfully.
    accepted = calibration(conn, form.replay_code, required=False)
    measured_row = result(conn, form.replay_code)
    if measured_row["calibration_id"] != (None if accepted is None else accepted["id"]):
        raise DomainError(409, "Alignment predates the accepted calibration and cannot be signed")
    digest = sha256(json.dumps(selected["reference_marks"], sort_keys=True).encode()).hexdigest()
    if measured_row["cue_digest"] != digest:
        raise DomainError(409, "Cue was edited after this alignment calculation")
    if not _within_tolerances(measured_row["result"], batch["max_lag_ms"]):
        raise DomainError(409, "A minimum-cost path misses timing or shape tolerances")

    return conn.execute(
        "INSERT INTO accepted_cues(run_code,cue_code,revision,replay_code,certificate_ref,"
        "confirmed_by,calibration_id,alignment_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (code, cue_code, revision, form.replay_code, form.certificate_ref, actor,
         None if accepted is None else accepted["id"], measured_row["id"]),
    ).fetchone()
