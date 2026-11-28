-- 后端重构 scope A 权威 schema（与 back/models/models.py 一致）
-- 绿场净重设：无历史数据迁移。字符集 utf8mb4。

SET FOREIGN_KEY_CHECKS = 0;
DROP TABLE IF EXISTS collection_gps_raw;
DROP TABLE IF EXISTS collection_insole_frames;
DROP TABLE IF EXISTS collection_sessions;
DROP TABLE IF EXISTS integration_outbox;
DROP TABLE IF EXISTS clinical_audit_event;
DROP TABLE IF EXISTS snapshot_publication_claim;
DROP TABLE IF EXISTS agent_snapshot_projection;
DROP TABLE IF EXISTS analysis_snapshot;
DROP TABLE IF EXISTS snapshot_build_attempt;
DROP TABLE IF EXISTS gait_session_revision;
DROP TABLE IF EXISTS device_transformed_data;
DROP TABLE IF EXISTS device_raw_data;
DROP TABLE IF EXISTS patient_pii;
DROP TABLE IF EXISTS patients;
DROP TABLE IF EXISTS devices;
DROP TABLE IF EXISTS clinicians;
-- 旧模型表一并废弃
DROP TABLE IF EXISTS users;
DROP TABLE IF EXISTS weekly_schedules;
SET FOREIGN_KEY_CHECKS = 1;

