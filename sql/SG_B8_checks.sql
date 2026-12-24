-- B8: ELN checks for stage-gate: development check, norms check (G3 item P-3)
-- Tables written only by the ELN API / dashboard (routers/sgchecks.py); the stage-gate script reads the
-- /summary routes (ticket V7). Created with the temporary POST /api/dev/migrate/sg-b8?confirm=yes, as B7.
-- This PC and Cloud Shell have no path to the SQL server: this file is for version control.
-- Idempotent: safe to run more than once.
-- 2026-12-24

USE ELNAnalytics;
GO

IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'sg_dev_check')
BEGIN
    CREATE TABLE sg_dev_check (
        check_id         INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sg_dev_check PRIMARY KEY,
        project_code     NVARCHAR(20)  NOT NULL,
        product_name     NVARCHAR(300) NULL,
        cas_number       NVARCHAR(50)  NULL,
        key_cas          NVARCHAR(MAX) NULL,
        reaction_terms   NVARCHAR(MAX) NULL,
        route_text       NVARCHAR(MAX) NULL,
        suggestion       NVARCHAR(20)  NOT NULL
                         CONSTRAINT CK_sg_dev_check_suggestion CHECK (suggestion IN ('Development', 'Familiarization')),
        evidence_json    NVARCHAR(MAX) NULL,
        confirmed_type   NVARCHAR(20)  NULL
                         CONSTRAINT CK_sg_dev_check_confirmed CHECK (confirmed_type IN ('Development', 'Familiarization')),
        confirmed_by     NVARCHAR(200) NULL,
        confirmed_at     DATETIME2     NULL,
        note             NVARCHAR(MAX) NULL,
        created_by       NVARCHAR(200) NOT NULL,
        created_at       DATETIME2     NOT NULL CONSTRAINT DF_sg_dev_check_created DEFAULT SYSUTCDATETIME(),
        is_deleted       BIT           NOT NULL CONSTRAINT DF_sg_dev_check_deleted DEFAULT 0
    );
END
GO

IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'sg_norms_check')
BEGIN
    CREATE TABLE sg_norms_check (
        check_id          INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sg_norms_check PRIMARY KEY,
        project_code      NVARCHAR(20)   NOT NULL,
        experiment_ids    NVARCHAR(MAX)  NULL,
        tolerance_pct     DECIMAL(5,2)   NOT NULL CONSTRAINT DF_sg_norms_check_tol DEFAULT 10,
        status            NVARCHAR(10)   NOT NULL CONSTRAINT DF_sg_norms_check_status DEFAULT 'Draft'
                          CONSTRAINT CK_sg_norms_check_status CHECK (status IN ('Draft', 'Final')),
        result            NVARCHAR(10)   NULL
                          CONSTRAINT CK_sg_norms_check_result CHECK (result IN ('Pass', 'Fail')),
        product_kg        DECIMAL(18,6)  NULL,
        product_kg_source NVARCHAR(10)   NULL
                          CONSTRAINT CK_sg_norms_check_pkg_src CHECK (product_kg_source IN ('ELN', 'typed')),
        created_by        NVARCHAR(200)  NOT NULL,
        created_at        DATETIME2      NOT NULL CONSTRAINT DF_sg_norms_check_created DEFAULT SYSUTCDATETIME(),
        updated_at        DATETIME2      NULL,
        finalised_by      NVARCHAR(200)  NULL,
        finalised_at      DATETIME2      NULL,
        is_deleted        BIT            NOT NULL CONSTRAINT DF_sg_norms_check_deleted DEFAULT 0
    );
END
GO

IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'sg_norms_line')
BEGIN
    CREATE TABLE sg_norms_line (
        line_id              INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sg_norms_line PRIMARY KEY,
        check_id             INT            NOT NULL
                             CONSTRAINT FK_sg_norms_line_check REFERENCES sg_norms_check (check_id),
        rm_name              NVARCHAR(300)  NULL,
        cas_number           NVARCHAR(50)   NULL,
        final_norm_kg_per_kg DECIMAL(18,6)  NULL,
        eln_mass_mg          DECIMAL(18,4)  NULL,
        eln_volume_ml        DECIMAL(18,4)  NULL,
        density_g_per_ml     DECIMAL(10,4)  NULL,
        actual_kg            DECIMAL(18,6)  NULL,
        actual_kg_source     NVARCHAR(10)   NULL
                             CONSTRAINT CK_sg_norms_line_src CHECK (actual_kg_source IN ('ELN', 'typed')),
        actual_kg_per_kg     DECIMAL(18,6)  NULL,
        deviation_pct        DECIMAL(18,4)  NULL,
        within_tolerance     BIT            NULL
    );
END
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID('sg_dev_check') AND name = 'IX_sg_dev_check_project'
)
BEGIN
    CREATE INDEX IX_sg_dev_check_project ON sg_dev_check (project_code);
END
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID('sg_norms_check') AND name = 'IX_sg_norms_check_project'
)
BEGIN
    CREATE INDEX IX_sg_norms_check_project ON sg_norms_check (project_code);
END
GO
