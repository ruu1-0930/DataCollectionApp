from config import db
import datetime
from sqlalchemy import DDL, event
from sqlalchemy.dialects import mysql


class Clinician(db.Model):
    __tablename__ = 'clinicians'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    hospital = db.Column(db.String(100), nullable=False)
    dept = db.Column(db.String(100), nullable=False)
    name = db.Column(db.String(50), nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    passcode_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.Enum('clinician', 'admin', name='clinician_role',
                             create_constraint=True, validate_strings=True),
                     nullable=False, default='clinician', server_default='clinician')
    created_at = db.Column(db.DateTime, default=datetime.datetime.utcnow)

    __table_args__ = (
        db.UniqueConstraint('hospital', 'phone', name='uq_clinician_hospital_phone'),
    )


class Device(db.Model):
    __tablename__ = 'devices'
    __table_args__ = (
        db.UniqueConstraint('clinician_id', 'device_code', name='uq_devices_clinician_code'),
    )
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    device_code = db.Column(db.String(50), nullable=False)
    device_name = db.Column(db.String(100))
    is_enabled = db.Column(db.Boolean, default=True)
    clinician_id = db.Column(db.Integer, db.ForeignKey('clinicians.id'), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.datetime.utcnow)

    clinician = db.relationship('Clinician', backref='devices')


class Patient(db.Model):
    __tablename__ = 'patients'
    __table_args__ = {'sqlite_autoincrement': True}
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    clinician_id = db.Column(db.Integer, db.ForeignKey('clinicians.id'), nullable=False, index=True)
    subject_id = db.Column(db.String(20), unique=True, nullable=False)
    gender = db.Column(db.String(10))
    age = db.Column(db.Integer)
    height_cm = db.Column(db.Float().with_variant(mysql.DOUBLE(asdecimal=False), 'mysql'))
    weight_kg = db.Column(db.Float().with_variant(mysql.DOUBLE(asdecimal=False), 'mysql'))
    shoe_size_eu = db.Column(db.Float().with_variant(mysql.DOUBLE(asdecimal=False), 'mysql'))
    created_at = db.Column(db.DateTime, default=datetime.datetime.utcnow)
    last_collected_at = db.Column(db.DateTime)

    clinician = db.relationship('Clinician', backref='patients')


class PatientPII(db.Model):
    __tablename__ = 'patient_pii'
    patient_id = db.Column(db.Integer, db.ForeignKey('patients.id'), primary_key=True)
    name = db.Column(db.String(50), nullable=False)
    phone = db.Column(db.String(20), nullable=True)
    email = db.Column(db.String(100))
    address = db.Column(db.String(255))

    patient = db.relationship('Patient', backref=db.backref('pii', uselist=False))


class DeviceRawData(db.Model):
    __tablename__ = 'device_raw_data'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    device_id = db.Column(db.Integer, db.ForeignKey('devices.id'), nullable=False, index=True)
    patient_id = db.Column(db.Integer, db.ForeignKey('patients.id'), nullable=False)
    clinician_id = db.Column(db.Integer, db.ForeignKey('clinicians.id'), nullable=False, index=True)
    # 一行 = 一只脚的一帧，与硬件原始导出（每行带 L/R 标记）一致
    foot = db.Column(db.String(1), nullable=False)  # 'L' / 'R'
    # 压力 1-9（原始导出 C-K 列）
    p1 = db.Column(db.Float, nullable=False)
    p2 = db.Column(db.Float, nullable=False)
    p3 = db.Column(db.Float, nullable=False)
    p4 = db.Column(db.Float, nullable=False)
    p5 = db.Column(db.Float, nullable=False)
    p6 = db.Column(db.Float, nullable=False)
    p7 = db.Column(db.Float, nullable=False)
    p8 = db.Column(db.Float, nullable=False)
    p9 = db.Column(db.Float, nullable=False)
    # 加速度/IMU 10-15（原始导出 L-Q 列）
    ax = db.Column(db.Float, nullable=False)
    ay = db.Column(db.Float, nullable=False)
    az = db.Column(db.Float, nullable=False)
    gx = db.Column(db.Float, nullable=False)
    gy = db.Column(db.Float, nullable=False)
    gz = db.Column(db.Float, nullable=False)
    # 步态 16-19（原始导出 R-U 列）
    step_length = db.Column(db.Float, nullable=False)
    walking_speed = db.Column(db.Float, nullable=False)
    single_support_time = db.Column(db.Float, nullable=False)
    double_support_time = db.Column(db.Float, nullable=False)
    # collected_at = 服务器接收/入库时刻（BLE 帧不含设备时间戳，故非设备 Col A 采样时刻）；
    # 同一帧拆出的 L/R 两行共享该时刻用于配对。uploaded_at 同为落库时刻。
    collected_at = db.Column(db.DateTime, default=datetime.datetime.utcnow)
    uploaded_at = db.Column(db.DateTime, default=datetime.datetime.utcnow)

    # 复合索引支撑按患者历史的时间范围分页查询，与 SQL idx_raw_patient_collected 一致
    __table_args__ = (
        db.Index('idx_raw_patient_collected', 'patient_id', 'collected_at'),
    )

    device = db.relationship('Device', backref='raw_data')
    patient = db.relationship('Patient', backref='raw_data')


