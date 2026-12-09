import os
from typing import Any

import kopf

from k8s_autoscaler_plugins.base import Node, Nodepool, NodepoolState
from k8s_autoscaler_plugins.providers import create_provider
from k8s_autoscaler_plugins.scheduler import PluginScheduler

ERROR_DELAY = int(os.environ.get("K8S_AUTOSCALER_PLUGINS_ERROR_DELAY", 20))
RETRY_LIMIT = int(os.environ.get("K8S_AUTOSCALER_PLUGINS_RETRY_LIMIT", 5))
PROVIDER_NAME = os.environ.get("K8S_AUTOSCALER_PLUGINS_CLOUD_PROVIDER", "")


@kopf.on.startup()
async def startup_fn(
    settings: kopf.OperatorSettings, memo: kopf.Memo, logger: kopf.Logger, **_: Any
) -> None:
    """
    Setup kopf operator on startup.
    """
    settings.posting.loggers = True  # Log messages posted as Kubernetes events
    settings.persistence.finalizer = (
        "k8s-autoscaler-plugins.jupyter.org/finalizer"  # Override hard-coded default
    )
    provider = create_provider(PROVIDER_NAME, logger=logger)
    await provider.open()
    memo.provider = provider
    memo.plugin_scheduler = PluginScheduler(logger=logger)


# Nodepool allocation target (npat) custom resource


@kopf.on.create("nodepoolallocationtarget")  # type: ignore[arg-type]
@kopf.on.update("nodepoolallocationtarget")  # type: ignore[arg-type]
async def nodepool_allocation(
    spec: kopf.Spec,
    memo: kopf.Memo,
    logger: kopf.Logger,
    k8s_nodes: kopf.Index,
    **kwargs: Any,
) -> dict:
    """Set minimum node count of selected nodepools."""
    # List nodepools that match the node label selector
    label_selector = spec.get("nodepoolSelector", {})
    node_list = await Node.list_node(label_selector=label_selector, index=k8s_nodes)
    nodepool_list = await Nodepool.list_nodepool(
        memo.provider, logger, node_list, label_selector, logger
    )
    npat_status = Nodepool.get_status_list(nodepool_list, NodepoolState.UPDATING.name)
    return npat_status


@kopf.on.delete("nodepoolallocationtarget")  # type: ignore[arg-type]
async def delete_nodepool_allocation(
    spec: kopf.Spec,
    memo: kopf.Memo,
    k8s_nodes: kopf.Index,
    logger: kopf.Logger,
    retries=RETRY_LIMIT,
    **kwargs: Any,
) -> dict | None:
    """Set minimum node count to 0 on delete."""  # TODO: add deleting status?
    label_selector = spec.get("nodepoolSelector", {})
    target_min_node_count = 0
    # List k8s nodepools with node label selector
    node_list = await Node.list_node(label_selector=label_selector, index=k8s_nodes)
    nodepool_list = await Nodepool.list_nodepool(
        memo.provider, logger, node_list, label_selector
    )
    for nodepool in nodepool_list:
        if nodepool.min_node_count != nodepool.target_min_node_count:
            await nodepool.set_min_node_count(target_min_node_count)
            raise kopf.TemporaryError(
                f"[{nodepool.name}] Cloud provider minimum node count target state of {nodepool.min_node_count} not reached",
                delay=ERROR_DELAY,
            )
        else:
            logger.info(
                f"[{nodepool.name}] Cloud provider minimum node count target state of {nodepool.min_node_count} reached"
            )
            npat_status = Nodepool.get_status_list(
                nodepool_list, NodepoolState.READY.name
            )
            return npat_status
    return None


@kopf.index("nodes")
def k8s_nodes(
    body: kopf.Body, labels: kopf.Labels, logger: kopf.Logger, **kwargs: Any
) -> dict | None:
    """
    Keep in-memory index of ready k8s nodes to avoid multiple k8s API calls.
    """
    conditions = body["status"]["conditions"]
    for c in conditions:
        if c["type"] == "Ready":
            if c["status"] == "True":
                return {**labels}
            else:
                pass
        else:
            pass
    return None


