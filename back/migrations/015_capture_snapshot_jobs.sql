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