class DeviceTransformedData(db.Model):
    __tablename__ = 'device_transformed_data'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    raw_data_id = db.Column(db.Integer, db.ForeignKey('device_raw_data.id'), nullable=False, index=True)
    T1 = db.Column(db.Float, nullable=False)
    T2 = db.Column(db.Float, nullable=False)
    T3 = db.Column(db.Float, nullable=False)
    T4 = db.Column(db.Float, nullable=False)
    T5 = db.Column(db.Float, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.datetime.utcnow)

    raw_data = db.relationship('DeviceRawData', backref=db.backref('transformed_data', uselist=False))


# ASCII/binary identity fields keep the six-part key within MySQL 5.7 index limits.
# Payload text remains UTF-8; it is not a mutable JSON column or a clinical Float.
def _identity(length):
    return db.String(length).with_variant(
        mysql.VARCHAR(length, charset='ascii', collation='ascii_bin'), 'mysql')


_canonical = db.Text().with_variant(mysql.LONGTEXT(collation='utf8mb4_bin'), 'mysql')
_utc_time = db.DateTime().with_variant(mysql.DATETIME(fsp=3), 'mysql')
_source_time = db.DateTime().with_variant(mysql.DATETIME(fsp=6), 'mysql')


def _state(name, *values):
    # Native MySQL ENUM; SQLite receives an actual CHECK, including bulk SQL writes.
    return db.Enum(*values, name=name, native_enum=True, create_constraint=True,
                   validate_strings=True)


class CollectionSession(db.Model):
    __tablename__ = 'collection_sessions'
    capture_id = db.Column(_identity(36), primary_key=True)
    clinician_id = db.Column(db.Integer, db.ForeignKey('clinicians.id'), nullable=False)
    patient_id = db.Column(db.Integer, db.ForeignKey('patients.id'), nullable=False)
    device_id = db.Column(db.Integer, db.ForeignKey('devices.id'), nullable=False)
    mobile_started_at = db.Column(_utc_time, nullable=False)
    mobile_stopped_at = db.Column(_utc_time)
    server_created_at = db.Column(_utc_time, nullable=False)
    server_stopped_at = db.Column(_utc_time)
    metadata_schema_version = db.Column(db.Integer)
    test_type = db.Column(_identity(32))
    registration_json = db.Column(_canonical)
    registration_hash = db.Column(_identity(64))
    final_counts_json = db.Column(_canonical)
    finalization_state = db.Column(_identity(32))
    __table_args__ = (db.Index('idx_collection_patient', 'patient_id'),
                      db.Index('idx_collection_patient_type_started', 'patient_id', 'test_type', 'mobile_started_at'),
                      {'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4'})


