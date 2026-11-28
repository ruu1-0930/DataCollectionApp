"""Durable, actor-bound batches over the patient export inventory protocol."""
from datetime import datetime, timedelta, timezone
import json
import re
import secrets
from uuid import uuid4

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

from access import AccessError, load_account_context, require_patient_scope
from models.models import Clinician, Patient
from services import data_export as single
from services.collection_ingest import exact, identifier, write_transaction
from services.collection_records import _when
from services.data_export import ExportBatch, ExportBatchGrant, ExportBatchMember, ExportGrant, ExportInventory
from services.export_policy import require_export_mode, restrict_to_enabled_modes

MAX_PATIENTS = 64
MAX_INVENTORY_BYTES = 16 * 1024 * 1024
LEASE = timedelta(minutes=10)
RETENTION = timedelta(hours=24)
DOWNLOAD_TTL = timedelta(minutes=5)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _positive_id(value):
    return type(value) is int and 1 <= value <= 2**31 - 1


def _selection(value):
    exact(value, ('schema_version', 'request_id', 'scope', 'patient_ids', 'clinician_id', 'mode', 'contents'))
    identifier(value['request_id'])
    patient_ids = value['patient_ids']
    if type(value['schema_version']) is not int or value['schema_version'] != 1 or not isinstance(patient_ids, list):
        raise AccessError(400, 'invalid_request')
    if len(patient_ids) > MAX_PATIENTS:
        raise AccessError(413, 'batch_patient_limit')
    if value['scope'] == 'selected_patients':
        if (not patient_ids or not all(map(_positive_id, patient_ids))
                or len(set(patient_ids)) != len(patient_ids) or value['clinician_id'] is not None):
            raise AccessError(400, 'invalid_request')
    elif value['scope'] == 'doctor_all':
        if patient_ids or not _positive_id(value['clinician_id']):
            raise AccessError(400, 'invalid_request')
    else:
        raise AccessError(400, 'invalid_request')
    if not single._request_schema().is_valid(_child_request(value, value['request_id'], 1)):
        raise AccessError(400, 'invalid_request')


def _child_request(selection, key, patient_id):
    return dict(schema_version=1, request_id=key, patient_id=patient_id, scope='patient', record_ids=[],
                mode=selection['mode'], contents=selection['contents'])


def _patient_ids(session, actor, selection):
    if selection['scope'] == 'selected_patients':
        return sorted(selection['patient_ids'])
    doctor = selection['clinician_id']
    require_patient_scope(actor, owner_id=doctor, capability='data.manage')
    if session.get(Clinician, doctor) is None:
        raise AccessError(404, 'clinician_not_found')
    patients = [pid for (pid,) in session.query(Patient.id).filter_by(clinician_id=doctor)
                .order_by(Patient.id).limit(MAX_PATIENTS + 1)]
    if len(patients) > MAX_PATIENTS:
        raise AccessError(413, 'batch_patient_limit')
    if not patients:
        raise AccessError(409, 'batch_empty')
    return patients


def _lock_patients(session, actor_id, patient_ids):
    patients = (session.query(Patient).filter(Patient.id.in_(patient_ids))
                .order_by(Patient.id).with_for_update().all())
    if len(patients) != len(patient_ids):
        raise AccessError(404, 'patient_not_found')
    actor = load_account_context(actor_id, session=session)
    return {patient.id: single._patient_scope(session, actor, patient) for patient in patients}


def _members(session, key):
    return session.query(ExportBatchMember).filter_by(batch_id=key).order_by(ExportBatchMember.patient_id)


def _batch_dto(row, members, now):
    expired = row.expires_at <= now
    interrupted = row.state == 'building' and row.lease_until <= now
    state = 'expired' if expired else 'failed' if interrupted else row.state
    children = []
    for member, child_state, child_hash in members:
        error = member.error_code
        if expired and child_state != 'ready':
            child_state, error = 'failed', 'export_expired'
        elif interrupted and child_state == 'building':
            child_state, error = 'failed', 'export_timed_out'
        children.append(dict(patient_id=member.patient_id, export_id=member.export_id, scope_hash=child_hash,
                             record_count=member.record_count, state=child_state, error_code=error))
    return dict(schema_version=1, batch_id=row.id, scope_hash=row.scope_hash, request=json.loads(row.request_json),
                created_at=_when(row.created_at), expires_at=_when(row.expires_at), lease_until=_when(row.lease_until),
                state=state, attempt=row.attempt, members=children)


