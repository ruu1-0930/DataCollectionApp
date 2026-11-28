from uuid import uuid4

import pytest

from api.data_export import data_export_bp
from models.models import AnalysisSnapshot, CaptureSnapshotJob
from services.capture_snapshot_jobs import _claim_next, process_next_capture_snapshot
from services.data_export import ExportBatch, ExportInventory
from tests.test_collection_ingest import batch, capture, event
from tests.test_collection_records import other_capture
from tests.test_collection_verification import ZERO, create_v2, stop_v2, v2_body


EXPORTS = '/v2/data-exports'


@pytest.fixture(autouse=True)
def export_routes(app):
    app.register_blueprint(data_export_bp)
    app.config['CAPTURE_AUTOSNAPSHOT_ENABLED'] = True


def _stop_walk(client, cap):
    registration = v2_body(cap)
    registration['registration']['test_type'] = 'walk_10m_usual'
    assert create_v2(client, cap, registration).status_code == 200
    assert batch(client, cap, [event()]).status_code == 200
    assert stop_v2(client, cap, {**ZERO, 'insole': 1}).status_code == 200


def _selection(cap, contents, *, combined=False):
    selection = dict(schema_version=1, request_id=str(uuid4()), mode='export', contents=contents)
    if combined:
        return selection | dict(scope='selected_patients', patient_ids=[cap['patient_id']], clinician_id=None)
    return selection | dict(scope='records', patient_id=cap['patient_id'], record_ids=[cap['capture_id']])


def _post(client, path, headers, payload):
    response = client.post(path, headers=headers, json=payload)
    assert response.status_code == 200, response.get_json()
    return response.get_json()


@pytest.mark.parametrize('combined', [False, True])
def test_analysis_export_waits_for_automatic_snapshot_and_then_grants_frozen_package(client, capture, combined):
    _stop_walk(client, capture)
    request = _selection(capture, ['analysis', 'agent'], combined=combined)
    headers = capture['headers']
    start = EXPORTS + '/batches' if combined else EXPORTS
    blocked = client.post(start, headers=headers, json=request)
    assert blocked.status_code == 409
    assert blocked.get_json() == {'error': {'code': 'export_snapshot_pending'}}
    assert ExportBatch.query.count() == 0 and ExportInventory.query.count() == 0

    assert process_next_capture_snapshot() == 'completed'
    frozen = _post(client, start, headers, request)
    key = request['request_id']
    child = frozen['members'][0]['export_id'] if combined else key
    snapshots = _post(client, f'{EXPORTS}/{child}/pages', headers,
                      dict(kind='snapshots', cursor=None, limit=1, max_bytes=200000, record_id=None))['items']
    assert [item['id'] for item in snapshots] == [AnalysisSnapshot.query.one().id]
    assert snapshots[0]['is_current_for_record'] is True

    finish = dict(state='ready')
    if combined:
        finish['attempt'] = frozen['attempt']
        _post(client, f'{start}/{key}/members/{child}/finish', headers, finish | dict(error_code=None))
    _post(client, f'{start}/{key}/finish', headers, finish)
    token = _post(client, f'{start}/{key}/download-grants', headers, {})['grant']
    assert _post(client, f'{start}/{key}/redeem', {}, {'grant': token})['scope_hash'] == frozen['scope_hash']


def test_claimed_job_blocks_agent_only_and_leaves_raw_export_available(client, capture):
    _stop_walk(client, capture)
    assert _claim_next().capture_id == capture['capture_id']
    raw = _post(client, EXPORTS, capture['headers'], _selection(capture, ['raw']))
    assert list(raw['inventory']['records']) == [capture['capture_id']]
    blocked = client.post(EXPORTS, headers=capture['headers'], json=_selection(capture, ['agent']))
    assert blocked.status_code == 409
    assert blocked.get_json() == {'error': {'code': 'export_snapshot_pending'}}


def test_single_record_with_no_job_ignores_pending_neighbor_under_same_patient(app, client, capture):
    _stop_walk(client, capture)
    app.config['CAPTURE_AUTOSNAPSHOT_ENABLED'] = False
    neighbor = other_capture(capture, 0)
    _stop_walk(client, neighbor)
    app.config['CAPTURE_AUTOSNAPSHOT_ENABLED'] = True

    frozen = _post(client, EXPORTS, capture['headers'], _selection(neighbor, ['analysis']))
    assert list(frozen['inventory']['records']) == [neighbor['capture_id']]
    assert frozen['inventory']['snapshots'] == []


def test_disabled_exports_do_not_require_snapshot_queue_migration(app, client, capture, db):
    app.config['CAPTURE_AUTOSNAPSHOT_ENABLED'] = False
    CaptureSnapshotJob.__table__.drop(db.engine)
    _stop_walk(client, capture)
    frozen = _post(client, EXPORTS, capture['headers'], _selection(capture, ['analysis']))
    assert frozen['inventory']['snapshots'] == []