class CaptureSnapshotJob(db.Model):
    __tablename__ = 'capture_snapshot_job'
    capture_id = db.Column(_identity(36), db.ForeignKey('collection_sessions.capture_id', ondelete='CASCADE'),
                           primary_key=True)
    state = db.Column(_identity(16), nullable=False)
    available_at = db.Column(_utc_time, nullable=False)
    lease_token = db.Column(_identity(36))
    build_attempt_id = db.Column(_identity(36))
    failures = db.Column(db.Integer, nullable=False, default=0)
    error_code = db.Column(_identity(64))
    __table_args__ = (db.Index('ix_capture_snapshot_job_due', 'state', 'available_at', 'capture_id'),
                      {'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4'})


class CollectionInsoleFrame(db.Model):
    __tablename__ = 'collection_insole_frames'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    capture_id = db.Column(_identity(36), db.ForeignKey('collection_sessions.capture_id'), nullable=False)
    stream = db.Column(_state('collection_insole_stream', 'insole'), nullable=False)
    event_id = db.Column(_identity(36), nullable=False)
    connection_epoch = db.Column(db.BigInteger, nullable=False)
    stream_sequence = db.Column(db.BigInteger, nullable=False)
    mobile_received_at = db.Column(_utc_time, nullable=False)
    server_received_at = db.Column(_utc_time, nullable=False)
    payload_hash = db.Column(_identity(64), nullable=False)
    left_raw_id = db.Column(db.Integer, db.ForeignKey('device_raw_data.id'), nullable=False, unique=True)
    right_raw_id = db.Column(db.Integer, db.ForeignKey('device_raw_data.id'), nullable=False, unique=True)
    __table_args__ = (
        db.UniqueConstraint('capture_id', 'stream', 'event_id', name='uq_collection_insole_event'),
        db.UniqueConstraint('capture_id', 'stream', 'connection_epoch', 'stream_sequence', name='uq_collection_insole_sequence'),
        db.CheckConstraint('connection_epoch >= 0 AND stream_sequence >= 0', name='ck_collection_insole_sequence'),
        {'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4'})


class CollectionGpsRaw(db.Model):
    __tablename__ = 'collection_gps_raw'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    capture_id = db.Column(_identity(36), db.ForeignKey('collection_sessions.capture_id'), nullable=False)
    stream = db.Column(_state('collection_gps_stream', 'gps'), nullable=False)
    event_id = db.Column(_identity(36), nullable=False)
    connection_epoch = db.Column(db.BigInteger, nullable=False)
    stream_sequence = db.Column(db.BigInteger, nullable=False)
    mobile_received_at = db.Column(_utc_time, nullable=False)
    server_received_at = db.Column(_utc_time, nullable=False)
    payload_hash = db.Column(_identity(64), nullable=False)
    raw_line = db.Column(db.String(1024), nullable=False)
    seq = db.Column(db.BigInteger, nullable=False)
    fix = db.Column(db.Boolean, nullable=False)
    lat = db.Column(db.Float().with_variant(mysql.DOUBLE(asdecimal=False), 'mysql'))
    lon = db.Column(db.Float().with_variant(mysql.DOUBLE(asdecimal=False), 'mysql'))
    alt = db.Column(db.Float().with_variant(mysql.DOUBLE(asdecimal=False), 'mysql'))
    speed = db.Column(db.Float().with_variant(mysql.DOUBLE(asdecimal=False), 'mysql'))
    sats = db.Column(db.BigInteger, nullable=False)
    hdop = db.Column(db.Float().with_variant(mysql.DOUBLE(asdecimal=False), 'mysql'))
    age = db.Column(db.BigInteger, nullable=False)
    utc = db.Column(db.String(1024), nullable=False)
    chars = db.Column(db.BigInteger, nullable=False)
    errors = db.Column(db.BigInteger, nullable=False)
    __table_args__ = (
        db.UniqueConstraint('capture_id', 'stream', 'event_id', name='uq_collection_gps_event'),
        db.UniqueConstraint('capture_id', 'stream', 'connection_epoch', 'stream_sequence', name='uq_collection_gps_sequence'),
        db.Index('idx_collection_gps_receive', 'capture_id', 'connection_epoch', 'mobile_received_at'),
        db.CheckConstraint('connection_epoch >= 0 AND stream_sequence >= 0 AND seq >= 0 AND sats >= 0 AND age >= 0 AND chars >= 0 AND errors >= 0', name='ck_collection_gps_nonnegative'),
        {'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4'})


