from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from api.data_export import data_export_bp
from models.models import Clinician, DeviceRawData, Patient


BASE = '/v2/data-exports/batches'


@pytest.fixture(autouse=True)
def export_routes(app):
    app.register_blueprint(data_export_bp)


def selection(ids=(), doctor=None):
    return dict(schema_version=1, request_id=str(uuid4()),
                scope='selected_patients' if doctor is None else 'doctor_all',
                patient_ids=list(ids), clinician_id=doctor, mode='export', contents=['profiles', 'raw'])


def post_ok(client, url, headers, body):
    response = client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def finish_member(client, batch, member, headers, error=None):
    return post_ok(client, f'{BASE}/{batch["batch_id"]}/members/{member["export_id"]}/finish', headers,
                   dict(attempt=batch['attempt'], state='failed' if error else 'ready', error_code=error))


def test_doctor_all_is_server_selected_and_remains_frozen(client, admin_scope, admin_data, db):
    doctor = admin_scope['doctor_a']
    req = selection(doctor=doctor['id'])
    assert client.post(BASE, headers=admin_scope['doctor_b']['headers'], json=req).status_code == 403
    first = post_ok(client, BASE, doctor['headers'], req)
    patient_id = admin_data['patient_id']
    assert [member['patient_id'] for member in first['members']] == [patient_id]
    assert first['members'][0]['record_count'] == 1
    db.session.add(Patient(clinician_id=doctor['id'], subject_id='#synthetic-new'))
    db.session.commit()
    assert post_ok(client, BASE, doctor['headers'], req) == first
    listing = client.get(BASE + '?limit=1', headers=doctor['headers']).get_json()
    assert listing == dict(schema_version=1, batches=[first], next_offset=None)
    assert client.get(f'{BASE}/{first["batch_id"]}', headers=admin_scope['admin']['headers']).status_code == 404


def test_mixed_doctor_selection_is_atomic_for_clinician(client, admin_scope, admin_data):
    req = selection([admin_data['other_patient_id'], admin_data['patient_id']])
    doctor = admin_scope['doctor_a']['headers']
    assert client.post(BASE, headers=doctor, json=req).status_code == 403
    assert client.get(BASE, headers=doctor).get_json()['batches'] == []
    result = post_ok(client, BASE, admin_scope['admin']['headers'], req)
    assert [member['patient_id'] for member in result['members']] == [admin_data['patient_id'], admin_data['other_patient_id']]
    assert client.post(BASE, headers=admin_scope['admin']['headers'], json={**req, 'contents': ['raw']}).status_code == 409


def test_batch_requires_all_members_and_only_failed_children_reopen(client, admin_scope, admin_data):
    headers = admin_scope['admin']['headers']
    batch = post_ok(client, BASE, headers, selection([admin_data['patient_id'], admin_data['other_patient_id']]))
    path = f'{BASE}/{batch["batch_id"]}'
    one, two = batch['members']
    child = f'/v2/data-exports/{one["export_id"]}'
    page = post_ok(client, child + '/pages', headers,
                   dict(kind='patients', limit=1, max_bytes=4096, cursor=None, record_id=None))
    assert page['items'][0]['patient_id'] == one['patient_id']
    child_request = client.get(child, headers=headers).get_json()['request']
    assert client.post('/v2/data-exports', headers=headers, json=child_request).status_code == 409
    assert client.post(child + '/finish', headers=headers, json={'state':'ready'}).status_code == 409
    finish_member(client, batch, one, headers)
    assert client.post(child + '/download-grants', headers=headers, json={}).status_code == 409
    second = finish_member(client, batch, two, headers, 'synthetic_member_failure')
    assert second['members'][1]['error_code'] == 'synthetic_member_failure'
    assert client.post(path + '/finish', headers=headers, json={'attempt':1, 'state':'ready'}).status_code == 409
    assert post_ok(client, path + '/finish', headers, {'attempt':1, 'state':'failed'})['state'] == 'failed'
    restarted = post_ok(client, path + '/retry', headers, {'attempt':1})
    assert restarted['scope_hash'] == batch['scope_hash']
    assert restarted['members'] == [{**one, 'state':'ready'}, two]
    assert restarted['attempt'] == 2
    assert post_ok(client, path + '/retry', headers, {'attempt':1}) == restarted
    assert client.post(path + '/finish', headers=headers, json={'attempt':1, 'state':'failed'}).status_code == 409
    prior = client.post(f'{path}/members/{two["export_id"]}/finish', headers=headers,
                        json={'attempt':1, 'state':'ready', 'error_code':None})
    assert prior.status_code == 409
    finish_member(client, restarted, two, headers)
    assert post_ok(client, path + '/finish', headers, {'attempt':2, 'state':'ready'})['state'] == 'ready'


