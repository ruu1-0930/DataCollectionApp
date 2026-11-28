"""Database-backed execution of verified capture snapshots outside request workers."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

import click
from flask import current_app

from access import AccessError
from models.models import CaptureSnapshotJob, CollectionSession
from services.collection_ingest import server_now, write_transaction
from services.snapshot_repository import SnapshotError


_LEASE = timedelta(minutes=20)
_DEFER = timedelta(seconds=30)
_MAX_FAILURES = 5
_DEFERRED_CODES = {'export_in_progress', 'automatic_job_expired', 'snapshot_cleanup_pending'}
_TERMINAL_CODES = {'forbidden', 'patient_not_found', 'session_not_found', 'scope_mismatch'}


@dataclass(frozen=True)
class CaptureSnapshotLease:
    capture_id: str
    token: str


def _claim_next():
    with write_transaction() as session:
        now = server_now()
        row = (session.query(CaptureSnapshotJob).filter_by(state='pending')
               .filter(CaptureSnapshotJob.available_at <= now)
               .order_by(CaptureSnapshotJob.available_at, CaptureSnapshotJob.capture_id)
               .with_for_update(skip_locked=True).first())
        if row is None:
            return None
        row.lease_token = str(uuid4())
        row.available_at = now + _LEASE
        return CaptureSnapshotLease(row.capture_id, row.lease_token)


def require_lease(session, lease):
    """Called inside the patient-scoped reserve/publish transactions."""
    row = (session.query(CaptureSnapshotJob).filter_by(capture_id=lease.capture_id)
           .with_for_update().one_or_none())
    if (row is None or row.state != 'pending' or row.lease_token != lease.token
            or row.available_at <= server_now()):
        raise SnapshotError('automatic_job_expired')
    return row


def defer_if_exporting(session, patient_id):
    from services.data_export import assert_no_export

    try:
        assert_no_export(session, patient_id)
    except AccessError as error:
        raise SnapshotError(error.code) from None


def _record_outcome(lease, code):
    with write_transaction() as session:
        row = (session.query(CaptureSnapshotJob).filter_by(capture_id=lease.capture_id)
               .with_for_update().one_or_none())
        if row is None or row.lease_token != lease.token:
            return 'discarded'
        now = server_now()
        row.lease_token = None
        row.error_code = code
        if code is None:
            row.state = 'completed'
            return 'completed'
        if code in _DEFERRED_CODES:
            row.available_at = now + _DEFER
            return 'deferred'
        row.failures += 1
        if code in _TERMINAL_CODES or row.failures >= _MAX_FAILURES:
            row.state = 'failed'
            return 'failed'
        row.available_at = now + _DEFER * 2 ** (row.failures - 1)
        return 'deferred'


def process_next_capture_snapshot():
    if not current_app.config['CAPTURE_AUTOSNAPSHOT_ENABLED'] or (lease := _claim_next()) is None:
        return None
    with write_transaction() as session:
        capture = session.get(CollectionSession, lease.capture_id)
        scope = (capture.clinician_id, capture.patient_id) if capture else None
    if scope is None:
        return 'discarded'
    from services.analysis_snapshot import AnalysisSnapshotService

    service = AnalysisSnapshotService()
    actor_id, patient_id = scope
    try:
        service.ensure_capture(actor_id=actor_id, patient_id=patient_id, capture_id=lease.capture_id, automatic_lease=lease)
    except SnapshotError as error:
        if error.code == 'forbidden':
            try:
                service.retire_denied_automatic_attempt(actor_id=actor_id, patient_id=patient_id, automatic_lease=lease)
            except SnapshotError:
                return _record_outcome(lease, 'snapshot_cleanup_pending')
        return _record_outcome(lease, error.code)
    return _record_outcome(lease, None)


def register_capture_snapshot_cli(app):
    @app.cli.command('run-capture-snapshots')
    @click.option('--limit', type=click.IntRange(1, 20), default=4, show_default=True)
    def run_capture_snapshots(limit):
        """Process due jobs without preparing any Agent report."""
        if not current_app.config['CAPTURE_AUTOSNAPSHOT_ENABLED']:
            raise click.ClickException('capture_autosnapshot_disabled')
        counts = dict(completed=0, deferred=0, failed=0, discarded=0)
        try:
            for _ in range(limit):
                outcome = process_next_capture_snapshot()
                if outcome is None:
                    break
                counts[outcome] += 1
        except Exception:
            raise click.ClickException('capture_autosnapshot_worker_failed') from None
        click.echo(' '.join(f'{key}={value}' for key, value in counts.items()))
