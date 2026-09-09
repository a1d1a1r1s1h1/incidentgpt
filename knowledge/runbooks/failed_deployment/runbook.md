---
failure_category: failed_deployment
knowledge_version: "2026.09.1"
source_type: runbook
---

# Failed deployment

## Symptoms

Pods stuck in `ImagePullBackOff`, `ErrImagePull`,
`CreateContainerConfigError`, or crash-looping immediately after a
rollout. Error rate or crash rate rises and the rise lines up in time
with a deployment change. A new ReplicaSet exists with pods that never
reach Ready while the previous ReplicaSet's pods keep serving.

## What distinguishes it

Correlation in time with a spec change is the whole signal. Look for
an image tag, replica count, environment, or resource-limit change
inside the incident window, and check whether the failure began after
it rather than before.

`ImagePullBackOff` and `CreateContainerConfigError` are near-conclusive
on their own: the container never started, so nothing about the
workload's runtime behaviour is implicated.

A subtlety worth checking: with the default rolling update strategy a
broken rollout may leave the *old* pods running and healthy. The
service can look fine while the deployment is failing, so absence of
user-visible errors does not rule this out.

## Diagnostic steps

1. Find the deployment or ReplicaSet change in the window and note what
   changed between the previous and current spec.
2. Check whether the new pods ever reached Ready.
3. For image pull failures, confirm the tag exists and the registry is
   reachable.
4. For crash loops after rollout, read the new container's logs -- a
   configuration or migration error usually announces itself there.

## Known remediations

- Roll back to the previous known-good ReplicaSet revision. This is the
  direct fix when the change itself is the cause.
- Correct the image tag or configuration and roll forward when the
  previous revision is also unsuitable.

## Caveats

A rollback restores service but discards whatever the deployment was
meant to deliver. Record what changed before rolling back, or the same
broken change tends to return.