class CollectionRadarRaw(db.Model):
    __tablename__ = 'collection_radar_raw'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    capture_id = db.Column(_identity(36), db.ForeignKey('collection_sessions.capture_id'), nullable=False)
    stream = db.Column(_state('collection_radar_stream', 'radar'), nullable=False)
    event_id = db.Column(_identity(36), nullable=False)
    connection_epoch = db.Column(db.BigInteger, nullable=False)
    stream_sequence = db.Column(db.BigInteger, nullable=False)
    mobile_received_at = db.Column(_utc_time, nullable=False)
    server_received_at = db.Column(_utc_time, nullable=False)
    payload_hash = db.Column(_identity(64), nullable=False)
    payload_json = db.Column(_canonical, nullable=False)
    frames = db.Column(db.BigInteger, nullable=False)
    bytes = db.Column(db.BigInteger, nullable=False)
    # PyMySQL already returns DOUBLE as float; Decimal's default ten-place view
    # would quantize valid ages and make the exact audit projection check fail.
    age_ms = db.Column(db.Float().with_variant(mysql.DOUBLE(asdecimal=False), 'mysql'))
    stale = db.Column(db.Boolean, nullable=False)
    targets = db.relationship('CollectionRadarTarget', order_by='CollectionRadarTarget.ordinal', cascade='all, delete-orphan')
    __table_args__ = (
        db.UniqueConstraint('capture_id','stream','event_id',name='uq_collection_radar_event'),
        db.UniqueConstraint('capture_id','stream','connection_epoch','stream_sequence',name='uq_collection_radar_sequence'),
        db.Index('idx_collection_radar_receive','capture_id','mobile_received_at'),
        db.CheckConstraint('connection_epoch BETWEEN 0 AND 9007199254740991 AND stream_sequence BETWEEN 0 AND 9007199254740991 AND frames BETWEEN 0 AND 9007199254740991 AND bytes BETWEEN 0 AND 9007199254740991', name='ck_collection_radar_counters'),
        db.CheckConstraint('age_ms IS NULL OR (age_ms >= 0 AND age_ms <= 1.7976931348623157e308)',name='ck_collection_radar_age'),
        db.CheckConstraint('stale IN (0,1)',name='ck_collection_radar_stale'),
        {'mysql_engine':'InnoDB','mysql_charset':'utf8mb4'})


class CollectionRadarTarget(db.Model):
    __tablename__ = 'collection_radar_targets'
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    parent_id = db.Column(db.Integer, db.ForeignKey('collection_radar_raw.id'), nullable=False)
    slot = db.Column(db.Integer, nullable=False)
    ordinal = db.Column(db.Integer, nullable=False)
    present = db.Column(db.Boolean, nullable=False)
    x_mm = db.Column(db.Integer, nullable=False)
    y_mm = db.Column(db.Integer, nullable=False)
    speed_cms = db.Column(db.Integer, nullable=False)
    resolution_mm = db.Column(db.Integer, nullable=False)
    __table_args__ = (
        db.UniqueConstraint('parent_id','slot',name='uq_collection_radar_target_slot'),
        db.UniqueConstraint('parent_id','ordinal',name='uq_collection_radar_target_ordinal'),
        db.CheckConstraint('slot BETWEEN 1 AND 3 AND ordinal BETWEEN 0 AND 2',name='ck_collection_radar_target_slot'),
        db.CheckConstraint('present IN (0,1)',name='ck_collection_radar_target_present'),
        db.CheckConstraint('x_mm BETWEEN -32767 AND 32767 AND y_mm BETWEEN -32767 AND 32767 AND speed_cms BETWEEN -32767 AND 32767 AND resolution_mm BETWEEN 0 AND 65535',name='ck_collection_radar_target_values'),
        {'mysql_engine':'InnoDB','mysql_charset':'utf8mb4'})


