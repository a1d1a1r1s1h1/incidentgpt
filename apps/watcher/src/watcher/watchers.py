"""Streams Kubernetes watch events for Pods/Events/Deployments/
ReplicaSets in a single namespace and persists mapped rows via
db.insert_row. Each function is meant to run in its own thread (see
main.py) and auto-reconnects on stream errors -- the K8s watch API
periodically closes long-lived connections and this is the expected
way to handle that, not a failure condition worth crashing over.
"""
from __future__ import annotations

import logging
import time

import psycopg
from kubernetes import client, watch

from watcher import db, mapping, trigger

logger = logging.getLogger(__name__)

_RECONNECT_DELAY_SECONDS = 2


def watch_pods(v1: client.CoreV1Api, conn: psycopg.Connection, namespace: str) -> None:
    w = watch.Watch()
    while True:
        try:
            for event in w.stream(v1.list_namespaced_pod, namespace=namespace):
                row = mapping.pod_to_row(event["type"], event["object"].to_dict())
                db.insert_row(conn, row)
                trigger.maybe_send_trigger(row)
        except Exception:
            logger.exception("pod watch stream failed, reconnecting")
            time.sleep(_RECONNECT_DELAY_SECONDS)


def watch_events(v1: client.CoreV1Api, conn: psycopg.Connection, namespace: str) -> None:
    w = watch.Watch()
    while True:
        try:
            for event in w.stream(v1.list_namespaced_event, namespace=namespace):
                row = mapping.event_to_row(event["type"], event["object"].to_dict())
                if row is not None:
                    db.insert_row(conn, row)
                    trigger.maybe_send_trigger(row)
        except Exception:
            logger.exception("event watch stream failed, reconnecting")
            time.sleep(_RECONNECT_DELAY_SECONDS)


def watch_deployments(apps_v1: client.AppsV1Api, conn: psycopg.Connection, namespace: str) -> None:
    w = watch.Watch()
    while True:
        try:
            for event in w.stream(apps_v1.list_namespaced_deployment, namespace=namespace):
                row = mapping.deployment_to_row(event["type"], event["object"].to_dict())
                db.insert_row(conn, row)
        except Exception:
            logger.exception("deployment watch stream failed, reconnecting")
            time.sleep(_RECONNECT_DELAY_SECONDS)


def watch_replicasets(apps_v1: client.AppsV1Api, conn: psycopg.Connection, namespace: str) -> None:
    w = watch.Watch()
    while True:
        try:
            for event in w.stream(apps_v1.list_namespaced_replica_set, namespace=namespace):
                row = mapping.replicaset_to_row(event["type"], event["object"].to_dict())
                db.insert_row(conn, row)
        except Exception:
            logger.exception("replicaset watch stream failed, reconnecting")
            time.sleep(_RECONNECT_DELAY_SECONDS)
