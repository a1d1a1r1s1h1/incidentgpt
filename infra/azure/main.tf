# Cloud-hosted AKS cluster for a reachable IncidentGPT demo.
#
# Deliberately separate from infra/kubernetes (the local kind cluster),
# which remains the primary dev environment -- this is an additional,
# optional path to make the console reachable from the internet for
# Lovable's frontend, not a replacement.
#
# Sized for a capstone's "Azure for Students" credit, not production:
# free-tier control plane (no SLA) and B-series burstable nodes. The
# cluster is meant to be STOPPED between demo/grading sessions
# (`az aks stop`, see infra/azure/README.md) -- a system node pool cannot
# be scaled to 0 -- since compute-hours, not calendar time, is what
# spends the credit.

terraform {
  required_version = ">= 1.5"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 3.100"
    }
  }
}

provider "azurerm" {
  features {}
}

variable "location" {
  type        = string
  default     = "westus3"
  description = "This subscription's \"Allowed resource deployment regions\" policy only permits southcentralus, northcentralus, westus3, canadacentral, mexicocentral -- eastus (the usual default) is blocked here."
}

variable "node_count" {
  type        = number
  default     = 2
  description = "2 is the minimum that keeps the Pod -> Node topology story meaningful. Do not set 0: the default node pool is a system pool, which AKS requires to have at least one node. Park the cluster between sessions with `az aks stop` instead."
}

variable "node_vm_size" {
  type        = string
  default     = "Standard_B2als_v2"
  description = "2 vCPU / 4GB, AMD, burstable -- the original plan (Standard_B1ms) isn't offered in westus3 at all; this is the cheapest v2 B-series size actually available here at $0.0376/hr ($27.45/mo per node, 24/7). Standard_B2as_v2 (8GB, ~$0.0752/hr) is the fallback if 4GB proves too tight."
}

variable "node_zones" {
  type        = list(string)
  default     = null
  description = "null = not zonal: Azure places the nodes wherever it has capacity. Zone 2 is NotAvailableForSubscription for every B-series v2 size checked in westus3, so pinning [\"1\", \"3\"] was the original plan, but on 2026-11-12 that failed at apply time with ZonalAllocationFailed (no Standard_B2als_v2 capacity in the pinned zones). Pin zones again only if you need zone spread and have checked capacity."
}

resource "azurerm_resource_group" "incidentgpt" {
  name     = "incidentgpt-rg"
  location = var.location
}

resource "azurerm_kubernetes_cluster" "incidentgpt" {
  name                = "incidentgpt-aks"
  location            = azurerm_resource_group.incidentgpt.location
  resource_group_name = azurerm_resource_group.incidentgpt.name
  dns_prefix          = "incidentgpt"
  sku_tier            = "Free" # no SLA -- fine for a demo, not production

  # AKS (1.36) enables the OIDC issuer on its own. Stated here so
  # `terraform plan` shows no drift instead of proposing to turn it off.
  oidc_issuer_enabled = true

  default_node_pool {
    name       = "default"
    node_count = var.node_count
    vm_size    = var.node_vm_size
    zones      = var.node_zones

    # AKS's own default surge, stated for the same reason as above.
    upgrade_settings {
      max_surge = "10%"
    }

    # Autoscaling is deliberately off: a demo that's meant to be stopped
    # by hand between sessions doesn't want the autoscaler quietly
    # adding nodes and spending credit unattended.
  }

  identity {
    type = "SystemAssigned"
  }

  tags = {
    project = "incidentgpt"
    purpose = "capstone-cloud-demo"
  }
}

output "cluster_name" {
  value = azurerm_kubernetes_cluster.incidentgpt.name
}

output "resource_group" {
  value = azurerm_resource_group.incidentgpt.name
}

output "kube_config_command" {
  value = "az aks get-credentials --resource-group ${azurerm_resource_group.incidentgpt.name} --name ${azurerm_kubernetes_cluster.incidentgpt.name}"
}