class GaitSessionRevision(db.Model):
    __tablename__ = 'gait_session_revision'
    id = db.Column(_identity(36), primary_key=True)
    patient_id = db.Column(db.Integer, db.ForeignKey('patients.id'), nullable=False)
    device_id = db.Column(db.Integer, db.ForeignKey('devices.id'), nullable=False)
    session_key = db.Column(_identity(128), nullable=False)
    revision = db.Column(db.Integer, nullable=False)
    state = db.Column(_state('session_revision_state', 'collecting', 'closed_by_inactivity', 'superseded', 'closed_by_capture_stop'), nullable=False)
    ordered_row_ids_canonical = db.Column(_canonical, nullable=False)
    first_row_id = db.Column(db.Integer, db.ForeignKey('device_raw_data.id'), nullable=False)
    last_row_id = db.Column(db.Integer, db.ForeignKey('device_raw_data.id'), nullable=False)
    row_count = db.Column(db.Integer, nullable=False)
    last_accepted_row_id = db.Column(db.Integer, db.ForeignKey('device_raw_data.id'), nullable=False)
    event_start_at = db.Column(_source_time, nullable=False)
    event_end_at = db.Column(_source_time, nullable=False)
    ingest_start_at = db.Column(_source_time, nullable=False)
    ingest_end_at = db.Column(_source_time, nullable=False)
    closure_policy_version = db.Column(_identity(64), nullable=False)
    closure_evidence_canonical = db.Column(_canonical)
    closed_at = db.Column(_utc_time)
    superseded_by_revision_id = db.Column(_identity(36), db.ForeignKey('gait_session_revision.id'))
    created_at = db.Column(_utc_time, nullable=False, default=datetime.datetime.utcnow)
    __table_args__ = (
        db.UniqueConstraint('patient_id', 'session_key', 'revision', name='uq_session_revision'),
        db.UniqueConstraint('id', 'patient_id', name='uq_session_revision_patient'),
        db.CheckConstraint('revision >= 1 AND row_count >= 1', name='ck_revision_positive'),
        {'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4'},
    )


class SnapshotBuildAttempt(db.Model):
    __tablename__ = 'snapshot_build_attempt'
    id = db.Column(_identity(36), primary_key=True)
    identity_fingerprint = db.Column(_identity(64), nullable=False)
    attempt_number = db.Column(db.Integer, nullable=False)
    state = db.Column(_state('snapshot_build_state', 'pending', 'running', 'succeeded', 'failed'), nullable=False)
    error_code = db.Column(_identity(64))
    error_message = db.Column(db.String(256))  # safe operational text, never PHI
    trace_id = db.Column(_identity(36), nullable=False)
    created_at = db.Column(_utc_time, nullable=False, default=datetime.datetime.utcnow)
    started_at = db.Column(_utc_time)
    finished_at = db.Column(_utc_time)
    __table_args__ = (
        db.UniqueConstraint('identity_fingerprint', 'attempt_number', name='uq_build_attempt_number'),
        db.CheckConstraint('attempt_number >= 1', name='ck_attempt_positive'),
        {'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4'},
    )


