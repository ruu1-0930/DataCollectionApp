"""Append-only clinician annotations scoped to one patient or collection."""

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import and_, or_
from sqlalchemy.dialects.mysql import DATETIME

from access import load_account_context, require_patient_scope
from config import db
from models.models import Patient
from services.collection_ingest import CollectionError, time_string, write_transaction
from services.collection_records import _read_scope, _source
from services.data_management_scope import assert_clinical_scope


class WorkbenchAnnotation(db.Model):
    __tablename__ = 'workbench_annotation'
    id = db.Column(db.String(36), primary_key=True)
    patient_id = db.Column(db.Integer, db.ForeignKey('patients.id', ondelete='CASCADE'), nullable=False)
    record_id = db.Column(db.String(80))
    author_id = db.Column(db.Integer, nullable=False)
    kind = db.Column(db.Enum('note', 'feedback'), nullable=False)
    content = db.Column(db.String(1000), nullable=False)
    created_at = db.Column(db.DateTime().with_variant(DATETIME(fsp=6), 'mysql'), nullable=False)
    __table_args__ = (db.Index('ix_workbench_annotation_scope', 'patient_id', 'record_id', 'created_at', 'id'),)


def _identifier(value):
    try:
        if not isinstance(value, str) or str(UUID(value, version=4)) != value:
            raise ValueError
    except ValueError:
        raise CollectionError() from None
    return value


def _query(session, patient_id, record_id):
    return session.query(WorkbenchAnnotation).filter_by(patient_id=patient_id, record_id=record_id)


def _record_scope(session, patient, owner_id, record_id):
    if record_id is not None:
        _source(session, patient.id, owner_id, record_id)


def _dto(row):
    return dict(id=row.id, patient_id=row.patient_id, record_id=row.record_id, author_id=row.author_id,
                kind=row.kind, content=row.content, created_at=time_string(row.created_at))


def list_annotations(actor, patient_id, record_id, before=None):
    if before is not None:
        _identifier(before)
    with _read_scope(actor, patient_id) as (session, patient, owner_id):
        _record_scope(session, patient, owner_id, record_id)
        query = _query(session, patient_id, record_id)
        if before is not None:
            anchor = query.filter_by(id=before).one_or_none()
            if anchor is None:
                raise CollectionError(404)
            query = query.filter(or_(WorkbenchAnnotation.created_at < anchor.created_at,
                                     and_(WorkbenchAnnotation.created_at == anchor.created_at,
                                          WorkbenchAnnotation.id < anchor.id)))
        rows = query.order_by(WorkbenchAnnotation.created_at.desc(), WorkbenchAnnotation.id.desc()).limit(51).all()
        return dict(items=[_dto(row) for row in rows[:50]], next_before=rows[49].id if len(rows) > 50 else None)


def add_annotation(actor, patient_id, record_id, payload):
    if not isinstance(payload, dict) or set(payload) != {'id', 'kind', 'content'}:
        raise CollectionError()
    key = _identifier(payload['id'])
    kind, content = payload['kind'], payload['content']
    if (not isinstance(kind, str) or kind not in ('note', 'feedback') or (record_id is None and kind != 'note')
            or not isinstance(content, str) or not 1 <= len(content.strip()) <= 1000
            or any((ord(char) < 32 and char not in '\n\r\t') or 0xD800 <= ord(char) <= 0xDFFF for char in content)):
        raise CollectionError()
    content = content.strip()
    with write_transaction() as session:
        account = load_account_context(actor.clinician_id, session=session)
        patient = session.query(Patient).filter_by(id=patient_id).with_for_update().one_or_none()
        if patient is None:
            raise CollectionError(404)
        require_patient_scope(account, owner_id=patient.clinician_id, capability='data.manage')
        assert_clinical_scope(session, patient_id)
        _record_scope(session, patient, None if account.role == 'admin' else account.clinician_id, record_id)
        row = session.get(WorkbenchAnnotation, key)
        if row is not None:
            if (row.patient_id, row.record_id, row.author_id, row.kind, row.content) != (
                    patient_id, record_id, account.clinician_id, kind, content):
                raise CollectionError(409)
            return _dto(row)
        row = WorkbenchAnnotation(id=key, patient_id=patient_id, record_id=record_id, author_id=account.clinician_id,
                                  kind=kind, content=content, created_at=datetime.now(timezone.utc).replace(tzinfo=None))
        session.add(row)
        session.flush()
        return _dto(row)


def purge_annotations(session, patient_id, record_id=None):
    query = session.query(WorkbenchAnnotation).filter_by(patient_id=patient_id)
    if record_id is not None:
        query = query.filter_by(record_id=record_id)
    query.delete(synchronize_session=False)