def _child_summaries(session, keys):
    return (session.query(ExportBatchMember, ExportInventory.state, ExportInventory.scope_hash)
            .join(ExportInventory, ExportInventory.id == ExportBatchMember.export_id)
            .filter(ExportBatchMember.batch_id.in_(keys)).order_by(ExportBatchMember.patient_id))


def _receipt(session, row, now):
    return _batch_dto(row, _child_summaries(session, [row.id]), now)


def _authorized(session, actor_id, key, *, allow_backup_cleanup=False):
    identifier(key)
    row = session.get(ExportBatch, key)
    if row is None or row.actor_id != actor_id or row.state == 'revoked':
        raise AccessError(404, 'export_not_found')
    members = _members(session, key).all()
    if not members:
        raise AccessError(404, 'export_not_found')
    patients = _lock_patients(session, actor_id, [member.patient_id for member in members])
    row = session.query(ExportBatch).populate_existing().filter_by(id=key).with_for_update().one_or_none()
    if row is None or row.state == 'revoked':
        raise AccessError(404, 'export_not_found')
    if any(patients[member.patient_id][0].clinician_id != member.owner_id for member in members):
        raise AccessError(409, 'export_scope_changed')
    members = _members(session, key).populate_existing().all()
    if not allow_backup_cleanup:
        require_export_mode(json.loads(row.request_json)['mode'])
    return row, members, patients


def _existing(session, actor_id, row, selection):
    if row.actor_id != actor_id or json.loads(row.request_json) != selection:
        raise AccessError(409, 'request_conflict')
    row, _, _ = _authorized(session, actor_id, row.id)
    return _receipt(session, row, _now())


def _compact_expired():
    with write_transaction() as session:
        now = _now()
        expired = (session.query(ExportBatch).filter(ExportBatch.state.in_(('building', 'ready', 'failed')),
                   ExportBatch.expires_at <= now).order_by(ExportBatch.expires_at).limit(8)
                   .with_for_update(skip_locked=True).all())
        if not expired:
            return
        keys = [row.id for row in expired]
        children = session.query(ExportBatchMember.export_id).filter(ExportBatchMember.batch_id.in_(keys))
        session.query(ExportInventory).filter(ExportInventory.id.in_(children)).update(
            {ExportInventory.inventory_json: '{}'}, synchronize_session=False)
        for row in expired:
            # Preserve the receipt identity and delete binding after dropping source metadata.
            row.state = 'expired'


def create(actor, selection):
    _selection(selection)
    require_export_mode(selection['mode'])
    _compact_expired()
    key = selection['request_id']
    try:
        with write_transaction() as session:
            existing = session.get(ExportBatch, key)
            if existing is not None:
                return _existing(session, actor.clinician_id, existing, selection)
            if session.get(ExportInventory, key) is not None:
                raise AccessError(409, 'request_conflict')
            current = load_account_context(actor.clinician_id, session=session)
            patient_ids = _patient_ids(session, current, selection)
            now = _now()
            row = ExportBatch(id=key, actor_id=current.clinician_id, request_json=single.encoded(selection).decode(),
                scope_hash='', state='building', attempt=1, created_at=now, lease_until=now, expires_at=now)
            # Reserve the ID before inspecting data so duplicate submissions wait without any patient locks.
            session.add(row)
            session.flush()
            patients = _lock_patients(session, current.clinician_id, patient_ids)
            if selection['scope'] == 'doctor_all' and any(patient.clinician_id != selection['clinician_id']
                                                          for patient, _ in patients.values()):
                raise AccessError(409, 'export_scope_changed')
            children, bindings, size = [], [], 0
            for patient, owner in patients.values():
                request = _child_request(selection, str(uuid4()), patient.id)
                inventory = single._freeze_inventory(session, patient, owner, request)
                child = single._inventory_row(current.clinician_id, patient, request, inventory, now)
                size += len(child.inventory_json.encode())
                if size > MAX_INVENTORY_BYTES:
                    raise AccessError(413, 'batch_inventory_limit')
                member = ExportBatchMember(export_id=child.id, batch_id=key, patient_id=patient.id,
                    owner_id=patient.clinician_id, record_count=len(inventory['records']))
                children.append((member, child))
                bindings.append([patient.id, patient.clinician_id, child.id, child.scope_hash])
            now = _now()
            row.scope_hash = single.digest([selection, bindings])
            row.created_at, row.lease_until, row.expires_at = now, now + LEASE, now + RETENTION
            for _, child in children:
                child.created_at, child.lease_until, child.expires_at = now, row.lease_until, row.expires_at
                session.add(child)
            session.flush()
            session.add_all(member for member, _ in children)
            session.flush()
            return _receipt(session, row, now)
    except IntegrityError:
        # Concurrent submissions can race on the request ID before either sees a receipt.
        with write_transaction() as session:
            row = session.get(ExportBatch, key)
            if row is None:
                raise
            return _existing(session, actor.clinician_id, row, selection)