class AnalysisSnapshot(db.Model):
    __tablename__ = 'analysis_snapshot'
    id = db.Column(_identity(36), primary_key=True)
    patient_id = db.Column(db.Integer, db.ForeignKey('patients.id'), nullable=False)
    session_revision_id = db.Column(_identity(36), nullable=False)
    raw_data_fingerprint = db.Column(_identity(64), nullable=False)
    identity_fingerprint = db.Column(_identity(64), nullable=False, unique=True)
    snapshot_schema_version = db.Column(_identity(32), nullable=False)
    analyzer_set_version = db.Column(_identity(64), nullable=False)
    threshold_profile_version = db.Column(_identity(64), nullable=False)
    canonical_payload = db.Column(_canonical, nullable=False)
    content_hash = db.Column(_identity(64), nullable=False)
    state = db.Column(_state('analysis_snapshot_state', 'published', 'superseded'), nullable=False)
    state_version = db.Column(db.Integer, nullable=False)
    superseded_by_snapshot_id = db.Column(_identity(36), db.ForeignKey('analysis_snapshot.id'))
    created_at = db.Column(_utc_time, nullable=False, default=datetime.datetime.utcnow)
    published_at = db.Column(_utc_time, nullable=False)
    superseded_at = db.Column(_utc_time)
    __table_args__ = (
        db.ForeignKeyConstraint(('session_revision_id', 'patient_id'),
                                ('gait_session_revision.id', 'gait_session_revision.patient_id'),
                                name='fk_snapshot_revision_patient'),
        db.UniqueConstraint('patient_id', 'session_revision_id', 'raw_data_fingerprint',
            'snapshot_schema_version', 'analyzer_set_version', 'threshold_profile_version',
            name='uq_snapshot_identity'),
        db.CheckConstraint('state_version >= 1', name='ck_snapshot_state_version'),
        {'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4'},
    )


class AgentSnapshotProjection(db.Model):
    __tablename__ = 'agent_snapshot_projection'
    snapshot_id = db.Column(_identity(36), db.ForeignKey('analysis_snapshot.id'), primary_key=True)
    projection_schema_version = db.Column(_identity(32), primary_key=True)
    canonical_payload = db.Column(_canonical, nullable=False)
    content_hash = db.Column(_identity(64), nullable=False)
    created_at = db.Column(_utc_time, nullable=False, default=datetime.datetime.utcnow)
    __table_args__ = ({'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4'},)


class SnapshotPublicationClaim(db.Model):
    __tablename__ = 'snapshot_publication_claim'
    id = db.Column(_identity(36), primary_key=True)
    snapshot_id = db.Column(_identity(36), db.ForeignKey('analysis_snapshot.id'), nullable=False)
    state_version = db.Column(db.Integer, nullable=False)
    workflow_run_id = db.Column(_identity(36), nullable=False)  # belongs to another service; no cross-DB FK
    candidate_hash = db.Column(_identity(64), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey('clinicians.id'), nullable=False)
    claimed_at = db.Column(_utc_time, nullable=False)
    __table_args__ = (
        db.UniqueConstraint('snapshot_id', 'state_version', 'workflow_run_id', 'candidate_hash',
                            name='uq_snapshot_claim'),
        db.CheckConstraint('state_version >= 1', name='ck_claim_state_version'),
        {'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4'},
    )


class ClinicalAuditEvent(db.Model):
    __tablename__ = 'clinical_audit_event'
    id = db.Column(_identity(36), primary_key=True)
    trace_id = db.Column(_identity(36), nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey('clinicians.id'), nullable=False)
    patient_id = db.Column(db.Integer, db.ForeignKey('patients.id'), nullable=False)
    session_revision_id = db.Column(_identity(36), db.ForeignKey('gait_session_revision.id'))
    snapshot_id = db.Column(_identity(36), db.ForeignKey('analysis_snapshot.id'))
    action = db.Column(_identity(64), nullable=False)
    result = db.Column(_identity(64), nullable=False)
    canonical_payload = db.Column(_canonical, nullable=False)
    event_hash = db.Column(_identity(64), nullable=False)
    previous_event_hash = db.Column(_identity(64))
    created_at = db.Column(_utc_time, nullable=False, default=datetime.datetime.utcnow)
    __table_args__ = ({'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4'},)


class IntegrationOutbox(db.Model):
    __tablename__ = 'integration_outbox'
    id = db.Column(db.BigInteger().with_variant(db.Integer, 'sqlite'), primary_key=True, autoincrement=True)
    event_type = db.Column(_identity(64), nullable=False)
    event_version = db.Column(_identity(32), nullable=False)
    snapshot_id = db.Column(_identity(36), db.ForeignKey('analysis_snapshot.id'), nullable=False)
    patient_id = db.Column(db.Integer, db.ForeignKey('patients.id'), nullable=False)
    state_version = db.Column(db.Integer, nullable=False)
    canonical_payload = db.Column(_canonical, nullable=False)
    content_hash = db.Column(_identity(64), nullable=False)
    created_at = db.Column(_utc_time, nullable=False, default=datetime.datetime.utcnow)
    published_at = db.Column(_utc_time)
    __table_args__ = (
        db.CheckConstraint('state_version >= 1', name='ck_outbox_state_version'),
        {'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4', 'sqlite_autoincrement': True},
    )


