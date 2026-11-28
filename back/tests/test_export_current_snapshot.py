from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

from models.models import AnalysisSnapshot, CollectionSession, DeviceRawData, GaitSessionRevision
from services import data_export as exports
from tests.test_collection_ingest import batch, capture, event
from tests.test_collection_verification import create_v2, stop_v2, v2_body


def _capture_snapshot(client, capture, task='walk_10m_usual'):
    body = v2_body(capture)
    body['registration']['test_type'] = task
    assert create_v2(client, capture, body).status_code == 200
    assert batch(client, capture, [event()]).status_code == 200
    assert stop_v2(client, capture, {'insole': 1, 'gps': 0, 'radar': 0}).status_code == 200
    return _ensure_snapshot(client, capture)


def _ensure_snapshot(client, capture):
    path = f"/v3/patients/{capture['patient_id']}/collections/{capture['capture_id']}/snapshots:ensure"
    response = client.post(path, headers=capture['headers'])
    assert response.status_code == 201, response.get_json()
    return response.get_json()['snapshot_id']


def _snapshot_pages(capture):
    collection = CollectionSession.query.filter_by(capture_id=capture['capture_id']).one()
    actor = SimpleNamespace(clinician_id=collection.clinician_id)
    return _snapshot_markers(actor, capture['patient_id'], capture['capture_id'])


def _snapshot_markers(actor, patient_id, record_id):
    frozen = exports.create_export_inventory(actor, dict(
        schema_version=1, request_id=str(uuid4()), patient_id=patient_id, scope='records',
        record_ids=[record_id], mode='export', contents=['analysis'],
    ))
    cursor, rows = None, {}
    while True:
        page = exports.read_export_page(actor, frozen['export_id'], 'snapshots', cursor, limit=1)
        assert page['scope_hash'] == frozen['scope_hash']
        for row in page['items']:
            rows[row['id']] = row['is_current_for_record']
        cursor = page['next_cursor']
        if cursor is None:
            return rows


def test_current_snapshot_is_bound_to_frozen_capture_even_before_lazy_invalidation(client, capture, db):
    original = _capture_snapshot(client, capture)
    assert _snapshot_pages(capture) == {original: True}

    # A changed raw source can predate the workbench's lazy invalidation of a published row.
    raw = DeviceRawData.query.filter_by(patient_id=capture['patient_id'], foot='L').one()
    raw.ax = 387.125
    db.session.commit()
    assert _snapshot_pages(capture) == {original: False}
    assert AnalysisSnapshot.query.one().state == 'published'
    assert GaitSessionRevision.query.one().state == 'closed_by_capture_stop'

    replacement = _ensure_snapshot(client, capture)
    assert replacement != original
    assert _snapshot_pages(capture) == {original: False, replacement: True}


def test_nonwalking_capture_snapshot_is_not_a_current_export_analysis(client, capture):
    snapshot_id = _capture_snapshot(client, capture, 'static_standing')
    assert _snapshot_pages(capture) == {snapshot_id: False}


def test_capture_snapshot_from_different_pipeline_is_not_current(client, capture, db):
    snapshot_id = _capture_snapshot(client, capture)
    row = db.session.get(AnalysisSnapshot, snapshot_id)
    data = {column.key: getattr(row, column.key) for column in AnalysisSnapshot.__table__.columns}
    older_pipeline = str(uuid4())
    data.update(id=older_pipeline, analyzer_set_version='other-pipeline', identity_fingerprint='a' * 64,
                published_at=row.published_at + timedelta(seconds=1))
    db.session.add(AnalysisSnapshot(**data))
    db.session.commit()
    assert _snapshot_pages(capture) == {snapshot_id: True, older_pipeline: False}


def test_legacy_snapshot_matches_current_corrected_workbench_and_exact_raw_ids(client, admin_data, admin_scope, db, monkeypatch):
    account = admin_scope['doctor_a']
    actor = SimpleNamespace(clinician_id=account['id'])
    patient, record = admin_data['patient_id'], admin_data['session_id']
    original = admin_data['snapshot_id']
    monkeypatch.setitem(client.application.config, 'GAIT_SNAPSHOT_SCHEMA_VERSION', '2')
    response = client.post(f'/patients/{patient}/gait/sessions/{record}/snapshots:ensure', headers=account['headers'])
    assert response.status_code == 201, response.get_json()
    current = response.get_json()['snapshot_id']
    assert _snapshot_markers(actor, patient, record) == {original: False, current: True}

    monkeypatch.setitem(client.application.config, 'GAIT_SNAPSHOT_SCHEMA_VERSION', '1')
    assert _snapshot_markers(actor, patient, record) == {original: False, current: False}
    monkeypatch.setitem(client.application.config, 'GAIT_SNAPSHOT_SCHEMA_VERSION', '2')

    raw = db.session.get(DeviceRawData, admin_data['raw_ids'][0])
    raw.ax = 887.12
    db.session.commit()
    assert _snapshot_markers(actor, patient, record) == {original: False, current: False}
    assert db.session.get(AnalysisSnapshot, current).state == 'published'