def status(actor, key):
    with write_transaction() as session:
        row, _, _ = _authorized(session, actor.clinician_id, key)
        return _receipt(session, row, _now())


def list_batches(actor, limit, offset):
    with write_transaction() as session:
        current = load_account_context(actor.clinician_id, session=session)
        unavailable = (session.query(ExportBatchMember.batch_id)
                       .outerjoin(Patient, Patient.id == ExportBatchMember.patient_id)
                       .filter(or_(Patient.id.is_(None), Patient.clinician_id != ExportBatchMember.owner_id)))
        if current.role != 'admin':
            unavailable = unavailable.union(session.query(ExportBatchMember.batch_id)
                                            .filter(ExportBatchMember.owner_id != current.clinician_id))
        query = session.query(ExportBatch).filter(ExportBatch.actor_id == current.clinician_id,
                ExportBatch.state != 'revoked', ~ExportBatch.id.in_(unavailable.statement))
        rows = (restrict_to_enabled_modes(query, ExportBatch.request_json)
                .order_by(ExportBatch.created_at.desc(), ExportBatch.id.desc())
                .offset(offset).limit(limit + 1).all())
        selected = rows[:limit]
        summaries = {row.id: [] for row in selected}
        for info in _child_summaries(session, list(summaries)):
            summaries[info[0].batch_id].append(info)
        now = _now()
        return dict(schema_version=1, batches=[_batch_dto(row, summaries[row.id], now)
                                               for row in selected if summaries[row.id]],
                    next_offset=offset + limit if len(rows) > limit else None)


def _live(row, now):
    if row.expires_at <= now:
        raise AccessError(410, 'export_expired')


def _attempt(value):
    if not _positive_id(value):
        raise AccessError(400, 'invalid_request')


def _current_member(session, member, patients):
    child = session.get(ExportInventory, member.export_id)
    if child is None:
        raise AccessError(409, 'export_scope_changed')
    single._current(session, child, *patients[member.patient_id])
    return child


def _require_all_ready(session, members, patients):
    if any(state != 'ready' for _, state, _ in _child_summaries(session, [members[0].batch_id])):
        raise AccessError(409, 'batch_members_incomplete')
    for member in members:
        _current_member(session, member, patients)


def finish_member(actor, key, export_id, attempt, state, error_code):
    identifier(export_id)
    _attempt(attempt)
    if ((state in ('ready', 'building') and error_code is not None)
            or (state == 'failed' and (not isinstance(error_code, str) or not re.fullmatch('[a-z0-9_]{1,64}', error_code)))
            or state not in ('ready', 'failed', 'building')):
        raise AccessError(400, 'invalid_request')
    with write_transaction() as session:
        row, members, patients = _authorized(session, actor.clinician_id, key, allow_backup_cleanup=state == 'failed')
        now = _now()
        _live(row, now)
        member = next((member for member in members if member.export_id == export_id), None)
        if member is None:
            raise AccessError(404, 'export_not_found')
        if row.attempt != attempt or row.state != 'building' or row.lease_until <= now:
            raise AccessError(409, 'export_inactive')
        child = session.get(ExportInventory, export_id)
        if state == 'building':
            if child.state not in ('ready', 'building'):
                raise AccessError(409, 'export_inactive')
            _current_member(session, member, patients)
            child.state, child.lease_until = 'building', row.lease_until
            return _receipt(session, row, now)
        if child.state == state and member.error_code != error_code:
            raise AccessError(409, 'request_conflict')
        single._finish(session, child, *patients[member.patient_id], state)
        member.error_code = error_code
        return _receipt(session, row, now)


def finish(actor, key, attempt, state):
    _attempt(attempt)
    if state not in ('ready', 'failed'):
        raise AccessError(400, 'invalid_request')
    with write_transaction() as session:
        row, members, patients = _authorized(session, actor.clinician_id, key, allow_backup_cleanup=state == 'failed')
        now = _now()
        _live(row, now)
        if row.attempt != attempt or row.state not in ('building', state):
            raise AccessError(409, 'export_inactive')
        if state == 'ready':
            if row.state == 'building' and row.lease_until <= now:
                raise AccessError(409, 'export_timed_out')
            _require_all_ready(session, members, patients)
            if row.state == 'building' and row.lease_until <= _now():
                raise AccessError(409, 'export_timed_out')
        else:
            for member in members:
                child = session.get(ExportInventory, member.export_id)
                if child.state == 'building':
                    child.state = 'failed'
                    member.error_code = 'export_timed_out' if row.lease_until <= now else 'batch_build_interrupted'
        row.state = state
        return _receipt(session, row, now)


