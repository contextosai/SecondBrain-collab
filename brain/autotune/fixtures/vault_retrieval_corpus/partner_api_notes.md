# Partner API Notes

The partner API migration is owned by Rakesh on the platform team.
Partner-facing HTTP requests use a 2.5 second timeout budget with a single retry on idempotent operations.
Migration cutover depends on the backup restore drill passing in staging.
