# Cloud-hosted AKS cluster for a reachable IncidentGPT demo.
#
# Deliberately separate from infra/kubernetes (the local kind cluster),
# which remains the primary dev environment -- this is an additional,
# optional path to make the console reachable from the internet for
# Lovable's frontend, not a replacement.
#
# Sized for a capstone's "Azure for Students" credit, not production:
# free-tier control plane (no SLA) and B-series burstable nodes. The
# node pool is meant to be scaled to 0 between demo/grading sessions --
# see infra/azure/README.md -- since compute-hours, not calendar time,
# is what spends the credit.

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
  description = "2 is the minimum that keeps the Pod -> Node topology story meaningful; 0 parks the cluster between sessions without deleting it."
}

variable "node_vm_size" {
  type        = string
  default     = "Standard_B2als_v2"
  description = "2 vCPU / 4GB, AMD, burstable -- the original plan (Standard_B1ms) isn't offered in westus3 at all; this is the cheapest v2 B-series size actually available here at $0.0376/hr ($27.45/mo per node, 24/7). Standard_B2as_v2 (8GB, ~$0.0752/hr) is the fallback if 4GB proves too tight."
}

variable "node_zones" {
  type        = list(string)
  default     = ["1", "3"]
  description = "Zone 2 is NotAvailableForSubscription for every B-series v2 size checked in westus3 -- pinned away from it explicitly rather than letting AKS pick and fail at apply time."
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

  default_node_pool {
    name       = "default"
    node_count = var.node_count
    vm_size    = var.node_vm_size
    zones      = var.node_zones
    # Autoscaling is deliberately off: a demo that's meant to be scaled
    # to 0 by hand between sessions doesn't want the autoscaler quietly
    # bringing nodes back and spending credit unattended.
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
