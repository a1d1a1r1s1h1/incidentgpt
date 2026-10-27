"""Incident memory (ADR-011): every concluded remediation attempt becomes a case, and recurrences are recalled.

    cases       a concluded attempt as a case record (pure: the incident and its events in, a record out)
    repository  the SQL for cases and the pattern rollup
    service     writing a case in the outcome's transaction, and reconciling any that are missing
    recall      "seen before" for the operator, and similar cases for the AI's prompt
    review      confirming, reviewing and disputing a case (facts are never edited)

There is no switch for any of it: recording cannot be skipped and recall cannot be turned off.
"""