def retry(actor, key, attempt):
    _attempt(attempt)
    with write_transaction() as session:
        row, members, patients = _authorized(session, actor.clinician_id, key)
        now = _now()
        _live(row, now)
        building = row.state == 'building' and row.lease_until > now
        if building and row.attempt == attempt + 1:
            return _receipt(session, row, now)
        if row.attempt != attempt or row.state == 'ready' or building:
            raise AccessError(409, 'export_inactive')
        children = [(member, _current_member(session, member, patients)) for member in members]
        now = _now()
        _live(row, now)
        row.state, row.attempt = 'building', row.attempt + 1
        row.lease_until = min(row.expires_at, now + LEASE)
        for member, child in children:
            if child.state != 'ready':
                child.state, child.lease_until = 'building', row.lease_until
                member.error_code = None
        return _receipt(session, row, now)


def issue_grant(actor, key):
    with write_transaction() as session:
        row, members, patients = _authorized(session, actor.clinician_id, key)
        _live(row, _now())
        if row.state != 'ready':
            raise AccessError(409, 'export_not_ready')
        _require_all_ready(session, members, patients)
        now = _now()
        _live(row, now)
        expires = min(row.expires_at, now + DOWNLOAD_TTL)
        grant = secrets.token_urlsafe(32)
        session.query(ExportBatchGrant).filter(ExportBatchGrant.expires_at <= now).delete(synchronize_session=False)
        session.add(ExportBatchGrant(batch_id=row.id, token_hash=single.grant_hash(grant), expires_at=expires))
        return dict(schema_version=1, bundle_id=key, grant=grant, expires_at=_when(expires))


def redeem(key, token):
    identifier(key)
    token_hash = single.grant_hash(token)
    with write_transaction() as session:
        grant = session.get(ExportBatchGrant, token_hash)
        row = session.get(ExportBatch, key)
        now = _now()
        if (row is None or grant is None or grant.batch_id != key or grant.expires_at <= now
                or row.expires_at <= now):
            raise AccessError(403, 'invalid_download_grant')
        row, members, patients = _authorized(session, row.actor_id, key)
        if row.state != 'ready':
            raise AccessError(409, 'export_not_ready')
        _require_all_ready(session, members, patients)
        if grant.expires_at <= _now() or row.expires_at <= _now():
            raise AccessError(403, 'invalid_download_grant')
        return dict(schema_version=1, bundle_id=key, scope_hash=row.scope_hash, patient_ids=sorted(patients))


def purge_bindings(session, patient_id):
    rows = (session.query(ExportBatch.id, ExportBatch.scope_hash).join(ExportBatchMember)
            .filter(ExportBatchMember.patient_id == patient_id))
    return [dict(bundle_id=key, patient_id=patient_id, scope_hash=scope_hash) for key, scope_hash in rows]


def _lock_batches(session, bundle_ids):
    return (session.query(ExportBatch).filter(ExportBatch.id.in_(bundle_ids)).order_by(ExportBatch.id)
            .with_for_update().all())


def revoke_grants(session, bundle_ids):
    # The deletion caller already owns the patient lock. Batch transitions use the same order.
    for row in _lock_batches(session, bundle_ids):
        row.state = 'revoked'
    session.query(ExportBatchGrant).filter(ExportBatchGrant.batch_id.in_(bundle_ids)).delete(synchronize_session=False)
    session.query(ExportGrant).filter(ExportGrant.export_id.in_(bundle_ids)).delete(synchronize_session=False)


def purge_rows(session, bundle_ids):
    _lock_batches(session, bundle_ids)
    children = [child for (child,) in session.query(ExportBatchMember.export_id)
                .filter(ExportBatchMember.batch_id.in_(bundle_ids))]
    session.query(ExportBatchGrant).filter(ExportBatchGrant.batch_id.in_(bundle_ids)).delete(synchronize_session=False)
    session.query(ExportBatchMember).filter(ExportBatchMember.batch_id.in_(bundle_ids)).delete(synchronize_session=False)
    session.query(ExportBatch).filter(ExportBatch.id.in_(bundle_ids)).delete(synchronize_session=False)
    inventory_ids = [*bundle_ids, *children]
    session.query(ExportGrant).filter(ExportGrant.export_id.in_(inventory_ids)).delete(synchronize_session=False)
    session.query(ExportInventory).filter(ExportInventory.id.in_(inventory_ids)).delete(synchronize_session=False)