# Database triggers cover Core/bulk SQL too. They protect content, not publication
# transactions: repositories/services must later coordinate snapshot/audit/outbox.
_IMMUTABLE_FIELDS = {
    AnalysisSnapshot: ('id', 'patient_id', 'session_revision_id', 'raw_data_fingerprint',
        'identity_fingerprint', 'snapshot_schema_version', 'analyzer_set_version',
        'threshold_profile_version', 'canonical_payload', 'content_hash', 'created_at', 'published_at'),
    AgentSnapshotProjection: ('snapshot_id', 'projection_schema_version', 'canonical_payload', 'content_hash', 'created_at'),
    SnapshotPublicationClaim: tuple(c.name for c in SnapshotPublicationClaim.__table__.columns),
    IntegrationOutbox: ('id', 'event_type', 'event_version', 'snapshot_id', 'patient_id',
        'state_version', 'canonical_payload', 'content_hash', 'created_at'),
}


def _install_trigger(model, name, operation, sqlite_body, mysql_body, *, timing='BEFORE'):
    table = model.__table__
    for dialect, body in [('sqlite', sqlite_body), ('mysql', mysql_body)]:
        event.listen(table, 'after_create', DDL(
            f'CREATE TRIGGER {name} {timing} {operation} ON {table.name} '
            f'FOR EACH ROW {body}').execute_if(dialect=dialect))


_REVISION_IDENTITY_FIELDS = ('id', 'patient_id', 'device_id', 'session_key', 'revision', 'created_at')
_REVISION_EVIDENCE_FIELDS = (
    'ordered_row_ids_canonical', 'first_row_id', 'last_row_id', 'row_count',
    'last_accepted_row_id', 'event_start_at', 'event_end_at', 'ingest_start_at',
    'ingest_end_at', 'closure_policy_version', 'closure_evidence_canonical', 'closed_at',
)
_sqlite_identity = ' OR '.join(
    f'NEW.{field} IS NOT OLD.{field}' for field in _REVISION_IDENTITY_FIELDS)
_sqlite_evidence = ' OR '.join(
    f'NEW.{field} IS NOT OLD.{field}' for field in _REVISION_EVIDENCE_FIELDS)
_mysql_identity = ' OR '.join(
    f'NOT (BINARY NEW.{field} <=> BINARY OLD.{field})' for field in _REVISION_IDENTITY_FIELDS)
_mysql_evidence = ' OR '.join(
    f'NOT (BINARY NEW.{field} <=> BINARY OLD.{field})' for field in _REVISION_EVIDENCE_FIELDS)
