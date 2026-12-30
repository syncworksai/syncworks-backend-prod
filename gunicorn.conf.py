"""Bounded concurrency for the existing web instance; no hosting upgrade."""
import os

# Preserve the platform worker count; cap per-worker concurrency by default.
# Django closes request-scoped database connections (CONN_MAX_AGE defaults to 0).
worker_class = 'gthread'
threads = 2
# Explicit opt-out for rollback without changing application code.
if os.environ.get('SYNCWORKS_SYNC_WORKER', '').lower() in ('1', 'true'):
    worker_class = 'sync'
    threads = 1