@kopf.timer("nodepoolallocationtarget", interval=10)  # type: ignore[arg-type]
async def reconciliation_loop(
    spec: kopf.Spec,
    status: kopf.Status,
    name: str,
    k8s_nodes: kopf.Index,
    memo: kopf.Memo,
    patch: kopf.Patch,
    logger: kopf.Logger,
    retry: int,
    **kwargs: Any,
) -> None:
    """
    Schedules target minimum node count over all plugins and then regularly reconciles:

    1. target minimum node count is equal to cloud provider
    config
    2. target minimum node count is less than or equal to
    current Kubernetes node count.
    """
    # Backoff on npat error
    logger.debug(f"{retry=}")
    if (
        status.get("nodepool_allocation", {}).get("status", "")
        == NodepoolState.ERROR.name
    ):
        raise kopf.PermanentError(
            f"Nodepool allocation target [{name}] in {NodepoolState.ERROR.name} status"
        )
    # Invoke plugin handlers to schedule nodepool target minimum node count
    plugin_scheduler = memo.plugin_scheduler
    label_selector = spec.get("nodepoolSelector", {})
    node_list = await Node.list_node(label_selector=label_selector, index=k8s_nodes)
    logger.debug(f"Node names: {[node.node_name for node in node_list]}")
    current_nodepool_list = await Nodepool.list_nodepool(
        memo.provider, logger, node_list, label_selector, status
    )  # list of current nodepool states before invoking plugins
    target_nodepool_list = []
    for nodepool in current_nodepool_list:
        nodepool.target_min_node_count = (
            plugin_scheduler.schedule_target_min_node_count(nodepool, spec, logger)
        )
        logger.info(
            f"Scheduled target minimum node count={nodepool.target_min_node_count}"
        )
        if not hasattr(nodepool, "target_min_node_count"):
            raise kopf.PermanentError(
                "Target minimum node count could not be determined from plugins."
            )
        else:
            target_nodepool_list.append(
                nodepool
            )  # list of target nodepool states after invoking plugins
    logger.debug(
        "[reconciliation_loop] 1. Reconcile cloud provider with scheduled target min node count"
    )
    for nodepool in target_nodepool_list:
        logger.debug(f"{nodepool.min_node_count=}")
        logger.debug(f"{nodepool.target_min_node_count=}")
        if nodepool.min_node_count == nodepool.target_min_node_count:
            logger.info(
                f"[{nodepool.name}] Cloud provider Minimum node count ({nodepool.min_node_count}) == Target minimum node count ({nodepool.target_min_node_count}) reached"
            )
            state = NodepoolState.READY.name
            npat_status = Nodepool.get_status_list(target_nodepool_list, state)
            patch.status["nodepool_allocation"] = npat_status
        else:
            if retry < RETRY_LIMIT:
                logger.error(f"Attempt {retry}: reconciliation_loop handler")
                await nodepool.set_min_node_count(nodepool.target_min_node_count)
                state = NodepoolState.UPDATING.name
                npat_status = Nodepool.get_status_list(target_nodepool_list, state)
                patch.status["nodepool_allocation"] = npat_status
                raise kopf.TemporaryError(
                    f"[{nodepool.name}] Cloud provider Minimum node count ({nodepool.min_node_count}) != Target minimum node count ({nodepool.target_min_node_count}).",
                    delay=ERROR_DELAY,
                )
            else:
                state = NodepoolState.ERROR.name
                npat_status = Nodepool.get_status_list(target_nodepool_list, state)
                patch.status["nodepool_allocation"] = npat_status
                raise kopf.PermanentError(
                    f"[{nodepool.name}] Reconciliation of target_min_node_count ({nodepool.target_min_node_count}) == cloud provider minimum node count ({nodepool.min_node_count}) timed out after {RETRY_LIMIT} tries."
                )
    logger.debug(
        "[reconciliation_loop] 2. Reconcile target minimum node count is less than or equal to current Kubernetes node count."
    )
    for nodepool in target_nodepool_list:
        if not hasattr(nodepool, "target_min_node_count"):
            raise kopf.PermanentError(
                "Target minimum node count could not be determined from plugins."
            )
        if nodepool.target_min_node_count <= nodepool.current_node_count:
            logger.info(
                f"[{nodepool.name}] Target minimum node count ({nodepool.target_min_node_count}) <= Kubernetes nodes online ({nodepool.current_node_count}) reached"
            )
            npat_status = Nodepool.get_status_list(
                target_nodepool_list, NodepoolState.READY.name
            )
            patch.status["nodepool_allocation"] = npat_status
        else:
            if retry < RETRY_LIMIT:
                npat_status = Nodepool.get_status_list(
                    target_nodepool_list, NodepoolState.UPDATING.name
                )
                patch.status["nodepool_allocation"] = npat_status
                raise kopf.TemporaryError(
                    f"[{nodepool.name}] Target minimum node count ({nodepool.target_min_node_count}) <= Kubernetes nodes online ({nodepool.current_node_count}) not reached",
                    delay=ERROR_DELAY,
                )
            else:
                npat_status = Nodepool.get_status_list(
                    target_nodepool_list, NodepoolState.ERROR.name
                )
                patch.status["nodepool_allocation"] = npat_status
                raise kopf.PermanentError(
                    f"[{nodepool.name}] Reconciliation of target_min_node_count ({nodepool.target_min_node_count}) <= Kubernetes current node count ({nodepool.current_node_count}) timed out after {RETRY_LIMIT} tries."
                )
