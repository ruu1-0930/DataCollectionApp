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