_install_trigger(GaitSessionRevision, 'trg_gait_session_revision_frozen', 'UPDATE',
    "WHEN " + _sqlite_identity + " OR (OLD.state <> 'collecting' AND (" +
    _sqlite_evidence + ")) OR (OLD.state <> 'collecting' AND NEW.state = 'collecting') " +
    "BEGIN SELECT RAISE(ABORT, 'frozen session revision'); END",
    "BEGIN IF " + _mysql_identity + " OR (OLD.state <> 'collecting' AND (" +
    _mysql_evidence + ")) OR (OLD.state <> 'collecting' AND NEW.state = 'collecting') " +
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'frozen session revision'; END IF; END")


for _model, _fields in _IMMUTABLE_FIELDS.items():
    _sqlite_condition = ' OR '.join(f'NEW.{field} IS NOT OLD.{field}' for field in _fields)
    # MySQL collation equality may ignore case and trailing spaces, including on
    # utf8mb4_bin TEXT. BINARY compares the persisted bytes of frozen content.
    _mysql_condition = ' OR '.join(f'NOT (BINARY NEW.{field} <=> BINARY OLD.{field})' for field in _fields)
    if _model is AnalysisSnapshot:
        _sqlite_condition += ' OR NEW.state_version < OLD.state_version OR (NEW.state IS NOT OLD.state AND NEW.state_version <= OLD.state_version)'
        _mysql_condition += ' OR NEW.state_version < OLD.state_version OR (NEW.state <> OLD.state AND NEW.state_version <= OLD.state_version)'
    _install_trigger(_model, 'trg_' + _model.__tablename__ + '_immutable', 'UPDATE',
        f"WHEN {_sqlite_condition} BEGIN SELECT RAISE(ABORT, 'immutable content or state version'); END",
        f"BEGIN IF {_mysql_condition} THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable content or state version'; END IF; END")


_POSITIVE_FIELDS = {
    GaitSessionRevision: ('revision', 'row_count'),
    SnapshotBuildAttempt: ('attempt_number',),
    AnalysisSnapshot: ('state_version',),
    SnapshotPublicationClaim: ('state_version',),
    IntegrationOutbox: ('state_version',),
}
for _model, _fields in _POSITIVE_FIELDS.items():
    _condition = ' OR '.join(f'NEW.{field} < 1' for field in _fields)
    for _operation in ('INSERT', 'UPDATE'):
        _install_trigger(_model, f'trg_{_model.__tablename__}_positive_{_operation.lower()}',
            _operation,
            f"WHEN {_condition} BEGIN SELECT RAISE(ABORT, 'positive values required'); END",
            f"BEGIN IF {_condition} THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'positive values required'; END IF; END")

for _operation in ('UPDATE',):
    _install_trigger(ClinicalAuditEvent, 'trg_clinical_audit_event_no_' + _operation.lower(), _operation,
        "BEGIN SELECT RAISE(ABORT, 'append-only clinical audit'); END",
        "BEGIN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only clinical audit'; END")


# A versioned maintenance migration installs the same precise frozen-list exception.
from services.data_management_scope import ManagementOperation, ManagementItem
_PURGE_KEYS = {Patient: 'id', PatientPII: 'patient_id', ClinicalAuditEvent: 'id', DeviceRawData: 'id', DeviceTransformedData: 'id',
    CollectionSession: 'capture_id', CollectionInsoleFrame: 'id', CollectionGpsRaw: 'id',
    CollectionRadarRaw: 'id', CollectionRadarTarget: 'id', GaitSessionRevision: 'id',
    AnalysisSnapshot: 'id', AgentSnapshotProjection: 'snapshot_id', SnapshotPublicationClaim: 'id',
    IntegrationOutbox: 'id', SnapshotBuildAttempt: 'id'}
for _model, _key in _PURGE_KEYS.items():
    _patient_guard = (" AND o.kind='patient' AND o.patient_id=OLD." + _key
        if _model in (Patient, PatientPII) else "")
    _allowed = ("EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id "
        "WHERE i.table_name='" + _model.__tablename__ + "' AND i.row_id=CAST(OLD." + _key + " AS CHAR) "
        "AND o.stage='agent_purged' AND o.state='running'" + _patient_guard + ")")
    _name = 'trg_' + _model.__tablename__ + '_no_delete'
    _install_trigger(_model, _name, 'DELETE',
        "WHEN NOT " + _allowed + " BEGIN SELECT RAISE(ABORT, 'scoped management required'); END",
        "BEGIN IF NOT " + _allowed + " THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required'; END IF; END")

_retired_patient = ("EXISTS (SELECT 1 FROM data_management_operation WHERE patient_id=NEW.id "
                    "AND kind='patient' AND stage IN ('backend_purged', 'completed'))")
_install_trigger(Patient, 'trg_patients_no_reuse', 'INSERT',
    "WHEN " + _retired_patient + " BEGIN SELECT RAISE(ABORT, 'patient identity retired'); END",
    "BEGIN IF " + _retired_patient + " THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='patient identity retired'; END IF; END",
    timing='AFTER')
