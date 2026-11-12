# Cloud-hosted path (Azure / AKS)

This is an **additional**, optional deployment target so the console is
reachable from the internet for Lovable's hosted frontend. It does not
replace `infra/kubernetes` (the local kind cluster), which remains the
primary dev/demo environment and the one every other doc in this repo
assumes unless stated otherwise.

## What runs where

| Component | Local (kind) | Cloud (this) |
|---|---|---|
| Kubernetes | kind, 3 nodes, free | AKS (westus3), free-tier control plane + 2x Standard_B2als_v2 nodes |
| Postgres | in-cluster | Supabase (free tier) |
| Metrics/Logs/Traces | in-cluster kube-prometheus-stack + Loki + Tempo | Grafana Cloud (free tier), via `remote_write` |
| Chaos Mesh | in-cluster | in-cluster (same Helm chart) |
| Demo app (checkout/inventory/payment/loadgen) | in-cluster | in-cluster |
| LLM (Ollama, qwen2.5:7b) | local, port-forwarded | **still local** — reached via a Cloudflare Tunnel, not re-hosted |

The LLM is the one piece that stays on your laptop regardless: a
cloud GPU large enough to run this model is not realistic at this
budget, and the design's whole point was zero-cost local inference.
Reaching it from the cloud cluster means the tunnel (and your laptop)
need to be up whenever the live reasoning paths are being demoed --
the dashboard's non-LLM data (incidents, services, pods, metrics) does
not depend on this and stays reachable regardless.

## Cost and credit discipline

Sized against a $100 Azure for Students credit, of which ~$80
remained when this was built. Two things turned out to not be the
defaults assumed at first and were corrected after checking the real
subscription before applying anything:

- This subscription's "Allowed resource deployment regions" policy
  blocks `eastus` (the usual default); allowed regions are
  `southcentralus`, `northcentralus`, `westus3`, `canadacentral`,
  `mexicocentral`. `westus3` was chosen since the subscription already
  has a resource there.
- `Standard_B1ms` (the original size pick) is not offered in `westus3`
  at all -- Azure Retail Prices API confirms the real available,
  cheapest-adequate size there is `Standard_B2als_v2` (2 vCPU / 4GB,
  AMD, $0.0376/hr), and that size's availability zone 2 is
  `NotAvailableForSubscription` here, so the node pool was first pinned
  to zones 1 and 3 explicitly.
- Pinning zones 1 and 3 then failed at `apply` time on 2026-11-12 with
  `ZonalAllocationFailed` (Azure had no `Standard_B2als_v2` capacity in
  those zones). Nothing was billed (no VM was ever allocated); the empty
  failed cluster was deleted and re-created with `node_zones = null`, i.e.
  not zonal, which is now the default in `main.tf`.

Running 24/7, verified against real pricing (not list price
estimates):

- AKS control plane (`Free` SKU, no SLA): $0
- 2x `Standard_B2als_v2` ($0.0376/hr each): ~$54.90/month pay-as-you-go
- Managed OS disks (2x, default size): a few dollars/month
- One `LoadBalancer` Service for ingress (one shared public IP, not one per service): ~$3-4/month

**The cluster is meant to be STOPPED between demo and grading sessions**
-- that is the actual lever that makes the credit last, since Azure
bills compute-hours, not calendar time existing. At even a couple of
hours a day of actual use, the real monthly cost is a small fraction of
the 24/7 figure above. (An earlier version of this README said to scale
the node pool to 0. That does not work: the default node pool is a
*system* pool, and AKS requires a system pool to keep at least one
node.) `az aks stop` powers the VMs off without deleting the cluster or
its configuration; on 2026-11-12 a stopped cluster showed
`powerState: Stopped`, and the node resource group held only a scale set
with zero instances, a load balancer, a virtual network and a network
security group -- no VM, disk or public IP, so effectively no charge.

```bash
# Before a demo / grading session (took about 5 minutes on 2026-11-12; the VMs are
# recreated, so the nodes come back Ready with new names):
az aks start --resource-group incidentgpt-rg --name incidentgpt-aks

# After:
az aks stop --resource-group incidentgpt-rg --name incidentgpt-aks
```

Pods are rescheduled when the cluster starts again, so keep anything
that must survive in a PersistentVolume or an external database, not on
a node.

If `Standard_B2als_v2`'s 4GB/node proves too tight once Chaos Mesh and
the full demo app are actually scheduled (AKS system pods alone have
real overhead), the fallback is `Standard_B2as_v2` (2 vCPU / 8GB AMD,
$0.0752/hr, ~$109.80/month at 2 nodes) -- change `node_vm_size` and
re-apply. `terraform plan` shows that change as an in-place update of
the cluster (checked 2026-11-12, not applied); the azurerm provider may
ask for `temporary_name_for_rotation` on the default node pool when it
rotates the pool.

