"""Verified stop enrollment and durable deterministic snapshot execution."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

from config import create_app
from models.models import AnalysisSnapshot, CaptureSnapshotJob, CollectionSession, Patient, SnapshotBuildAttempt
from services import data_management as deletion
from services.analysis_snapshot import AnalysisSnapshotService
from services.capture_snapshot_jobs import process_next_capture_snapshot
from services.data_export import create_export_inventory, finish_export, read_export_page
from services.snapshot_pipeline import SnapshotPipeline
from tests.test_collection_ingest import batch, capture, event
from tests.test_collection_records import other_capture
from tests.test_collection_verification import ZERO, create_v2, receipt, stop_v2, v2_body
from tests.test_d01_bundle_closure import Agent


@pytest.fixture(autouse=True)
def auto_snapshot_enabled(app):
    app.config['CAPTURE_AUTOSNAPSHOT_ENABLED'] = True


def stop_walk(client, capture, *, test_type='walk_10m_usual', actual=1, expected=1):
    body = v2_body(capture)
    body['registration']['test_type'] = test_type
    assert create_v2(client, capture, body).status_code == 200
    if actual:
        assert batch(client, capture, [event()]).status_code == 200
    return receipt(stop_v2(client, capture, {**ZERO, 'insole': expected}))


def test_stop_enrolls_once_and_worker_publishes_existing_v3_pipeline(client, capture, db):
    verified = stop_walk(client, capture)
    assert verified['upload_state'] == 'verified'
    assert receipt(stop_v2(client, capture, verified['expected_counts'])) == verified
    assert CaptureSnapshotJob.query.count() == 1
    assert AnalysisSnapshot.query.count() == 0 and SnapshotBuildAttempt.query.count() == 0

    assert process_next_capture_snapshot() == 'completed'
    assert process_next_capture_snapshot() is None
    row = AnalysisSnapshot.query.one()
    assert row.snapshot_schema_version == '3' and row.state == 'published'
    assert row.analyzer_set_version == 'snapshot-pipeline-v4'
    assert SnapshotBuildAttempt.query.count() == 1
    source = db.session.get(CollectionSession, capture['capture_id'])
    actor = SimpleNamespace(clinician_id=source.clinician_id)
    inventory = create_export_inventory(actor, dict(schema_version=1, request_id=str(uuid4()),
        patient_id=source.patient_id, scope='records', record_ids=[source.capture_id], mode='export', contents=['analysis']))
    exported = read_export_page(actor, inventory['export_id'], 'snapshots')['items']
    assert len(exported) == 1 and exported[0]['id'] == row.id and exported[0]['is_current_for_record'] is True
    path = f"/v3/patients/{capture['patient_id']}/collections/{capture['capture_id']}/snapshots:ensure"
    response = client.post(path, headers=capture['headers'])
    assert response.status_code == 200 and response.get_json()['snapshot_id'] == row.id


@pytest.mark.parametrize(('test_type', 'actual', 'expected'), [
    ('tug', 1, 1), ('walk_10m_usual', 0, 0), ('walk_10m_usual', 1, 2),
])
def test_ineligible_stops_never_enroll(client, capture, test_type, actual, expected):
    stop_walk(client, capture, test_type=test_type, actual=actual, expected=expected)
    assert CaptureSnapshotJob.query.count() == 0


def test_replaying_stop_while_enabling_does_not_backfill_existing_capture(app, client, capture):
    app.config['CAPTURE_AUTOSNAPSHOT_ENABLED'] = False
    verified = stop_walk(client, capture)
    app.config['CAPTURE_AUTOSNAPSHOT_ENABLED'] = True
    assert receipt(stop_v2(client, capture, verified['expected_counts'])) == verified
    assert CaptureSnapshotJob.query.count() == 0


def test_worker_recovers_only_its_own_expired_snapshot_attempt(client, capture, db, monkeypatch):
    stop_walk(client, capture)
    clock = datetime.now(timezone.utc).replace(tzinfo=None)
    monkeypatch.setattr('services.capture_snapshot_jobs.server_now', lambda: clock)
    build = SnapshotPipeline.build_from_revision

    def interrupted(*args):
        raise KeyboardInterrupt()

    monkeypatch.setattr(SnapshotPipeline, 'build_from_revision', interrupted)
    with pytest.raises(KeyboardInterrupt):
        process_next_capture_snapshot()
    assert SnapshotBuildAttempt.query.one().state == 'running'
    assert process_next_capture_snapshot() is None

    clock += timedelta(hours=1)
    monkeypatch.setattr(SnapshotPipeline, 'build_from_revision', build)
    assert process_next_capture_snapshot() == 'completed'
    db.session.expire_all()
    assert [row.state for row in SnapshotBuildAttempt.query.order_by(SnapshotBuildAttempt.attempt_number)] == [
        'failed', 'succeeded']
    assert AnalysisSnapshot.query.count() == 1


def test_ownership_change_retires_crashed_automatic_attempt(client, capture, admin_scope, db, monkeypatch):
    stop_walk(client, capture)
    clock = datetime.now(timezone.utc).replace(tzinfo=None)
    monkeypatch.setattr('services.capture_snapshot_jobs.server_now', lambda: clock)

    def interrupted(*args):
        raise KeyboardInterrupt()

    monkeypatch.setattr(SnapshotPipeline, 'build_from_revision', interrupted)
    with pytest.raises(KeyboardInterrupt):
        process_next_capture_snapshot()
    db.session.get(Patient, capture['patient_id']).clinician_id = admin_scope['doctor_b']['id']
    db.session.commit()
    clock += timedelta(hours=1)

    assert process_next_capture_snapshot() == 'failed'
    job = db.session.get(CaptureSnapshotJob, capture['capture_id'])
    assert (job.state, job.error_code) == ('failed', 'forbidden')
    attempt = db.session.get(SnapshotBuildAttempt, job.build_attempt_id)
    assert (attempt.state, attempt.error_code) == ('failed', 'automatic_job_expired')
    assert AnalysisSnapshot.query.count() == 0


def test_active_export_defers_auto_while_manual_ensure_stays_available(client, capture, db, monkeypatch):
    stop_walk(client, capture)
    row = db.session.get(CollectionSession, capture['capture_id'])
    actor = SimpleNamespace(clinician_id=row.clinician_id)
    package = create_export_inventory(actor, dict(
        schema_version=1, request_id=str(uuid4()), patient_id=row.patient_id,
        scope='patient', record_ids=[], mode='export', contents=['profiles']))
    clock = datetime.now(timezone.utc).replace(tzinfo=None)
    monkeypatch.setattr('services.capture_snapshot_jobs.server_now', lambda: clock)

    assert process_next_capture_snapshot() == 'deferred'
    assert SnapshotBuildAttempt.query.count() == 0
    manual = AnalysisSnapshotService().ensure_capture(actor_id=actor.clinician_id, patient_id=row.patient_id,
                                                       capture_id=row.capture_id)
    assert manual.created
    finish_export(actor, package['export_id'], 'failed')
    clock += timedelta(minutes=1)
    assert process_next_capture_snapshot() == 'completed'
    assert SnapshotBuildAttempt.query.count() == 1 and AnalysisSnapshot.query.count() == 1


def test_export_started_during_analysis_defers_publish_and_finishes_its_attempt(client, capture, db, monkeypatch):
    stop_walk(client, capture)
    row = db.session.get(CollectionSession, capture['capture_id'])
    actor = SimpleNamespace(clinician_id=row.clinician_id)
    request = dict(schema_version=1, request_id=str(uuid4()), patient_id=row.patient_id,
                   scope='patient', record_ids=[], mode='export', contents=['raw'])
    build = SnapshotPipeline.build_from_revision

    def start_export(pipeline, revision):
        result = build(pipeline, revision)
        create_export_inventory(actor, request)
        return result

    monkeypatch.setattr(SnapshotPipeline, 'build_from_revision', start_export)
    assert process_next_capture_snapshot() == 'deferred'
    assert AnalysisSnapshot.query.count() == 0
    attempt = SnapshotBuildAttempt.query.one()
    assert (attempt.state, attempt.error_code) == ('failed', 'export_in_progress')
    assert finish_export(actor, request['request_id'], 'ready')['state'] == 'ready'


def test_busy_manual_attempt_remains_owned_and_does_not_starve_next_capture(client, capture, db, monkeypatch):
    stop_walk(client, capture)
    actor = db.session.get(CollectionSession, capture['capture_id']).clinician_id
    build = SnapshotPipeline.build_from_revision

    def interrupted(*args):
        raise KeyboardInterrupt()

    monkeypatch.setattr(SnapshotPipeline, 'build_from_revision', interrupted)
    with pytest.raises(KeyboardInterrupt):
        AnalysisSnapshotService().ensure_capture(actor_id=actor, patient_id=capture['patient_id'],
                                                 capture_id=capture['capture_id'])
    assert process_next_capture_snapshot() == 'deferred'
    assert SnapshotBuildAttempt.query.one().state == 'running'

    neighbor = other_capture(capture, 0)
    stop_walk(client, neighbor)
    monkeypatch.setattr(SnapshotPipeline, 'build_from_revision', build)
    assert process_next_capture_snapshot() == 'completed'
    assert AnalysisSnapshot.query.count() == 1
    assert db.session.get(CaptureSnapshotJob, neighbor['capture_id']).state == 'completed'
    assert db.session.get(CaptureSnapshotJob, capture['capture_id']).state == 'pending'
    assert SnapshotBuildAttempt.query.filter_by(state='running').count() == 1

    clock = datetime.now(timezone.utc).replace(tzinfo=None)
    monkeypatch.setattr('services.capture_snapshot_jobs.server_now', lambda: clock)
    for number in range(4):
        clock += timedelta(minutes=30)
        assert process_next_capture_snapshot() == ('failed' if number == 3 else 'deferred')
    db.session.expire_all()
    job = db.session.get(CaptureSnapshotJob, capture['capture_id'])
    assert (job.state, job.error_code, job.failures) == ('failed', 'snapshot_building', 5)
    assert SnapshotBuildAttempt.query.filter_by(state='running').count() == 1


def test_expired_worker_cannot_publish_after_replacement_claim(client, capture, db, monkeypatch):
    stop_walk(client, capture)
    clock = datetime.now(timezone.utc).replace(tzinfo=None)
    monkeypatch.setattr('services.capture_snapshot_jobs.server_now', lambda: clock)
    build = SnapshotPipeline.build_from_revision

    def overlap(pipeline, revision):
        nonlocal clock
        result = build(pipeline, revision)
        clock += timedelta(hours=1)
        monkeypatch.setattr(SnapshotPipeline, 'build_from_revision', build)
        assert process_next_capture_snapshot() == 'completed'
        return result

    monkeypatch.setattr(SnapshotPipeline, 'build_from_revision', overlap)
    assert process_next_capture_snapshot() == 'discarded'
    assert AnalysisSnapshot.query.count() == 1
    assert SnapshotBuildAttempt.query.filter_by(state='succeeded').count() == 1
    assert SnapshotBuildAttempt.query.filter_by(state='failed', error_code='automatic_job_expired').count() == 1


def test_repeated_pipeline_failure_has_bounded_retry(client, capture, db, monkeypatch):
    stop_walk(client, capture)
    clock = datetime.now(timezone.utc).replace(tzinfo=None)
    monkeypatch.setattr('services.capture_snapshot_jobs.server_now', lambda: clock)

    def unavailable(*args):
        raise ValueError('synthetic')

    monkeypatch.setattr(SnapshotPipeline, 'build_from_revision', unavailable)
    for number in range(5):
        expected = 'failed' if number == 4 else 'deferred'
        assert process_next_capture_snapshot() == expected
        assert process_next_capture_snapshot() is None
        clock += timedelta(hours=1)
    assert process_next_capture_snapshot() is None
    job = db.session.get(CaptureSnapshotJob, capture['capture_id'])
    assert (job.failures, job.state, job.error_code) == (5, 'failed', 'snapshot_unavailable')
    assert SnapshotBuildAttempt.query.filter_by(state='failed').count() == 5
    assert AnalysisSnapshot.query.count() == 0


def test_cli_without_due_jobs_reports_only_counts(app):
    result = app.test_cli_runner().invoke(args=['run-capture-snapshots', '--limit', '2'])
    assert result.exit_code == 0 and result.output == 'completed=0 deferred=0 failed=0 discarded=0\n'


def test_opt_in_startup_requires_queue_migration():
    config = {'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:', 'SECRET_KEY': 'test-secret',
              'CAPTURE_AUTOSNAPSHOT_ENABLED': True}
    with pytest.raises(RuntimeError, match='capture_autosnapshot_requires_migration_015'):
        create_app(config)


def test_capture_deletion_cascades_only_its_queue_row(client, capture, db, monkeypatch):
    neighbor = other_capture(capture, 0)
    for cap in (capture, neighbor):
        stop_walk(client, cap)
    db.session.execute(text('PRAGMA foreign_keys=ON'))
    cap = db.session.get(CollectionSession, capture['capture_id'])
    actor = SimpleNamespace(clinician_id=cap.clinician_id)
    scope = dict(kind='capture', patient_id=cap.patient_id, record_id=cap.capture_id)
    preview = deletion.preview_delete(actor, scope, 'synthetic', client=Agent())
    operation = deletion.begin_delete(actor, dict(request_id=str(uuid4()), preview_id=preview['preview_id'],
        discard_pending=False), 'synthetic', client=Agent())

    class Workbench:
        def purge(self, active, token):
            return dict(schema_version=1, operation_id=active['operation_id'], scope_hash=active['scope_hash'],
                        completed=True, count=0)

    monkeypatch.setattr(deletion, 'WorkbenchBundleClient', Workbench)
    result = deletion.continue_delete(actor, operation['operation_id'], 'synthetic', client=Agent())
    assert result['state'] == 'completed'
    db.session.expire_all()
    assert db.session.get(CaptureSnapshotJob, capture['capture_id']) is None
    assert db.session.get(CaptureSnapshotJob, neighbor['capture_id']) is not None
