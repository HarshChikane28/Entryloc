"""Audit mode (journal entry testing): read-only loaders, a completeness check, 18 tests run in code, and an Excel
working paper. The model only explains flagged entries; it never decides. See docs/specs/audit-mode-and-reconciliation.md.

Naming: this package and its tables (jt_*) say "journals"; the existing hash-chained log is audit.py, called the
"activity log" in this feature, so the two are never confused.
"""