## Build order

1. ✅ `terraform init && terraform plan` in this directory -- reviewed
   before anything is billed. Caught two real problems this way before
   they became a failed `apply`: `eastus` is blocked by this
   subscription's region policy (`westus3` is used instead), and
   `Standard_B1ms` isn't offered in `westus3` at all
   (`Standard_B2als_v2` is used instead, verified against the Azure
   Retail Prices API).
2. ✅ `terraform apply` -- run on 2026-11-12 (the step that starts
   costing money). The first attempt failed with `ZonalAllocationFailed`
   (see above); the second, with zones unset, created
   `incidentgpt-rg` + `incidentgpt-aks` in about 6 minutes: Kubernetes
   1.36, 2 nodes Ready, all system pods Running. Nothing is deployed on
   it yet, and it was **stopped** straight afterwards (`az aks stop`) so
   it doesn't bill while idle. Keep the Terraform state somewhere safe
   and outside the repo (it is gitignored here): without it you cannot
   `terraform destroy`. The 2026-11-12 run used a separate folder,
   `Z:\incidentgpt-workspace\azure-deploy`, holding a copy of `main.tf`
   and its lock file, so that no repo checkout ever owns the state.
3. ✅ Credentials: `az aks get-credentials ...` (printed as a Terraform
   output). Write them to their own file with `--file <path>` and point
   `KUBECONFIG` at it for one command at a time. Without `--file` the
   command merges into `~/.kube/config` **and switches the current
   context to the cloud cluster**, which would silently redirect every
   plain `kubectl` (and the local console's port-forwards) away from the
   kind cluster the backend runs on. The file holds cluster-admin
   credentials: never commit or share it.
4. ✅ Chaos Mesh Helm values prepared (`chaos-mesh-values.yaml` in this
   directory) -- same chart as `infra/kubernetes`'s local install, with
   AKS-specific reasoning about the containerd socket path and why the
   kind-only control-plane tolerations are harmless no-ops here. Not
   yet installed for real (blocked on step 2 -- no cluster to install
   into).
5. ✅ Backend code is ready: `PrometheusClient`/`LokiClient`/
   `TempoClient` now support HTTP Basic Auth (Grafana Cloud requires
   it; the in-cluster stores this project talks to locally do not),
   via `{PROMETHEUS,LOKI,TEMPO}_BASIC_AUTH_USER`/`_PASSWORD` env vars,
   unset by default. **Still needed from you:** a free Grafana Cloud
   account (grafana.com) to get the actual hosted URLs + an API key
   for those env vars -- account creation isn't something I can do.
6. ⬜ Point the backend's `DATABASE_URL` at a Supabase connection
   string and run `infra/postgres/migrations` against it. Checked the
   actual schema first: no `pgvector` dependency exists in this
   project's real implementation (the RAG corpus is an in-memory
   Python index, not Postgres-backed, despite ADR-003's original
   plan) -- the only extension used is `pgcrypto`, which Supabase
   supports natively. Low-risk migration, **blocked on you creating a
   free Supabase account** (supabase.com) and a project to get the
   connection string.
7. ⬜ Deploy the demo app, Watcher, and IncidentGPT Core manifests.
   **Found a real gap preparing this:** the local manifests use image
   `incidentgpt/core:local`, built and sideloaded straight into kind's
   nodes via `kind load docker-image` -- kind-only tooling with no AKS
   equivalent. AKS nodes must pull from an actual registry. Recommended:
   GitHub Container Registry (ghcr.io) over Azure Container Registry,
   since ACR's cheapest tier is a real recurring ~$5/month and ghcr.io
   is free -- the tradeoff is that the images themselves would need to
   be public (this repo's *source* stays private either way; built
   container images are a different, lower-stakes artifact, but
   flagging the distinction rather than deciding it silently). The
   Service also needs to change from the local ClusterIP to
   `type: LoadBalancer` for a public IP -- prepared as
   `incidentgpt-core-service.yaml` in this directory, applied over the
   base manifest's Service. (Blocked on step 2 and on deciding the
   registry/visibility tradeoff above.)
8. ✅ `cloudflared` installed locally (`cloudflared --version` to
   confirm). Config template prepared
   (`cloudflared-config.yml.template`, gitignored once filled in with
   a real tunnel ID). **Still needed from you:** a free Cloudflare
   account and `cloudflared tunnel login` -- both require you
   personally, not something I can do on your behalf.
9. ⬜ Connect the Lovable project to this repo's frontend path and
   point it at the AKS ingress's public URL. **Still an open
   question:** whether "Lovable hosts its own frontend calling the
   backend's JSON APIs" (real new engineering -- those APIs don't
   exist yet, the backend returns full HTML pages) or "Lovable's URL
   just points at the existing server-rendered console" (much
   smaller) is what's wanted here -- not yet decided.

