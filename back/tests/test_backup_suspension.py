"""Default-closed backup policy at the HTTP and deletion boundaries."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from access import AccessError
from api.data_export import data_export_bp
from services.data_export import ExportBatch, assert_no_export
from tests.test_batch_export import BASE as BATCHES, finish_member, post_ok, selection


SINGLES = '/v2/data-exports'
BACKUP_FLAG = 'SARCOGAIT_COMPLETE_BACKUP_ENABLED'
ALL_CONTENTS = ['profiles', 'raw', 'analysis', 'agent']


@pytest.fixture(autouse=True)
def export_routes(app):
    app.register_blueprint(data_export_bp)


def assert_disabled(response):
    assert response.status_code == 403
    assert response.get_json() == {'error': {'code': 'complete_backup_disabled'}}


def single_request(patient_id, mode):
    return dict(schema_version=1, request_id=str(uuid4()), scope='patient', record_ids=[],
                patient_id=patient_id, mode=mode, contents=ALL_CONTENTS if mode == 'backup' else ['profiles'])


def test_single_backup_pause_blocks_read_finish_and_preexisting_download(client, admin_scope, admin_data, monkeypatch):
    headers = admin_scope['admin']['headers']
    patient_id = admin_data['patient_id']
    monkeypatch.setenv(BACKUP_FLAG, 'true')
    backup = single_request(patient_id, 'backup')
    ready = f'{SINGLES}/{post_ok(client, SINGLES, headers, backup)["export_id"]}'
    post_ok(client, ready + '/finish', headers, {'state': 'ready'})
    old_grant = post_ok(client, ready + '/download-grants', headers, {})['grant']
    assert post_ok(client, ready + '/redeem', {}, {'grant': old_grant})['patient_id'] == patient_id
    building = post_ok(client, SINGLES, headers, single_request(patient_id, 'backup'))
    pending = f'{SINGLES}/{building["export_id"]}'

    monkeypatch.delenv(BACKUP_FLAG)
    assert_disabled(client.post(SINGLES, headers=headers, json=single_request(patient_id, 'backup')))
    assert_disabled(client.post(SINGLES, headers=headers, json=backup))
    assert_disabled(client.get(ready, headers=headers))
    assert_disabled(client.post(pending + '/validate', headers=headers, json={}))
    page = dict(kind='patients', cursor=None, limit=1, max_bytes=4096, record_id=None)
    assert_disabled(client.post(pending + '/pages', headers=headers, json=page))
    assert_disabled(client.post(pending + '/finish', headers=headers, json={'state': 'ready'}))
    assert_disabled(client.post(ready + '/download-grants', headers=headers, json={}))
    assert_disabled(client.post(ready + '/redeem', json={'grant': old_grant}))
    assert post_ok(client, pending + '/finish', headers, {'state': 'failed'})['state'] == 'failed'

    regular = post_ok(client, SINGLES, headers, single_request(patient_id, 'export'))
    export = f'{SINGLES}/{regular["export_id"]}'
    assert post_ok(client, export + '/pages', headers, page)['items'][0]['patient_id'] == patient_id
    post_ok(client, export + '/finish', headers, {'state': 'ready'})
    grant = post_ok(client, export + '/download-grants', headers, {})['grant']
    assert post_ok(client, export + '/redeem', {}, {'grant': grant})['patient_id'] == patient_id


def test_batch_backup_pause_filters_list_before_paging_and_blocks_retries_and_grants(
    client, admin_scope, admin_data, monkeypatch,
):
    headers = admin_scope['admin']['headers']
    patient_id = admin_data['patient_id']
    first_export = post_ok(client, BATCHES, headers, selection([patient_id]))
    monkeypatch.setenv(BACKUP_FLAG, 'true')

    def backup_request():
        return {**selection([patient_id]), 'mode': 'backup', 'contents': ALL_CONTENTS}

    backup = backup_request()
    ready = post_ok(client, BATCHES, headers, backup)
    ready_url = f'{BATCHES}/{ready["batch_id"]}'
    finish_member(client, ready, ready['members'][0], headers)
    post_ok(client, ready_url + '/finish', headers, {'attempt': 1, 'state': 'ready'})
    grant = post_ok(client, ready_url + '/download-grants', headers, {})['grant']
    assert post_ok(client, ready_url + '/redeem', {}, {'grant': grant})['patient_ids'] == [patient_id]

    pending = post_ok(client, BATCHES, headers, backup_request())
    pending_url = f'{BATCHES}/{pending["batch_id"]}'
    member = pending['members'][0]
    member_url = f'{pending_url}/members/{member["export_id"]}/finish'
    last_export = post_ok(client, BATCHES, headers, selection([patient_id]))

    monkeypatch.delenv(BACKUP_FLAG)
    assert_disabled(client.post(BATCHES, headers=headers, json=backup_request()))
    assert_disabled(client.post(BATCHES, headers=headers, json=backup))
    assert_disabled(client.get(ready_url, headers=headers))
    assert_disabled(client.get(pending_url, headers=headers))
    assert_disabled(client.get(f'{SINGLES}/{member["export_id"]}', headers=headers))
    assert_disabled(client.post(member_url, headers=headers, json={'attempt': 1, 'state': 'ready', 'error_code': None}))
    assert_disabled(client.post(pending_url + '/finish', headers=headers, json={'attempt': 1, 'state': 'ready'}))
    assert_disabled(client.post(ready_url + '/download-grants', headers=headers, json={}))
    assert_disabled(client.post(ready_url + '/redeem', json={'grant': grant}))
    assert finish_member(client, pending, member, headers, 'complete_backup_disabled')['members'][0]['state'] == 'failed'
    assert post_ok(client, pending_url + '/finish', headers, {'attempt': 1, 'state': 'failed'})['state'] == 'failed'
    assert_disabled(client.post(pending_url + '/retry', headers=headers, json={'attempt': 1}))

    first_page = client.get(BATCHES + '?limit=1', headers=headers).get_json()
    assert first_page['batches'] == [last_export] and first_page['next_offset'] == 1
    second_page = client.get(BATCHES + '?limit=1&offset=1', headers=headers).get_json()
    assert second_page['batches'] == [first_export] and second_page['next_offset'] is None


def test_paused_backup_keeps_active_deletion_fences_until_cleanup_or_expiry(
    client, admin_scope, admin_data, db, monkeypatch,
):
    headers = admin_scope['admin']['headers']
    patient_id = admin_data['patient_id']
    monkeypatch.setenv(BACKUP_FLAG, 'true')
    single = post_ok(client, SINGLES, headers, single_request(patient_id, 'backup'))

    monkeypatch.setenv(BACKUP_FLAG, 'false')
    with pytest.raises(AccessError, match='export_in_progress'):
        assert_no_export(db.session, patient_id)
    post_ok(client, f'{SINGLES}/{single["export_id"]}/finish', headers, {'state': 'failed'})
    assert_no_export(db.session, patient_id)

    monkeypatch.setenv(BACKUP_FLAG, 'true')
    batch = post_ok(client, BATCHES, headers, {**selection([patient_id]), 'mode': 'backup', 'contents': ALL_CONTENTS})
    monkeypatch.setenv(BACKUP_FLAG, 'false')
    with pytest.raises(AccessError, match='export_in_progress'):
        assert_no_export(db.session, patient_id)
    finish_member(client, batch, batch['members'][0], headers, 'complete_backup_disabled')
    with pytest.raises(AccessError, match='export_in_progress'):
        assert_no_export(db.session, patient_id)
    row = db.session.get(ExportBatch, batch['batch_id'])
    row.lease_until = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
    db.session.commit()
    assert_no_export(db.session, patient_id)