@pytest.mark.parametrize('mutation', ['profile', 'late_legacy_frame'])
def test_changed_batch_member_requires_fresh_scope_instead_of_retry(client, admin_scope, admin_data, db, mutation):
    headers = admin_scope['admin']['headers']
    patient_id = admin_data['patient_id']
    request = selection([patient_id, admin_data['other_patient_id']])
    batch = post_ok(client, BASE, headers, request)
    path = f'{BASE}/{batch["batch_id"]}'
    member = next(item for item in batch['members'] if item['patient_id'] == patient_id)
    child_path = f'/v2/data-exports/{member["export_id"]}'
    old = post_ok(client, child_path + '/validate', headers, {})['inventory']
    assert post_ok(client, child_path + '/validate', headers, {})['inventory'] == old

    if mutation == 'profile':
        db.session.get(Patient, patient_id).age = 88
    else:
        frame = db.session.get(DeviceRawData, admin_data['raw_ids'][0])
        fields = {column.key: getattr(frame, column.key) for column in DeviceRawData.__table__.columns
                  if column.key != 'id'}
        db.session.add(DeviceRawData(**fields))
    db.session.commit()

    changed = {'error': {'code': 'export_scope_changed'}}
    response = client.post(child_path + '/validate', headers=headers, json={})
    assert response.status_code == 409 and response.get_json() == changed
    member_path = f'{path}/members/{member["export_id"]}/finish'
    response = client.post(member_path, headers=headers, json={'attempt': 1, 'state': 'ready', 'error_code': None})
    assert response.status_code == 409 and response.get_json() == changed
    finish_member(client, batch, member, headers, 'export_scope_changed')
    failed = post_ok(client, path + '/finish', headers, {'attempt': 1, 'state': 'failed'})
    assert {item['patient_id']: item['error_code'] for item in failed['members']} == {
        patient_id: 'export_scope_changed', admin_data['other_patient_id']: 'batch_build_interrupted',
    }

    response = client.post(path + '/retry', headers=headers, json={'attempt': 1})
    assert response.status_code == 409 and response.get_json() == changed
    assert client.get(path, headers=headers).get_json() == failed
    assert post_ok(client, BASE, headers, request) == failed

    fresh = post_ok(client, BASE, headers, selection(request['patient_ids']))
    fresh_member = next(item for item in fresh['members'] if item['patient_id'] == patient_id)
    refreshed = client.get(f'/v2/data-exports/{fresh_member["export_id"]}', headers=headers).get_json()['inventory']
    if mutation == 'profile':
        assert old['profile_hash'] != refreshed['profile_hash'] and old['records'] == refreshed['records']
    else:
        assert old['profile_hash'] == refreshed['profile_hash'] and old['records'] != refreshed['records']
    for item in fresh['members']:
        finish_member(client, fresh, item, headers)
    fresh_path = f'{BASE}/{fresh["batch_id"]}'
    assert post_ok(client, fresh_path + '/finish', headers, {'attempt': 1, 'state': 'ready'})['state'] == 'ready'
    grant = post_ok(client, fresh_path + '/download-grants', headers, {})['grant']
    assert post_ok(client, fresh_path + '/redeem', {}, {'grant': grant})['patient_ids'] == sorted(request['patient_ids'])


def test_ready_member_can_rebuild_missing_local_artifact_under_same_retry_lease(client, admin_scope, admin_data):
    headers = admin_scope['doctor_a']['headers']
    batch = post_ok(client, BASE, headers, selection([admin_data['patient_id']]))
    member = batch['members'][0]
    path = f'{BASE}/{batch["batch_id"]}'
    finish_member(client, batch, member, headers)
    post_ok(client, path + '/finish', headers, {'attempt':1, 'state':'failed'})
    retry = post_ok(client, path + '/retry', headers, {'attempt':1})
    assert retry['members'][0]['state'] == 'ready'
    member_path = f'{path}/members/{member["export_id"]}/finish'
    reset = {'attempt':2, 'state':'building', 'error_code':None}
    restarted = post_ok(client, member_path, headers, reset)
    assert restarted['lease_until'] == retry['lease_until']
    assert restarted['members'] == [member]
    assert post_ok(client, member_path, headers, reset) == restarted
    finish_member(client, restarted, member, headers)
    assert post_ok(client, path + '/finish', headers, {'attempt':2, 'state':'ready'})['state'] == 'ready'


@pytest.mark.parametrize('mutation', ['demote', 'transfer', 'profile'])
def test_grant_revalidates_each_member_at_issue_and_redemption(client, admin_scope, admin_data, db, mutation):
    admin = admin_scope['admin']
    batch = post_ok(client, BASE, admin['headers'], selection([admin_data['patient_id'], admin_data['other_patient_id']]))
    path = f'{BASE}/{batch["batch_id"]}'
    for member in batch['members']:
        finish_member(client, batch, member, admin['headers'])
    post_ok(client, path + '/finish', admin['headers'], {'attempt':1, 'state':'ready'})
    token = post_ok(client, path + '/download-grants', admin['headers'], {})['grant']
    accepted = post_ok(client, path + '/redeem', {}, {'grant':token})
    assert accepted['patient_ids'] == [admin_data['patient_id'], admin_data['other_patient_id']]
    patient = db.session.get(Patient, admin_data['other_patient_id'])
    if mutation == 'demote':
        db.session.get(Clinician, admin['id']).role = 'clinician'
    elif mutation == 'transfer':
        patient.clinician_id = admin_scope['doctor_a']['id']
    else:
        patient.age = 88
    db.session.commit()
    rejected = 403 if mutation == 'demote' else 409
    assert client.post(path + '/redeem', json={'grant':token}).status_code == rejected
    assert client.post(path + '/download-grants', headers=admin['headers'], json={}).status_code == rejected


