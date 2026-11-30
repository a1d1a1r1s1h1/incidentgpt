# ADR-008: Approving a remediation from the hosted frontend

## Status
Proposed (2026-10-22). Nothing in this ADR is built. The hosted app stays read-only until it is accepted,
implemented and reviewed. Planned for Sprint 5 (security hardening), not for the M2 gate.

**Scope (2026-11-30).** The Project Manager reports that the Project Sponsor approved the scope change this design
depends on: a closed group of named operators who sign in, see incidents and approve fixes (the charter's Table 12
excludes this unless the sponsor approves it). The sponsor's name, the date, the form of the approval and the written
one-line confirmation, which is the charter's record of a scope change, are still to be added. This changes the
scope, not this ADR's status: the design stays Proposed and nothing is built, and it must still verify the approver's
identity before the hosted app can approve anything (finding F3 in `docs/security/security-review.md`).

## Context
- **Approving is only possible in the backend console today.** The Approve button (and "Verify now") exist
  only in the backend's own console (`/ui/incidents/{id}`), on the laptop, behind one operator login. The
  approver recorded on the incident is whatever name is typed into the form (`actor` in `api/ui.py`): a
  claim, not a verified identity.
- **The hosted app is read-only by design.** The Lovable app's server functions call a restricted gateway that
  has six GET routes and no write route, through a public tunnel. The API already has an `approve` token scope
  (`api/service_auth.py`), reserved and unused, and says outright that the caller's `X-IncidentGPT-Actor`
  header is "a CLAIM ... nothing may authorize on it" until the human's own signed token is verified.
- **The owner wants to approve from the hosted app** (2026-10-22: "why are we having localhost?"). Approving
  restarts a pod in the `demo` namespace, so this would be the first action reachable from the public internet
  that changes the cluster.
- **Constraints.** Remediation is human-approved, policy-gated and bounded to a closed action catalogue
  ([ADR-005](005-human-approved-remediation.md)). A quick tunnel has a random address and no access control
  beyond the gateway's token and lockout. The M2 gate has no remediation in it.

## Decision
Build hosted approval only as a **separate, off-by-default, narrowly scoped path with all of the controls
below**; if one cannot be built, hosted approval is not built.

1. **Verified human identity, decided by the backend.** The hosted app forwards the operator's Supabase access
   token in a dedicated header. The backend verifies the signature (the project's JWKS), issuer, audience,
   expiry and **verified email**, then checks the email against its own allowlist
   (`INCIDENTGPT_APPROVER_EMAILS`). The recorded `actor_id` is the verified email from the token, never a form
   field or the actor header. No valid token is a 401; not on the allowlist is a 403.
2. **Bound to the exact plan.** The request carries the incident id and a **plan hash** of the plan and policy
   decision the person saw. The backend recomputes both when it is asked and refuses (409) if the hash
   differs or the policy now denies: no approving a stale or different action.
3. **Two steps, single use, short lived.** The UI first asks for a challenge; the backend returns a nonce
   bound to {incident, plan hash, user}, valid for two minutes and usable once. The approve call must present
   it, so a replay, a double click, or a compromised page triggering an approval on its own is rejected. (The
   server-to-server path has no cookies, so classic CSRF does not apply; the nonce covers replay and the
   confused-deputy case.)
4. **A separate token and route.** A distinct `approve`-scope service token held only by the Worker. The gateway
   gains exactly two POST routes (challenge, approve) with strict body schemas and still has no route for
   anything else; `/internal` stays unreachable. The `read` token cannot approve.
5. **Rate limits.** Per verified user and per address, reusing the gateway's lockout, plus the policy engine's
   existing cap on attempts per incident.
6. **Transport: not a quick tunnel.** A named tunnel behind Cloudflare Access with a service token, so
   unauthenticated requests are stopped at Cloudflare. (Needs a domain on Cloudflare; the guide is in
   [hosted-frontend.md](../hosted-frontend.md), "A stable address".)
7. **A kill switch.** `INCIDENTGPT_HOSTED_APPROVE=on` must be set in Core and in the gateway. Default off: the
   routes answer 404 and the app shows no button.
8. **Audit.** Every challenge, approval, rejection and refusal is an `incident_events` row with the verified
   actor, the source (`hosted`) and the plan hash.
9. **The UI.** A confirm step that states the action, target, risk and who is approving ("Approving as
   adkumar@clarku.edu"); the button appears only for allowlisted operators; there is no auto-approve.
10. **Reviewed before it is enabled.** Threat-model tests (a forged actor header, an expired or foreign-issuer
    token, an unverified email, a replayed nonce, a changed plan, the rate limit, the kill switch off) and a
    security review before merge. First enabled with execution recording only (the approval is stored, nothing
    runs), then live for `restart_pod` only.

## Alternatives considered
- **Keep approving in the backend console only (today).** Safest and no new exposure, but approval needs the
  laptop and the hosted app can never complete the loop. It stays the default and the fallback until this ADR
  is accepted and built.
- **Approve through the gateway with the shared token and the actor header.** Rejected: any holder of the
  token could forge the actor, and the existing code says nothing may authorize on that header.
- **Move the whole operator console to the cloud.** Out of scope; the AKS deployment is a later sprint.
- **Chat-based approval (for example Slack).** Possible later; it needs the same identity verification and a
  new integration.

## Consequences
- **Easier:** one place to see and act on an incident; the recorded approver is verifiable.
- **Harder:** Core and the gateway gain a write path and a token verifier (JWKS URL, issuer, audience to
  configure); a named tunnel with Access needs a domain; the frontend sends the user's token and the plan
  hash and its server client gains the Access headers.
- **Risk accepted:** an internet-reachable action that changes the cluster, bounded by verified allowlisted
  people, the closed action catalogue, the policy engine, rate limits, the kill switch and the audit trail.
- **How we will know it was wrong:** any approval whose recorded actor is not an allowlisted verified email;
  any approval executed against a plan the person did not see; a refusal that was not logged. Turn the kill
  switch off first, then investigate.