So: everything free and account-independent is done. What's left needs
either your explicit go-ahead to spend (step 2), or three free account
sign-ups only you can do (steps 5, 6, 8), or a scope decision (step 9).

## Deploying IncidentGPT onto the cluster (what actually ran on 2026-11-12)

Steps 5-7 above describe the original plan (Supabase, Grafana Cloud, a
public Service). What was deployed instead is the **in-cluster** variant,
the same stack as `docs/running-locally.md`: Postgres, Prometheus,
Loki, Tempo and Chaos Mesh all run on the two nodes, Core stays private,
and no account other than Azure was needed. Memory ended at 71-74% on the
two 4 GB nodes, so there is little headroom. Every `kubectl` / `helm`
call below names the cluster's own kubeconfig file (`--kubeconfig`), never
the default context (see step 3).

1. **Registry** (billable, Basic is about $5/month), then let the cluster
   pull from it with its own identity (no passwords):

   ```bash
   az acr create -g incidentgpt-rg -n <registry> --sku Basic -l westus3 --admin-enabled false
   az aks update -g incidentgpt-rg -n incidentgpt-aks --attach-acr <registry>
   ```

   The registry is created with `az`, not Terraform, so `terraform destroy`
   leaves it behind: remove it with `az acr delete -g incidentgpt-rg -n <registry>`.
2. **Images.** `az acr build` works on the student subscription and needs
   no local Docker. Five images (tag them anything; `aks1` was used):

   ```bash
   az acr build -r <registry> -t incidentgpt/core:aks1 apps/core/incidentgpt
   az acr build -r <registry> -t incidentgpt/watcher:aks1 apps/watcher
   for svc in checkout inventory payment; do
     az acr build -r <registry> -t incidentgpt-demo/$svc:aks1 infra/demo-app/$svc
   done
   ```

   The demo Dockerfiles used to fail here (`COPY app.py tracing.py .`: the
   classic builder wants a trailing `/` with several sources); fixed. On
   Windows `az acr task logs` crashes with a cp1252 `UnicodeEncodeError`:
   pass `--no-logs` and check `az acr task list-runs`, or fetch a run's
   log through the REST API (`listLogSasUrl`).
3. **Secrets, then manifests.** First create the Secrets (no credential is
   committed; the Postgres, Core, Watcher and Grafana pods do not start
   without them):

   ```powershell
   scripts\k8s\create-secrets.ps1 -Kubeconfig <the AKS kubeconfig> -ShowOperatorPassword
   ```

   Then the manifests. They say `image: incidentgpt/core:local` (the kind
   images). Rewrite each to `<registry>.azurecr.io/<repo>:aks1` in
   temporary copies and apply those; the repo manifests stay as they are.
   Postgres first (`infra/postgres/k8s/postgres.yaml`), then migrate through
   a temporary port-forward (`DATABASE_URL=... python infra/postgres/migrate.py`),
   then `infra/demo-app/k8s/` (apply `namespace.yaml` first), then
   `apps/core/incidentgpt/k8s/` and `apps/watcher/k8s/`. Storage uses the
   cluster's default managed-disk class.
4. **Observability and Chaos Mesh**, with the chart versions pinned in
   `docs/running-locally.md` §2-3, but Chaos Mesh with
   `infra/azure/chaos-mesh-values.yaml` (the containerd socket path was
   confirmed: StressChaos injects fine on AKS). Then the alert rules and
   the Alertmanager route from §6. Loki needs its caches off on nodes this
   small (`infra/observability/loki-values.yaml` does that now).
5. **Logs to the Lovable triage beta** (optional): the header of
   `infra/azure/fluent-bit-values.yaml` has the commands. The token comes
   from a Secret, never from a file.
6. **Reaching Core.** Keep it **private** (ClusterIP) and use
   `kubectl port-forward svc/incidentgpt-core 8000:8000`. Do not apply
   `incidentgpt-core-service.yaml` (public `LoadBalancer`): the console is
   one shared account over plain HTTP, so it needs TLS and per-person
   authentication first (see `docs/security/security-review.md`, F7). The
   `/internal/*` routes now need `INCIDENTGPT_INTERNAL_TOKEN` and the
   credentials come from Secrets, but that does not make the console safe
   to expose. The manifest default is rules mode; switch to AI
   diagnosis with
   `kubectl set env deploy/incidentgpt-core INCIDENTGPT_DIAGNOSIS_MODE=ai`
   and run the AI worker against a port-forward to the cluster's Postgres.

Checked end to end on 2026-11-12: with all of the above running, the
100 MB memory fault on `payment` OOM-killed the pod within about 4 seconds,
the Watcher opened an incident, and the AI diagnosed `memory_exhaustion`
(confidence 0.95, grounded) about 3 minutes after injection.