def test_expired_lease_reopens_but_expired_receipt_cannot_be_reused(client, admin_scope, admin_data, db):
    from services.data_export import ExportBatch, ExportInventory

    headers = admin_scope['doctor_a']['headers']
    req = selection([admin_data['patient_id']])
    batch = post_ok(client, BASE, headers, req)
    path = f'{BASE}/{batch["batch_id"]}'
    past = datetime.utcnow() - timedelta(seconds=1)
    row = db.session.get(ExportBatch, batch['batch_id'])
    row.lease_until = past
    member = batch['members'][0]
    db.session.get(ExportInventory, member['export_id']).lease_until = past
    db.session.commit()
    expired_lease = client.get(path, headers=headers).get_json()
    assert expired_lease['state'] == 'failed'
    assert expired_lease['members'][0]['error_code'] == 'export_timed_out'
    assert post_ok(client, path + '/retry', headers, {'attempt':1})['state'] == 'building'
    row.expires_at = past
    db.session.commit()
    receipt = post_ok(client, BASE, headers, req)
    assert receipt['state'] == 'expired'
    assert receipt['members'][0]['scope_hash'] == member['scope_hash']
    assert receipt['members'][0]['state'] == 'failed'
    assert receipt['members'][0]['error_code'] == 'export_expired'
    db.session.expire_all()
    assert db.session.get(ExportInventory, member['export_id']).inventory_json == '{}'
    assert client.post(path + '/retry', headers=headers, json={'attempt':2}).status_code == 410


def test_bound_batch_blocks_deletion_until_finish_then_revokes_whole_package(client, admin_scope, admin_data, db, monkeypatch):
    from types import SimpleNamespace

    from access import AccessError
    from services import data_management as deletion
    from services.data_export import ExportBatch, ExportBatchGrant, ExportInventory
    from tests.test_d01_bundle_closure import Agent

    admin = admin_scope['admin']
    headers = admin['headers']
    actor = SimpleNamespace(clinician_id=admin['id'])
    patient = admin_data['patient_id']
    scope = dict(kind='patient', patient_id=patient, record_id=None)
    batch = post_ok(client, BASE, headers, selection([patient, admin_data['other_patient_id']]))
    path = f'{BASE}/{batch["batch_id"]}'
    for member in batch['members']:
        finish_member(client, batch, member, headers)
    with pytest.raises(AccessError, match='export_in_progress'):
        deletion.preview_delete(actor, scope, 'synthetic', client=Agent())

    post_ok(client, path + '/finish', headers, dict(attempt=1, state='ready'))
    token = post_ok(client, path + '/download-grants', headers, {})['grant']
    preview = deletion.preview_delete(actor, scope, 'synthetic', client=Agent())
    operation = deletion.begin_delete(actor, dict(request_id=str(uuid4()), preview_id=preview['preview_id'],
                                   discard_pending=False, confirm_patient_id=patient), 'synthetic', client=Agent())
    assert operation['export_files'] == [dict(bundle_id=batch['batch_id'], patient_id=patient,
                                              scope_hash=batch['scope_hash'])]
    assert ExportBatchGrant.query.count() == 0
    assert client.post(path + '/redeem', json={'grant':token}).status_code == 403

    def purge(self, active, token):
        assert active['export_files'] == operation['export_files']
        return dict(schema_version=1, operation_id=active['operation_id'], scope_hash=active['scope_hash'],
                    completed=True, count=1)

    monkeypatch.setattr(deletion.WorkbenchBundleClient, 'purge', purge)
    complete = deletion.continue_delete(actor, operation['operation_id'], 'synthetic', client=Agent())
    assert complete['state'] == 'completed'
    assert db.session.get(ExportBatch, batch['batch_id']) is None
    assert all(db.session.get(ExportInventory, member['export_id']) is None for member in batch['members'])
    assert db.session.get(Patient, admin_data['other_patient_id']) is not None


def test_explicit_and_doctor_all_scopes_obey_patient_limit(client, admin_scope, db):
    doctor = admin_scope['doctor_a']
    selected = client.post(BASE, headers=doctor['headers'], json=selection(range(1, 66)))
    assert selected.get_json() == {'error': {'code': 'batch_patient_limit'}}
    assert selected.status_code == 413
    for index in range(65):
        db.session.add(Patient(clinician_id=doctor['id'], subject_id=f'#synthetic-bound-{index}'))
    db.session.commit()
    all_patients = client.post(BASE, headers=doctor['headers'], json=selection(doctor=doctor['id']))
    assert all_patients.get_json() == {'error': {'code': 'batch_patient_limit'}}
    assert all_patients.status_code == 413
