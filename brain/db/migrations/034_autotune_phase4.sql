-- Phase 4 autotune schema is bootstrapped in AutotuneStore._bootstrap_phase4_schema.
-- This migration stays intentionally non-destructive so existing local SQLite
-- databases that were partially upgraded via earlier Phase 4 code paths do not
-- fail with duplicate-column errors during startup migrations.
SELECT 1;
