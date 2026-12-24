-- B7: Process review log (PDR queries and demo-batch observations) for stage-gate item P-3
-- Run on ELL-VM against the ELNAnalytics database via the App Service SSH session
-- (az webapp ssh into eln-api-covvalent, then pyodbc), the same way AIE-406 was applied.
-- This PC and Cloud Shell have no path to the SQL server: this file is for version control.
-- Idempotent: safe to run more than once.
-- 2026-12-24

USE ELNAnalytics;
GO

IF NOT EXISTS (SELECT 1 FROM sys.tables WHERE name = 'sg_review_log')
BEGIN
    CREATE TABLE sg_review_log (
        review_id        INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_sg_review_log PRIMARY KEY,
        project_code     NVARCHAR(20)  NOT NULL,
        source           NVARCHAR(20)  NOT NULL
                         CONSTRAINT CK_sg_review_log_source CHECK (source IN ('PDR', 'Demo batch')),
        pdr_revision     INT           NULL,
        step_no          INT           NULL,
        step_text        NVARCHAR(500) NULL,
        entry            NVARCHAR(MAX) NOT NULL,
        deviation        BIT           NOT NULL CONSTRAINT DF_sg_review_log_deviation DEFAULT 0,
        comments         NVARCHAR(MAX) NULL,
        next_step        NVARCHAR(MAX) NULL,
        rd_change_needed BIT           NOT NULL CONSTRAINT DF_sg_review_log_rd_change DEFAULT 0,
        rd_response      NVARCHAR(MAX) NULL,
        change_made      NVARCHAR(MAX) NULL,
        status           NVARCHAR(10)  NOT NULL CONSTRAINT DF_sg_review_log_status DEFAULT 'Open'
                         CONSTRAINT CK_sg_review_log_status CHECK (status IN ('Open', 'Closed')),
        raised_by        NVARCHAR(200) NOT NULL,
        answered_by      NVARCHAR(200) NULL,
        closed_by        NVARCHAR(200) NULL,
        created_at       DATETIME2     NOT NULL CONSTRAINT DF_sg_review_log_created DEFAULT SYSUTCDATETIME(),
        updated_at       DATETIME2     NULL,
        closed_at        DATETIME2     NULL,
        is_deleted       BIT           NOT NULL CONSTRAINT DF_sg_review_log_deleted DEFAULT 0
    );
END
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID('sg_review_log') AND name = 'IX_sg_review_log_project_status'
)
BEGIN
    CREATE INDEX IX_sg_review_log_project_status ON sg_review_log (project_code, status);
END
GO
