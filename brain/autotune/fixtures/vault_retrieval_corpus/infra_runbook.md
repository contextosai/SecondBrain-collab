# Infrastructure Runbook

The backup restore drill runs every Saturday at 09:00 UTC.
Engineers must validate the restore snapshot, service health checks, and recovery timing after each drill.
Timeout tuning for internal services should not exceed the budget defined in service-specific notes.
