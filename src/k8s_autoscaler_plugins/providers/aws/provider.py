from __future__ import annotations

import asyncio
import os
import time
from typing import TYPE_CHECKING

import boto3
import kopf
from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from k8s_autoscaler_plugins.base import Nodepool

from k8s_autoscaler_plugins.const import ERROR_DELAY
from k8s_autoscaler_plugins.providers.base import CloudProvider


def get_region() -> str | None:
    """Return the AWS region. boto3 does not read AWS_REGION, so read it here."""
    return os.environ.get("AWS_REGION") or boto3.session.Session().region_name


def check_config() -> None:
    """Raise ValueError if the AWS configuration is not complete."""
    if not os.environ.get("AWS_EKS_CLUSTER"):
        raise ValueError("AWS_EKS_CLUSTER environment variable is not set.")
    if not get_region():
        raise ValueError("No AWS region is set. Set AWS_REGION or AWS_DEFAULT_REGION.")


class AWSProvider(CloudProvider):
    """Methods for Amazon EKS managed node groups.

    Node group limits apply to all availability zones of a node group, so the zone
    and region arguments are ignored.
    """

    def __init__(
        self, logger: kopf.Logger | None = None, timeout: int = 300, interval: int = 10
    ):
        super().__init__(logger=logger, timeout=timeout, interval=interval)
        check_config()
        self.cluster_name = os.environ["AWS_EKS_CLUSTER"]
        self.region = get_region()

    async def __aenter__(self):
        self.client = await asyncio.to_thread(
            boto3.client, "eks", region_name=self.region
        )
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self.client.close()

    async def _describe_nodegroup(self, name: str) -> dict:
        response = await asyncio.to_thread(
            self.client.describe_nodegroup,
            clusterName=self.cluster_name,
            nodegroupName=name,
        )
        return response["nodegroup"]

    async def get_nodepool(
        self, name: str, zone: str | None = None, region: str | None = None
    ) -> dict:
        """Get non-vendor-specific nodepool config."""
        nodegroup = await self._describe_nodegroup(name)
        scaling = nodegroup["scalingConfig"]
        return {
            "name": name,
            "min_node_count": scaling["minSize"],
            "max_node_count": scaling["maxSize"],
        }

    async def list_nodepool(
        self,
        label_selector: str = "",
        zone: str | None = None,
        region: str | None = None,
    ) -> list[dict]:
        """Convert EKS node group list to vendor-agnostic nodepool list."""
        paginator = self.client.get_paginator("list_nodegroups")
        pages = await asyncio.to_thread(
            lambda: list(paginator.paginate(clusterName=self.cluster_name))
        )
        names = [name for page in pages for name in page["nodegroups"]]
        if label_selector:
            label_selector_value = label_selector.split("=")[1]
            names = [name for name in names if name == label_selector_value]
        return [
            {
                "name": name,
                "zone": None,
                "region": self.client.meta.region_name,
                "label_selector": label_selector,
            }
            for name in names
        ]

    async def wait_update(self, name: str, update: dict) -> None:
        """Wait until a node group update is completed."""
        deadline = time.monotonic() + self.timeout
        while update["status"] in ("InProgress", "Pending"):
            if time.monotonic() > deadline:
                raise kopf.TemporaryError(
                    f"[providers] Update {update['id']} of node group {name} did not complete in {self.timeout}s.",
                    delay=ERROR_DELAY,
                )
            await asyncio.sleep(self.interval)
            response = await asyncio.to_thread(
                self.client.describe_update,
                name=self.cluster_name,
                nodegroupName=name,
                updateId=update["id"],
            )
            update = response["update"]
        if update["status"] != "Successful":
            raise kopf.TemporaryError(
                f"[providers] Update {update['id']} of node group {name} is {update['status']}: {update.get('errors')}",
                delay=ERROR_DELAY,
            )

    async def set_min_node_count(self, nodepool: Nodepool) -> None:
        """Set the minimum size of an EKS managed node group."""
        target_min_node_count = nodepool.target_min_node_count
        scaling = (await self._describe_nodegroup(nodepool.name))["scalingConfig"]
        # EKS accepts minSize == maxSize
        if target_min_node_count > scaling["maxSize"]:
            self.log.error(
                f"[providers] Target minimum node count {target_min_node_count} exceeds maximum node count of {scaling['maxSize']}."
            )  # don't raise a kopf error here otherwise operator.py cannot apply status patch
        elif target_min_node_count != scaling["minSize"]:
            # EKS rejects desiredSize < minSize. When the minimum decreases, keep
            # desiredSize and let the cluster autoscaler remove the nodes.
            scaling_config = {
                "minSize": target_min_node_count,
                "maxSize": scaling["maxSize"],
                "desiredSize": max(scaling["desiredSize"], target_min_node_count),
            }
            try:
                response = await asyncio.to_thread(
                    self.client.update_nodegroup_config,
                    clusterName=self.cluster_name,
                    nodegroupName=nodepool.name,
                    scalingConfig=scaling_config,
                )
            except ClientError as e:
                if e.response["Error"]["Code"] == "ResourceInUseException":
                    # Another update of the node group is in progress. Kopf will retry the handler again on TemporaryError
                    raise kopf.TemporaryError(f"{e}", delay=ERROR_DELAY)
                raise
            await self.wait_update(nodepool.name, response["update"])
            self.log.debug(
                f"Minimum node count {target_min_node_count} request sent to cloud provider."
            )
        else:
            self.log.debug(
                f"Minimum node count is already set to {target_min_node_count}."
            )
