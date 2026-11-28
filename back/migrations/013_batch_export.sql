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
