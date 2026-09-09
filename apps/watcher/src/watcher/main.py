"""Watcher entrypoint: watches Pods/Events/Deployments/ReplicaSets in a
single namespace and persists observed state changes to
k8s_resource_events. Runs each watch in its own thread with its own
DB connection (psycopg connections aren't safe to share across
threads).
"""
from __future__ import annotations

import logging
import os
import threading

from kubernetes import client, config

from watcher import db, watchers

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def main() -> None:
    namespace = os.environ.get("WATCH_NAMESPACE", "demo")

    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()

    v1 = client.CoreV1Api()
    apps_v1 = client.AppsV1Api()

    threads = [
        threading.Thread(
            target=watchers.watch_pods, args=(v1, db.get_connection(), namespace), daemon=True
        ),
        threading.Thread(
            target=watchers.watch_events, args=(v1, db.get_connection(), namespace), daemon=True
        ),
        threading.Thread(
            target=watchers.watch_deployments,
            args=(apps_v1, db.get_connection(), namespace),
            daemon=True,
        ),
        threading.Thread(
            target=watchers.watch_replicasets,
            args=(apps_v1, db.get_connection(), namespace),
            daemon=True,
        ),
    ]
    for t in threads:
        t.start()
    logger.info("watcher started for namespace=%s", namespace)
    for t in threads:
        t.join()


if __name__ == "__main__":
    main()
