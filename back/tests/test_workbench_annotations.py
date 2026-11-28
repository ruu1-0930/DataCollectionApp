from uuid import uuid4

from services.collection_ingest import write_transaction
from services.workbench_annotations import purge_annotations
from tests.test_collection_ingest import capture, create
from tests.test_collection_records import other_capture


def test_annotation_scope_edit_retry_and_purge(client, capture, admin_scope):
    create(client, capture)
    second = other_capture(capture, 5000)
    create(client, second)
    base = f"/v2/patients/{capture['patient_id']}"
    patient = base + '/annotations'
    record = base + f"/collections/{capture['capture_id']}/annotations"
    other = base + f"/collections/{second['capture_id']}/annotations"
    owner = capture['headers']
    admin = admin_scope['admin']['headers']
    unrelated = admin_scope['doctor_a']['headers']

    def post(path, headers, kind='note', content='  测试备注  ', key=None):
        return client.post(path, headers=headers, json={'id': key or str(uuid4()), 'kind': kind, 'content': content})

    key = str(uuid4())
    first = post(record, owner, 'feedback', key=key)
    assert first.status_code == 200
    assert post(record, owner, 'feedback', key=key).json == first.json
    assert post(record, owner, 'feedback', '不同文字', key=key).status_code == 409
    assert post(patient, owner, 'feedback').status_code == 400
    assert post(patient, owner, content='  ').status_code == 400
    assert post(patient, admin).status_code == 200
    assert post(patient, unrelated).status_code == 403
    assert client.get(record, headers=unrelated).status_code == 403
    assert client.get(record, headers=admin).json['data']['items'][0]['content'] == '测试备注'
    assert client.get(other, headers=owner).json['data']['items'] == []
    assert post(other, owner).status_code == 200
    with write_transaction() as session:
        purge_annotations(session, capture['patient_id'], capture['capture_id'])
    assert client.get(record, headers=owner).json['data']['items'] == []
    assert len(client.get(other, headers=owner).json['data']['items']) == 1
    assert len(client.get(patient, headers=owner).json['data']['items']) == 1
