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
  `NotAvailableForSubscription` here, so the node pool is pinned to
  zones 1 and 3 explicitly.

Running 24/7, verified against real pricing (not list price
estimates):

- AKS control plane (`Free` SKU, no SLA): $0
- 2x `Standard_B2als_v2` ($0.0376/hr each): ~$54.90/month pay-as-you-go
- Managed OS disks (2x, default size): a few dollars/month
- One `LoadBalancer` Service for ingress (one shared public IP, not one per service): ~$3-4/month

**The node pool is meant to be scaled to 0 between demo and grading
sessions** -- that is the actual lever that makes the credit last,
since Azure bills compute-hours, not calendar time existing. At even a
couple of hours a day of actual use, the real monthly cost is a small
fraction of the 24/7 figure above. Scaling to 0 does not delete the
cluster, Postgres data (it's in Supabase, not in-cluster), or anything
else; it just stops paying for VMs until you scale back up.

```bash
# Before a demo / grading session:
az aks nodepool scale --resource-group incidentgpt-rg --cluster-name incidentgpt-aks --name default --node-count 2

# After:
az aks nodepool scale --resource-group incidentgpt-rg --cluster-name incidentgpt-aks --name default --node-count 0
```

If `Standard_B2als_v2`'s 4GB/node proves too tight once Chaos Mesh and
the full demo app are actually scheduled (AKS system pods alone have
real overhead), the fallback is `Standard_B2as_v2` (2 vCPU / 8GB AMD,
$0.0752/hr, ~$109.80/month at 2 nodes) -- change `node_vm_size` in
`main.tf` and re-apply; Terraform will replace the node pool, not the
whole cluster.

## Build order

1. `terraform init && terraform plan` in this directory -- review what
   it would create before anything is billed.
2. `terraform apply` -- this is the step that starts costing money;
   confirmed with the user before running it for real.
3. `az aks get-credentials ...` (printed as a Terraform output) to get
   a kubeconfig context for the new cluster, alongside the existing
   local one -- `kubectl config get-contexts` to switch between them.
4. Install Chaos Mesh via the same Helm chart `infra/kubernetes`
   already uses.
5. Point the backend's Prometheus client at Grafana Cloud's
   `remote_write` endpoint instead of an in-cluster Prometheus.
6. Point the backend's `DATABASE_URL` at the Supabase connection
   string and run `infra/postgres/migrations` against it.
7. Deploy the demo app, Watcher, and IncidentGPT Core manifests
   (same manifests as local, different cluster).
8. Set up the Cloudflare Tunnel from the laptop running Ollama to a
   stable hostname the cloud backend's `OllamaProvider` can reach.
9. Connect the Lovable project to this repo's frontend path and point
   it at the AKS ingress's public URL.

Steps 4-9 are tracked as they're built; this file is the plan, not a
claim that all of it already exists.
