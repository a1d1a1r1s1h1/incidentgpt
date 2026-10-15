"""A restricted, read-only gateway in front of the IncidentGPT API.

It runs on the operator's machine (not in the cluster) and is the only thing a public
tunnel exposes, so the hosted frontend can read incidents without the API, its
`/internal/*` routes, its console or any write route ever being reachable from the
internet. See docs/hosted-frontend.md.
"""