CREATE TABLE clinicians (
  id INT AUTO_INCREMENT PRIMARY KEY,
  hospital VARCHAR(100) NOT NULL,
  dept VARCHAR(100) NOT NULL,
  name VARCHAR(50) NOT NULL,
  phone VARCHAR(20) NOT NULL,
  passcode_hash VARCHAR(255) NOT NULL,
  `role` ENUM('clinician','admin') NOT NULL DEFAULT 'clinician',
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_clinician_hospital_phone (hospital, phone)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE devices (
  id INT AUTO_INCREMENT PRIMARY KEY,
  device_code VARCHAR(50) NOT NULL,
  device_name VARCHAR(100),
  is_enabled TINYINT(1) DEFAULT 1,
  clinician_id INT NOT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_devices_clinician (clinician_id),
  UNIQUE KEY uq_devices_clinician_code (clinician_id, device_code),
  CONSTRAINT fk_devices_clinician FOREIGN KEY (clinician_id) REFERENCES clinicians(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE patients (
  id INT AUTO_INCREMENT PRIMARY KEY,
  clinician_id INT NOT NULL,
  subject_id VARCHAR(20) NOT NULL UNIQUE,
  gender VARCHAR(10),
  age INT,
  height_cm DOUBLE NULL,
  weight_kg DOUBLE NULL,
  shoe_size_eu DOUBLE NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  last_collected_at DATETIME,
  KEY idx_patients_clinician (clinician_id),
  CONSTRAINT fk_patients_clinician FOREIGN KEY (clinician_id) REFERENCES clinicians(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE patient_pii (
  patient_id INT PRIMARY KEY,
  name VARCHAR(50) NOT NULL,
  phone VARCHAR(20) NULL,
  email VARCHAR(100),
  address VARCHAR(255),
  CONSTRAINT fk_pii_patient FOREIGN KEY (patient_id) REFERENCES patients(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 一行 = 一只脚的一帧，与硬件原始导出（每行带 L/R 标记、19 个传感字段）一致：
--   foot=Col B；p1..p9=Col C-K（压力）；ax..gz=Col L-Q（IMU 10-15）；
--   step_length/walking_speed/single_support_time/double_support_time=Col R-U（16-19）。
-- 注：BLE 一帧仅含上述 38 个传感字段、不含设备时间戳，故 collected_at 实为「服务器接收/入库时刻」
--   （device.py 取北京时间 UTC+8 的裸本地时间），非设备原始 Col A 采样时刻；同一帧拆出的 L/R 两行共享该时刻用于配对。
--   若日后硬件改为上传 Col A，再把 collected_at 切到设备时刻。raw 仅增不改。
CREATE TABLE device_raw_data (
  id INT AUTO_INCREMENT PRIMARY KEY,
  device_id INT NOT NULL,
  patient_id INT NOT NULL,
  clinician_id INT NOT NULL,
  foot ENUM('L','R') NOT NULL,
  p1 FLOAT NOT NULL, p2 FLOAT NOT NULL, p3 FLOAT NOT NULL,
  p4 FLOAT NOT NULL, p5 FLOAT NOT NULL, p6 FLOAT NOT NULL,
  p7 FLOAT NOT NULL, p8 FLOAT NOT NULL, p9 FLOAT NOT NULL,
  ax FLOAT NOT NULL, ay FLOAT NOT NULL, az FLOAT NOT NULL,
  gx FLOAT NOT NULL, gy FLOAT NOT NULL, gz FLOAT NOT NULL,
  step_length FLOAT NOT NULL,
  walking_speed FLOAT NOT NULL,
  single_support_time FLOAT NOT NULL,
  double_support_time FLOAT NOT NULL,
  collected_at DATETIME(3) DEFAULT CURRENT_TIMESTAMP(3),  -- 服务器接收/入库时刻（非设备采样时刻）；同帧 L/R 两行共享，用于配对
  uploaded_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_raw_device (device_id),
  KEY idx_raw_clinician (clinician_id),
  KEY idx_raw_patient_collected (patient_id, collected_at),
  CONSTRAINT fk_raw_device FOREIGN KEY (device_id) REFERENCES devices(id),
  CONSTRAINT fk_raw_patient FOREIGN KEY (patient_id) REFERENCES patients(id),
  CONSTRAINT fk_raw_clinician FOREIGN KEY (clinician_id) REFERENCES clinicians(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE device_transformed_data (
  id INT AUTO_INCREMENT PRIMARY KEY,
  raw_data_id INT NOT NULL,
  T1 FLOAT NOT NULL, T2 FLOAT NOT NULL, T3 FLOAT NOT NULL, T4 FLOAT NOT NULL, T5 FLOAT NOT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  KEY idx_tr_raw (raw_data_id),
  CONSTRAINT fk_tr_raw FOREIGN KEY (raw_data_id) REFERENCES device_raw_data(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 002: additive B snapshot persistence, MySQL 5.7+; forward-only DDL.
-- Apply only after 001 on a reviewed test database, then deploy separately.
-- MySQL DDL commits implicitly; this script is NOT a transaction or rollback.
-- MySQL native ENUM needs strict SQL mode on application connections; triggers below
-- enforce positive numeric fields because MySQL 5.7 ignores CHECK.
-- Application identity has INSERT/SELECT only on clinical_audit_event; migrations use a separate identity.
-- DataCollectionApp raw ingestion and the six clinical source tables are untouched.

CREATE TABLE gait_session_revision (
  id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  patient_id INT NOT NULL,
  device_id INT NOT NULL,
  session_key VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  revision INT NOT NULL,
  state ENUM('collecting','closed_by_inactivity','superseded') NOT NULL,
  ordered_row_ids_canonical LONGTEXT COLLATE utf8mb4_bin NOT NULL,
  first_row_id INT NOT NULL,
  last_row_id INT NOT NULL,
  row_count INT NOT NULL,
  last_accepted_row_id INT NOT NULL,
  event_start_at DATETIME(6) NOT NULL,
  event_end_at DATETIME(6) NOT NULL,
  ingest_start_at DATETIME(6) NOT NULL,
  ingest_end_at DATETIME(6) NOT NULL,
  closure_policy_version VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  closure_evidence_canonical LONGTEXT COLLATE utf8mb4_bin NULL,
  closed_at DATETIME(3) NULL,
  superseded_by_revision_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
  created_at DATETIME(3) NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_session_revision (patient_id, session_key, revision),
  UNIQUE KEY uq_session_revision_patient (id, patient_id),
  KEY ix_session_device (device_id),
  KEY ix_session_first_row (first_row_id),
  KEY ix_session_last_row (last_row_id),
  KEY ix_session_last_accepted_row (last_accepted_row_id),
  KEY ix_session_superseded_by (superseded_by_revision_id),
  CONSTRAINT fk_session_patient FOREIGN KEY (patient_id) REFERENCES patients(id),
  CONSTRAINT fk_session_device FOREIGN KEY (device_id) REFERENCES devices(id),
  CONSTRAINT fk_session_first_row FOREIGN KEY (first_row_id) REFERENCES device_raw_data(id),
  CONSTRAINT fk_session_last_row FOREIGN KEY (last_row_id) REFERENCES device_raw_data(id),
  CONSTRAINT fk_session_last_accepted_row FOREIGN KEY (last_accepted_row_id) REFERENCES device_raw_data(id),
  CONSTRAINT fk_session_superseded_by FOREIGN KEY (superseded_by_revision_id) REFERENCES gait_session_revision(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE snapshot_build_attempt (
  id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  identity_fingerprint VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  attempt_number INT NOT NULL,
  state ENUM('pending','running','succeeded','failed') NOT NULL,
  error_code VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
  error_message VARCHAR(256) NULL,
  trace_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  created_at DATETIME(3) NOT NULL,
  started_at DATETIME(3) NULL,
  finished_at DATETIME(3) NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_build_attempt_number (identity_fingerprint, attempt_number)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE analysis_snapshot (
  id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  patient_id INT NOT NULL,
  session_revision_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  raw_data_fingerprint VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  identity_fingerprint VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  snapshot_schema_version VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  analyzer_set_version VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  threshold_profile_version VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  canonical_payload LONGTEXT COLLATE utf8mb4_bin NOT NULL,
  content_hash VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  state ENUM('published','superseded') NOT NULL,
  state_version INT NOT NULL,
  superseded_by_snapshot_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
  created_at DATETIME(3) NOT NULL,
  published_at DATETIME(3) NOT NULL,
  superseded_at DATETIME(3) NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_snapshot_identity (patient_id, session_revision_id, raw_data_fingerprint, snapshot_schema_version, analyzer_set_version, threshold_profile_version),
  UNIQUE KEY uq_snapshot_identity_fingerprint (identity_fingerprint),
  KEY ix_snapshot_revision_patient (session_revision_id, patient_id),
  KEY ix_snapshot_superseded_by (superseded_by_snapshot_id),
  CONSTRAINT fk_snapshot_patient FOREIGN KEY (patient_id) REFERENCES patients(id),
  CONSTRAINT fk_snapshot_revision_patient FOREIGN KEY (session_revision_id, patient_id) REFERENCES gait_session_revision(id, patient_id),
  CONSTRAINT fk_snapshot_superseded_by FOREIGN KEY (superseded_by_snapshot_id) REFERENCES analysis_snapshot(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE agent_snapshot_projection (
  snapshot_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  projection_schema_version VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  canonical_payload LONGTEXT COLLATE utf8mb4_bin NOT NULL,
  content_hash VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  created_at DATETIME(3) NOT NULL,
  PRIMARY KEY (snapshot_id, projection_schema_version),
  CONSTRAINT fk_projection_snapshot FOREIGN KEY (snapshot_id) REFERENCES analysis_snapshot(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE snapshot_publication_claim (
  id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  snapshot_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  state_version INT NOT NULL,
  workflow_run_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  candidate_hash VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  actor_id INT NOT NULL,
  claimed_at DATETIME(3) NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_snapshot_claim (snapshot_id, state_version, workflow_run_id, candidate_hash),
  KEY ix_claim_actor (actor_id),
  CONSTRAINT fk_claim_snapshot FOREIGN KEY (snapshot_id) REFERENCES analysis_snapshot(id),
  CONSTRAINT fk_claim_actor FOREIGN KEY (actor_id) REFERENCES clinicians(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE clinical_audit_event (
  id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  trace_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  actor_id INT NOT NULL,
  patient_id INT NOT NULL,
  session_revision_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
  snapshot_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
  action VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  result VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  canonical_payload LONGTEXT COLLATE utf8mb4_bin NOT NULL,
  event_hash VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  previous_event_hash VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
  created_at DATETIME(3) NOT NULL,
  PRIMARY KEY (id),
  KEY ix_audit_actor (actor_id),
  KEY ix_audit_patient (patient_id),
  KEY ix_audit_revision (session_revision_id),
  KEY ix_audit_snapshot (snapshot_id),
  CONSTRAINT fk_audit_actor FOREIGN KEY (actor_id) REFERENCES clinicians(id),
  CONSTRAINT fk_audit_patient FOREIGN KEY (patient_id) REFERENCES patients(id),
  CONSTRAINT fk_audit_revision FOREIGN KEY (session_revision_id) REFERENCES gait_session_revision(id),
  CONSTRAINT fk_audit_snapshot FOREIGN KEY (snapshot_id) REFERENCES analysis_snapshot(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE integration_outbox (
  id BIGINT NOT NULL AUTO_INCREMENT,
  event_type VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  event_version VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  snapshot_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  patient_id INT NOT NULL,
  state_version INT NOT NULL,
  canonical_payload LONGTEXT COLLATE utf8mb4_bin NOT NULL,
  content_hash VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  created_at DATETIME(3) NOT NULL,
  published_at DATETIME(3) NULL,
  PRIMARY KEY (id),
  KEY ix_outbox_snapshot (snapshot_id),
  KEY ix_outbox_patient (patient_id),
  CONSTRAINT fk_outbox_snapshot FOREIGN KEY (snapshot_id) REFERENCES analysis_snapshot(id),
  CONSTRAINT fk_outbox_patient FOREIGN KEY (patient_id) REFERENCES patients(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

DELIMITER $$

CREATE TRIGGER trg_gait_session_revision_frozen BEFORE UPDATE ON gait_session_revision
FOR EACH ROW BEGIN
  IF NOT (BINARY NEW.id <=> BINARY OLD.id) OR NOT (BINARY NEW.patient_id <=> BINARY OLD.patient_id) OR NOT (BINARY NEW.device_id <=> BINARY OLD.device_id) OR NOT (BINARY NEW.session_key <=> BINARY OLD.session_key) OR NOT (BINARY NEW.revision <=> BINARY OLD.revision) OR NOT (BINARY NEW.created_at <=> BINARY OLD.created_at) OR (OLD.state <> 'collecting' AND (NOT (BINARY NEW.ordered_row_ids_canonical <=> BINARY OLD.ordered_row_ids_canonical) OR NOT (BINARY NEW.first_row_id <=> BINARY OLD.first_row_id) OR NOT (BINARY NEW.last_row_id <=> BINARY OLD.last_row_id) OR NOT (BINARY NEW.row_count <=> BINARY OLD.row_count) OR NOT (BINARY NEW.last_accepted_row_id <=> BINARY OLD.last_accepted_row_id) OR NOT (BINARY NEW.event_start_at <=> BINARY OLD.event_start_at) OR NOT (BINARY NEW.event_end_at <=> BINARY OLD.event_end_at) OR NOT (BINARY NEW.ingest_start_at <=> BINARY OLD.ingest_start_at) OR NOT (BINARY NEW.ingest_end_at <=> BINARY OLD.ingest_end_at) OR NOT (BINARY NEW.closure_policy_version <=> BINARY OLD.closure_policy_version) OR NOT (BINARY NEW.closure_evidence_canonical <=> BINARY OLD.closure_evidence_canonical) OR NOT (BINARY NEW.closed_at <=> BINARY OLD.closed_at))) OR (OLD.state <> 'collecting' AND NEW.state = 'collecting') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'frozen session revision';
  END IF;
END$$

CREATE TRIGGER trg_analysis_snapshot_immutable BEFORE UPDATE ON analysis_snapshot
FOR EACH ROW BEGIN
  IF NOT (BINARY NEW.id <=> BINARY OLD.id) OR NOT (BINARY NEW.patient_id <=> BINARY OLD.patient_id) OR NOT (BINARY NEW.session_revision_id <=> BINARY OLD.session_revision_id) OR NOT (BINARY NEW.raw_data_fingerprint <=> BINARY OLD.raw_data_fingerprint) OR NOT (BINARY NEW.identity_fingerprint <=> BINARY OLD.identity_fingerprint) OR NOT (BINARY NEW.snapshot_schema_version <=> BINARY OLD.snapshot_schema_version) OR NOT (BINARY NEW.analyzer_set_version <=> BINARY OLD.analyzer_set_version) OR NOT (BINARY NEW.threshold_profile_version <=> BINARY OLD.threshold_profile_version) OR NOT (BINARY NEW.canonical_payload <=> BINARY OLD.canonical_payload) OR NOT (BINARY NEW.content_hash <=> BINARY OLD.content_hash) OR NOT (BINARY NEW.created_at <=> BINARY OLD.created_at) OR NOT (BINARY NEW.published_at <=> BINARY OLD.published_at) OR NEW.state_version < OLD.state_version OR (NEW.state <> OLD.state AND NEW.state_version <= OLD.state_version) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable content or state version';
  END IF;
END$$

CREATE TRIGGER trg_agent_snapshot_projection_immutable BEFORE UPDATE ON agent_snapshot_projection
FOR EACH ROW BEGIN
  IF NOT (BINARY NEW.snapshot_id <=> BINARY OLD.snapshot_id) OR NOT (BINARY NEW.projection_schema_version <=> BINARY OLD.projection_schema_version) OR NOT (BINARY NEW.canonical_payload <=> BINARY OLD.canonical_payload) OR NOT (BINARY NEW.content_hash <=> BINARY OLD.content_hash) OR NOT (BINARY NEW.created_at <=> BINARY OLD.created_at) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable content or state version';
  END IF;
END$$

CREATE TRIGGER trg_snapshot_publication_claim_immutable BEFORE UPDATE ON snapshot_publication_claim
FOR EACH ROW BEGIN
  IF NOT (BINARY NEW.id <=> BINARY OLD.id) OR NOT (BINARY NEW.snapshot_id <=> BINARY OLD.snapshot_id) OR NOT (BINARY NEW.state_version <=> BINARY OLD.state_version) OR NOT (BINARY NEW.workflow_run_id <=> BINARY OLD.workflow_run_id) OR NOT (BINARY NEW.candidate_hash <=> BINARY OLD.candidate_hash) OR NOT (BINARY NEW.actor_id <=> BINARY OLD.actor_id) OR NOT (BINARY NEW.claimed_at <=> BINARY OLD.claimed_at) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable content or state version';
  END IF;
END$$

CREATE TRIGGER trg_integration_outbox_immutable BEFORE UPDATE ON integration_outbox
FOR EACH ROW BEGIN
  IF NOT (BINARY NEW.id <=> BINARY OLD.id) OR NOT (BINARY NEW.event_type <=> BINARY OLD.event_type) OR NOT (BINARY NEW.event_version <=> BINARY OLD.event_version) OR NOT (BINARY NEW.snapshot_id <=> BINARY OLD.snapshot_id) OR NOT (BINARY NEW.patient_id <=> BINARY OLD.patient_id) OR NOT (BINARY NEW.state_version <=> BINARY OLD.state_version) OR NOT (BINARY NEW.canonical_payload <=> BINARY OLD.canonical_payload) OR NOT (BINARY NEW.content_hash <=> BINARY OLD.content_hash) OR NOT (BINARY NEW.created_at <=> BINARY OLD.created_at) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable content or state version';
  END IF;
END$$

CREATE TRIGGER trg_gait_session_revision_positive_insert BEFORE INSERT ON gait_session_revision
FOR EACH ROW BEGIN
  IF NEW.revision < 1 OR NEW.row_count < 1 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'positive values required';
  END IF;
END$$

CREATE TRIGGER trg_gait_session_revision_positive_update BEFORE UPDATE ON gait_session_revision
FOR EACH ROW BEGIN
  IF NEW.revision < 1 OR NEW.row_count < 1 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'positive values required';
  END IF;
END$$

CREATE TRIGGER trg_snapshot_build_attempt_positive_insert BEFORE INSERT ON snapshot_build_attempt
FOR EACH ROW BEGIN
  IF NEW.attempt_number < 1 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'positive values required';
  END IF;
END$$

CREATE TRIGGER trg_snapshot_build_attempt_positive_update BEFORE UPDATE ON snapshot_build_attempt
FOR EACH ROW BEGIN
  IF NEW.attempt_number < 1 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'positive values required';
  END IF;
END$$

CREATE TRIGGER trg_analysis_snapshot_positive_insert BEFORE INSERT ON analysis_snapshot
FOR EACH ROW BEGIN
  IF NEW.state_version < 1 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'positive values required';
  END IF;
END$$

CREATE TRIGGER trg_analysis_snapshot_positive_update BEFORE UPDATE ON analysis_snapshot
FOR EACH ROW BEGIN
  IF NEW.state_version < 1 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'positive values required';
  END IF;
END$$

CREATE TRIGGER trg_snapshot_publication_claim_positive_insert BEFORE INSERT ON snapshot_publication_claim
FOR EACH ROW BEGIN
  IF NEW.state_version < 1 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'positive values required';
  END IF;
END$$

CREATE TRIGGER trg_snapshot_publication_claim_positive_update BEFORE UPDATE ON snapshot_publication_claim
FOR EACH ROW BEGIN
  IF NEW.state_version < 1 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'positive values required';
  END IF;
END$$

CREATE TRIGGER trg_integration_outbox_positive_insert BEFORE INSERT ON integration_outbox
FOR EACH ROW BEGIN
  IF NEW.state_version < 1 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'positive values required';
  END IF;
END$$

CREATE TRIGGER trg_integration_outbox_positive_update BEFORE UPDATE ON integration_outbox
FOR EACH ROW BEGIN
  IF NEW.state_version < 1 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'positive values required';
  END IF;
END$$

CREATE TRIGGER trg_clinical_audit_event_no_update BEFORE UPDATE ON clinical_audit_event
FOR EACH ROW BEGIN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only clinical audit';
END$$

DELIMITER ;

-- 005: additive capture identity and independent GPS stream, MySQL 5.7+.
-- Run on a reviewed isolated test database before production. DDL commits implicitly.
-- Do not replay 001-004 or import the destructive greenfield schema into an existing DB.
-- All new DATETIME(3) values are UTC. Legacy device_raw_data clocks remain UTC+08 naive.
CREATE TABLE collection_sessions (
  capture_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY,
  clinician_id INT NOT NULL,
  patient_id INT NOT NULL,
  device_id INT NOT NULL,
  mobile_started_at DATETIME(3) NOT NULL,
  mobile_stopped_at DATETIME(3) NULL,
  server_created_at DATETIME(3) NOT NULL,
  server_stopped_at DATETIME(3) NULL,
  metadata_schema_version INT NULL,
  test_type VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
  registration_json LONGTEXT COLLATE utf8mb4_bin NULL,
  registration_hash VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
  final_counts_json LONGTEXT COLLATE utf8mb4_bin NULL,
  finalization_state VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL,
  KEY idx_collection_patient (patient_id),
  KEY idx_collection_patient_type_started (patient_id, test_type, mobile_started_at),
  FOREIGN KEY (clinician_id) REFERENCES clinicians(id),
  FOREIGN KEY (patient_id) REFERENCES patients(id),
  FOREIGN KEY (device_id) REFERENCES devices(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE capture_snapshot_job (
  capture_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY,
  state VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  available_at DATETIME(3) NOT NULL,
  lease_token VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
  build_attempt_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
  failures INT NOT NULL DEFAULT 0,
  error_code VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL,
  INDEX ix_capture_snapshot_job_due (state, available_at, capture_id),
  FOREIGN KEY (capture_id) REFERENCES collection_sessions(capture_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE collection_insole_frames (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  capture_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  stream ENUM('insole') NOT NULL,
  event_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  connection_epoch BIGINT NOT NULL,
  stream_sequence BIGINT NOT NULL,
  mobile_received_at DATETIME(3) NOT NULL,
  server_received_at DATETIME(3) NOT NULL,
  payload_hash VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  left_raw_id INT NOT NULL UNIQUE,
  right_raw_id INT NOT NULL UNIQUE,
  UNIQUE KEY uq_collection_insole_event (capture_id,stream,event_id),
  UNIQUE KEY uq_collection_insole_sequence (capture_id,stream,connection_epoch,stream_sequence),
  CONSTRAINT ck_collection_insole_sequence CHECK (connection_epoch >= 0 AND stream_sequence >= 0),
  FOREIGN KEY (capture_id) REFERENCES collection_sessions(capture_id),
  FOREIGN KEY (left_raw_id) REFERENCES device_raw_data(id),
  FOREIGN KEY (right_raw_id) REFERENCES device_raw_data(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE collection_gps_raw (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  capture_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  stream ENUM('gps') NOT NULL,
  event_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  connection_epoch BIGINT NOT NULL,
  stream_sequence BIGINT NOT NULL,
  mobile_received_at DATETIME(3) NOT NULL,
  server_received_at DATETIME(3) NOT NULL,
  payload_hash VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  raw_line VARCHAR(1024) NOT NULL,
  seq BIGINT NOT NULL,
  fix TINYINT(1) NOT NULL,
  lat DOUBLE NULL, lon DOUBLE NULL, alt DOUBLE NULL, speed DOUBLE NULL,
  sats BIGINT NOT NULL,
  hdop DOUBLE NULL,
  age BIGINT NOT NULL,
  utc VARCHAR(1024) NOT NULL,
  chars BIGINT NOT NULL,
  errors BIGINT NOT NULL,
  UNIQUE KEY uq_collection_gps_event (capture_id,stream,event_id),
  UNIQUE KEY uq_collection_gps_sequence (capture_id,stream,connection_epoch,stream_sequence),
  KEY idx_collection_gps_receive (capture_id,connection_epoch,mobile_received_at),
  CONSTRAINT ck_collection_gps_nonnegative CHECK (connection_epoch >= 0 AND stream_sequence >= 0 AND seq >= 0 AND sats >= 0 AND age >= 0 AND chars >= 0 AND errors >= 0),
  FOREIGN KEY (capture_id) REFERENCES collection_sessions(capture_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE collection_radar_raw (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  capture_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  stream ENUM('radar') NOT NULL,
  event_id VARCHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  connection_epoch BIGINT NOT NULL,
  stream_sequence BIGINT NOT NULL,
  mobile_received_at DATETIME(3) NOT NULL,
  server_received_at DATETIME(3) NOT NULL,
  payload_hash VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  payload_json LONGTEXT COLLATE utf8mb4_bin NOT NULL,
  frames BIGINT NOT NULL,
  bytes BIGINT NOT NULL,
  age_ms DOUBLE NULL,
  stale TINYINT(1) NOT NULL,
  UNIQUE KEY uq_collection_radar_event (capture_id,stream,event_id),
  UNIQUE KEY uq_collection_radar_sequence (capture_id,stream,connection_epoch,stream_sequence),
  KEY idx_collection_radar_receive (capture_id,mobile_received_at),
  CONSTRAINT ck_collection_radar_counters CHECK (connection_epoch BETWEEN 0 AND 9007199254740991 AND stream_sequence BETWEEN 0 AND 9007199254740991 AND frames BETWEEN 0 AND 9007199254740991 AND bytes BETWEEN 0 AND 9007199254740991),
  CONSTRAINT ck_collection_radar_age CHECK (age_ms IS NULL OR (age_ms >= 0 AND age_ms <= 1.7976931348623157e308)),
  CONSTRAINT ck_collection_radar_stale CHECK (stale IN (0,1)),
  FOREIGN KEY (capture_id) REFERENCES collection_sessions(capture_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE collection_radar_targets (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  parent_id INT NOT NULL,
  slot INT NOT NULL,
  ordinal INT NOT NULL,
  present TINYINT(1) NOT NULL,
  x_mm INT NOT NULL,
  y_mm INT NOT NULL,
  speed_cms INT NOT NULL,
  resolution_mm INT NOT NULL,
  UNIQUE KEY uq_collection_radar_target_slot (parent_id,slot),
  UNIQUE KEY uq_collection_radar_target_ordinal (parent_id,ordinal),
  CONSTRAINT ck_collection_radar_target_slot CHECK (slot BETWEEN 1 AND 3 AND ordinal BETWEEN 0 AND 2),
  CONSTRAINT ck_collection_radar_target_present CHECK (present IN (0,1)),
  CONSTRAINT ck_collection_radar_target_values CHECK (x_mm BETWEEN -32767 AND 32767 AND y_mm BETWEEN -32767 AND 32767 AND speed_cms BETWEEN -32767 AND 32767 AND resolution_mm BETWEEN 0 AND 65535),
  FOREIGN KEY (parent_id) REFERENCES collection_radar_raw(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Management tables and scoped delete guards (009).
CREATE TABLE data_management_preview (
 id VARCHAR(36) PRIMARY KEY, actor_id INT NOT NULL, scope_json LONGTEXT NOT NULL,
 inventory_json LONGTEXT NOT NULL, scope_hash VARCHAR(64) NOT NULL, expires_at DATETIME(6) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE data_management_operation (
 id VARCHAR(36) PRIMARY KEY, request_id VARCHAR(36) NOT NULL, preview_id VARCHAR(36) NOT NULL,
 actor_id INT NOT NULL, owner_id INT NOT NULL, patient_id INT NOT NULL, kind VARCHAR(32) NOT NULL,
 record_id VARCHAR(128) NULL, scope_json LONGTEXT NOT NULL, scope_hash VARCHAR(64) NOT NULL,
 inventory_json LONGTEXT NOT NULL, counts_json LONGTEXT NOT NULL, trace_id VARCHAR(36) NOT NULL,
 stage VARCHAR(32) NOT NULL, state VARCHAR(32) NOT NULL, error_code VARCHAR(64), discard_pending BOOLEAN NOT NULL,
 created_at DATETIME(6) NOT NULL, completed_at DATETIME(6),
 UNIQUE KEY uq_management_request(actor_id,request_id), KEY ix_management_patient(patient_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE data_management_item (
 operation_id VARCHAR(36) NOT NULL, table_name VARCHAR(64) NOT NULL, row_id VARCHAR(128) NOT NULL,
 PRIMARY KEY(operation_id,table_name,row_id), KEY ix_management_item_identity(table_name,row_id),
 FOREIGN KEY(operation_id) REFERENCES data_management_operation(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE data_management_audit_bridge (
 event_hash VARCHAR(64) PRIMARY KEY, previous_event_hash VARCHAR(64), operation_id VARCHAR(36) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

DELIMITER $$
CREATE TRIGGER trg_clinical_audit_event_no_delete BEFORE DELETE ON clinical_audit_event FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='clinical_audit_event' AND i.row_id=CAST(OLD.id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_device_raw_data_no_delete BEFORE DELETE ON device_raw_data FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='device_raw_data' AND i.row_id=CAST(OLD.id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_device_transformed_data_no_delete BEFORE DELETE ON device_transformed_data FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='device_transformed_data' AND i.row_id=CAST(OLD.id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_collection_sessions_no_delete BEFORE DELETE ON collection_sessions FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='collection_sessions' AND i.row_id=CAST(OLD.capture_id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_collection_insole_frames_no_delete BEFORE DELETE ON collection_insole_frames FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='collection_insole_frames' AND i.row_id=CAST(OLD.id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_collection_gps_raw_no_delete BEFORE DELETE ON collection_gps_raw FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='collection_gps_raw' AND i.row_id=CAST(OLD.id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_collection_radar_raw_no_delete BEFORE DELETE ON collection_radar_raw FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='collection_radar_raw' AND i.row_id=CAST(OLD.id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_collection_radar_targets_no_delete BEFORE DELETE ON collection_radar_targets FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='collection_radar_targets' AND i.row_id=CAST(OLD.id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_gait_session_revision_no_delete BEFORE DELETE ON gait_session_revision FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='gait_session_revision' AND i.row_id=CAST(OLD.id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_analysis_snapshot_no_delete BEFORE DELETE ON analysis_snapshot FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='analysis_snapshot' AND i.row_id=CAST(OLD.id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_agent_snapshot_projection_no_delete BEFORE DELETE ON agent_snapshot_projection FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='agent_snapshot_projection' AND i.row_id=CAST(OLD.snapshot_id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_snapshot_publication_claim_no_delete BEFORE DELETE ON snapshot_publication_claim FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='snapshot_publication_claim' AND i.row_id=CAST(OLD.id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_integration_outbox_no_delete BEFORE DELETE ON integration_outbox FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='integration_outbox' AND i.row_id=CAST(OLD.id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_snapshot_build_attempt_no_delete BEFORE DELETE ON snapshot_build_attempt FOR EACH ROW
BEGIN
 IF NOT EXISTS (SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id WHERE i.table_name='snapshot_build_attempt' AND i.row_id=CAST(OLD.id AS CHAR) AND o.stage='agent_purged' AND o.state='running') THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_patients_no_delete BEFORE DELETE ON patients FOR EACH ROW
BEGIN
 IF NOT EXISTS (
   SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id
   WHERE i.table_name='patients' AND i.row_id=CAST(OLD.id AS CHAR)
     AND o.kind='patient' AND o.patient_id=OLD.id AND o.stage='agent_purged' AND o.state='running'
 ) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_patient_pii_no_delete BEFORE DELETE ON patient_pii FOR EACH ROW
BEGIN
 IF NOT EXISTS (
   SELECT 1 FROM data_management_item i JOIN data_management_operation o ON o.id=i.operation_id
   WHERE i.table_name='patient_pii' AND i.row_id=CAST(OLD.patient_id AS CHAR)
     AND o.kind='patient' AND o.patient_id=OLD.patient_id AND o.stage='agent_purged' AND o.state='running'
 ) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='scoped management required';
 END IF;
END$$
CREATE TRIGGER trg_patients_no_reuse AFTER INSERT ON patients FOR EACH ROW
BEGIN
 IF EXISTS (
   SELECT 1 FROM data_management_operation WHERE patient_id=NEW.id
     AND kind='patient' AND stage IN ('backend_purged', 'completed')
 ) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='patient identity retired';
 END IF;
END$$
DELIMITER ;

CREATE TABLE data_export_inventory (
    id VARCHAR(36) PRIMARY KEY,
    actor_id INT NOT NULL,
    patient_id INT NOT NULL,
    request_json TEXT NOT NULL,
    inventory_json MEDIUMTEXT NOT NULL,
    scope_hash CHAR(64) NOT NULL,
    state VARCHAR(16) NOT NULL,
    created_at DATETIME(6) NOT NULL,
    lease_until DATETIME(6) NOT NULL,
    expires_at DATETIME(6) NOT NULL,
    INDEX ix_export_patient (patient_id),
    INDEX ix_export_expiry (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE data_export_grant (
    token_hash CHAR(64) PRIMARY KEY,
    export_id VARCHAR(36) NOT NULL,
    expires_at DATETIME(6) NOT NULL,
    INDEX ix_export_grant (export_id),
    FOREIGN KEY (export_id) REFERENCES data_export_inventory(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE data_export_batch (
    id VARCHAR(36) PRIMARY KEY,
    actor_id INT NOT NULL,
    request_json TEXT NOT NULL,
    scope_hash CHAR(64) NOT NULL,
    state VARCHAR(16) NOT NULL,
    attempt INT NOT NULL,
    created_at DATETIME(6) NOT NULL,
    lease_until DATETIME(6) NOT NULL,
    expires_at DATETIME(6) NOT NULL,
    INDEX ix_export_batch_actor (actor_id, created_at, id),
    INDEX ix_export_batch_expiry (state, expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE data_export_batch_member (
    export_id VARCHAR(36) PRIMARY KEY,
    batch_id VARCHAR(36) NOT NULL,
    patient_id INT NOT NULL,
    owner_id INT NOT NULL,
    record_count INT NOT NULL,
    error_code VARCHAR(64),
    CONSTRAINT uq_export_batch_patient UNIQUE (batch_id, patient_id),
    INDEX ix_export_batch_member_patient (patient_id),
    FOREIGN KEY (export_id) REFERENCES data_export_inventory(id),
    FOREIGN KEY (batch_id) REFERENCES data_export_batch(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE data_export_batch_grant (
    token_hash CHAR(64) PRIMARY KEY,
    batch_id VARCHAR(36) NOT NULL,
    expires_at DATETIME(6) NOT NULL,
    INDEX ix_export_batch_grant_batch_id (batch_id),
    INDEX ix_export_batch_grant_expires_at (expires_at),
    FOREIGN KEY (batch_id) REFERENCES data_export_batch(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE workbench_annotation (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    patient_id INT NOT NULL,
    record_id VARCHAR(80) NULL,
    author_id INT NOT NULL,
    kind ENUM('note', 'feedback') NOT NULL,
    content VARCHAR(1000) NOT NULL,
    created_at DATETIME(6) NOT NULL,
    INDEX ix_workbench_annotation_scope (patient_id, record_id, created_at, id),
    FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
