import os

import kopf
import pytest

from k8s_autoscaler_plugins.base import NodepoolState
from k8s_autoscaler_plugins.operator import (
    delete_nodepool_allocation,
    k8s_nodes,
    nodepool_allocation,
    reconciliation_loop,
)

from .conftest import logger


class TestOperator:

    npat_name = "test-npat"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "test_input, test_output",
        [
            ([0, "cloud.google.com/gke-nodepool=test-pool-1"], "test-pool-1"),
            ([1, "cloud.google.com/gke-nodepool=test-pool-2"], "test-pool-2"),
        ],
    )
    async def test_nodepool_allocation(
        self,
        fixture_memo,
        fixture_provider,
        fixture_node_index_1,
        test_input,
        test_output,
    ):
        """Test parametrized input returns parametrized output."""
        spec = {
            "nodepoolSelector": test_input[1],
            "plugins": {"always_on": {"minimum": test_input[0]}},
        }  # TODO: spec.plugins subject to change
        fixture_memo.provider = fixture_provider
        status = await nodepool_allocation(
            spec=spec, memo=fixture_memo, logger=logger, k8s_nodes=fixture_node_index_1
        )
        assert status["name"][0] == test_output

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "test_input, test_output",
        [
            (
                {
                    "min_node_count": 0,
                    "nodepoolSelector": "cloud.google.com/gke-nodepool=test-pool-1",
                    "name": "test-pool-1",
                },
                {"status": NodepoolState.READY.name, "raises": False},
            ),
            (
                {
                    "min_node_count": 1,
                    "nodepoolSelector": "cloud.google.com/gke-nodepool=test-pool-2",
                    "name": "test-pool-2",
                },
                {
                    "status": NodepoolState.UPDATING.name,
                    "raises": True,
                    "timeout": False,
                },
            ),
            (
                {
                    "min_node_count": 1,
                    "nodepoolSelector": "cloud.google.com/gke-nodepool=test-pool-2",
                    "name": "test-pool-2",
                },
                {"status": NodepoolState.ERROR.name, "raises": True, "timeout": True},
            ),
        ],
    )
    async def test_delete_nodepool_allocation(
        self,
        fixture_memo,
        fixture_node_index_1,
        test_input,
        test_output,
        fixture_provider,
        mocker,
    ):
        """Test reconciliation target min node count == cloud provider min node count
        upon npat deletion.

        Parameter tests:
          0. Reconciliation succeeds, no need to retry
          1. Reconciliation does not succeed and is below RETRY_LIMIT then raises kopf.TemporaryError
        """
        max_node_count = 2
        target_min_node_count = 0
        spec = {
            "nodepoolSelector": test_input["nodepoolSelector"],
            "plugins": {"always_on": {"priority": 1, "minimum": target_min_node_count}},
        }  # TODO: spec.plugins subject to change
        fixture_memo.provider = fixture_provider
        # Mock API calls to cloud provider
        mock_get_nodepool = mocker.patch(
            "k8s_autoscaler_plugins.providers.TestProvider.get_nodepool"
        )
        mock_get_nodepool.return_value = {
            "name": test_input["name"],
            "min_node_count": test_input["min_node_count"],
            "max_node_count": max_node_count,
        }
        if test_output["raises"]:
            with pytest.raises(kopf.TemporaryError):
                status = await delete_nodepool_allocation(
                    spec=spec,
                    memo=fixture_memo,
                    k8s_nodes=fixture_node_index_1,
                    logger=logger,
                )
        else:
            status = await delete_nodepool_allocation(
                spec=spec,
                memo=fixture_memo,
                k8s_nodes=fixture_node_index_1,
                logger=logger,
            )
            assert status.get("target_min_node_count", "") == [target_min_node_count]
            assert status.get("min_node_count", "") == [test_input["min_node_count"]]
            assert status.get("status") == test_output["status"]

    def test_k8s_nodes(self, fixture_node):
        """Test in-memory index returns ready k8s nodes."""
        data = k8s_nodes(
            body=fixture_node, labels=fixture_node["metadata"]["labels"], logger=logger
        )
        # TODO: generalize for other cloud providers
        assert data["cloud.google.com/gke-nodepool"] == "test-pool-1"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "test_input, test_output",
        [
            (
                {
                    "min_node_count": 1,
                    "max_node_count": 3,
                    "target_min_node_count": 1,
                    "nodepoolSelector": "cloud.google.com/gke-nodepool=test-pool-1",
                    "name": "test-pool-1",
                },
                {
                    "status": NodepoolState.READY.name,
                    "current_node_count": 1,
                    "raises": False,
                    "timeout_1": False,
                    "timeout_2": False,
                },
            ),
            (
                {
                    "min_node_count": 0,
                    "max_node_count": 3,
                    "target_min_node_count": 2,
                    "nodepoolSelector": "cloud.google.com/gke-nodepool=test-pool-1",
                    "name": "test-pool-1",
                },
                {
                    "status": NodepoolState.ERROR.name,
                    "current_node_count": 1,
                    "raises": False,
                    "timeout_1": True,
                    "timeout_2": False,
                },
            ),
            (
                {
                    "min_node_count": 0,
                    "max_node_count": 3,
                    "target_min_node_count": 2,
                    "nodepoolSelector": "cloud.google.com/gke-nodepool=test-pool-1",
                    "name": "test-pool-1",
                },
                {
                    "status": NodepoolState.ERROR.name,
                    "current_node_count": 1,
                    "raises": False,
                    "timeout_1": False,
                    "timeout_2": True,
                },
            ),
            (
                {
                    "min_node_count": 0,
                    "max_node_count": 3,
                    "target_min_node_count": 2,
                    "nodepoolSelector": "cloud.google.com/gke-nodepool=test-pool-1",
                    "name": "test-pool-1",
                },
                {
                    "status": NodepoolState.READY.name,
                    "current_node_count": 2,
                    "raises": True,
                    "timeout_1": False,
                    "timeout_2": False,
                },
            ),
        ],
    )
    async def test_reconciliation_loop(
        self,
        monkeypatch,
        test_input,
        test_output,
        fixture_node_index_1,
        fixture_node_index_2,
        fixture_memo,
        fixture_provider,
        mocker,
    ):
        """
        Test reconciliations:

        1. target minimum node count is equal to cloud provider
        config
        2. target minimum node count is less than or equal to
        current Kubernetes node count.

        Parametrizations:
        0. Both reconciliations 1. and 2. succeed on first try.
        1. Reconciliation 1. times out.
        2. Reconciliation 2. times out.
        3. Reconciliation 1. and 2. raises once, then succeeds.
        """
        monkeypatch.setenv("K8S_AUTOSCALER_PLUGINS_RETRY_LIMIT", "3")
        RETRY_LIMIT = int(os.environ.get("K8S_AUTOSCALER_PLUGINS_RETRY_LIMIT"))
        spec = {
            "nodepoolSelector": test_input["nodepoolSelector"],
            "plugins": {
                "always_on": {
                    "priority": 1,
                    "minimum": test_input["target_min_node_count"],
                }
            },
        }
        status = {}
        patch = kopf.Patch
        patch.status = status
        fixture_memo.provider = fixture_provider
        retry = 0
        if test_output["timeout_1"]:
            while retry < RETRY_LIMIT - 1:
                logger.info(f"{retry=}")
                with pytest.raises(kopf.TemporaryError):
                    await reconciliation_loop(
                        spec=spec,
                        status=status,
                        name=self.npat_name,
                        k8s_nodes=fixture_node_index_1,
                        memo=fixture_memo,
                        patch=patch,
                        logger=logger,
                        retry=retry,
                    )
                retry += 1
            logger.info(f"{retry=}: timeout loop")
            with pytest.raises(kopf.PermanentError):
                await reconciliation_loop(
                    spec=spec,
                    status=status,
                    name=self.npat_name,
                    k8s_nodes=fixture_node_index_1,
                    memo=fixture_memo,
                    patch=patch,
                    logger=logger,
                    retry=retry,
                )
            assert status["nodepool_allocation"]["status"] == test_output["status"]
        elif test_output["timeout_2"]:
            # Mock API calls to cloud provider in base.Nodepool.list_nodepool()
            mock_get_nodepool = mocker.patch(
                "k8s_autoscaler_plugins.providers.TestProvider.get_nodepool"
            )
            # Second loop onwards: side_effect mocks cloud provider min_node_count == target_min_node_count
            mock_get_nodepool.side_effect = [
                {
                    "name": test_input["name"],
                    "min_node_count": test_input["min_node_count"],
                    "max_node_count": test_input["max_node_count"],
                },
                {
                    "name": test_input["name"],
                    "min_node_count": test_input["target_min_node_count"],
                    "max_node_count": test_input["max_node_count"],
                },
                {
                    "name": test_input["name"],
                    "min_node_count": test_input["target_min_node_count"],
                    "max_node_count": test_input["max_node_count"],
                },
            ]
            while retry < RETRY_LIMIT - 1:
                logger.info(f"{retry=}")
                with pytest.raises(kopf.TemporaryError):
                    await reconciliation_loop(
                        spec=spec,
                        status=status,
                        name=self.npat_name,
                        k8s_nodes=fixture_node_index_1,
                        memo=fixture_memo,
                        patch=patch,
                        logger=logger,
                        retry=retry,
                    )
                retry += 1
            logger.info(f"{retry=}: timeout loop")
            with pytest.raises(kopf.PermanentError):
                await reconciliation_loop(
                    spec=spec,
                    status=status,
                    name=self.npat_name,
                    k8s_nodes=fixture_node_index_1,
                    memo=fixture_memo,
                    patch=patch,
                    logger=logger,
                    retry=retry,
                )
            assert status["nodepool_allocation"]["status"] == test_output["status"]
        elif test_output["raises"]:
            # Mock API calls to cloud provider in base.Nodepool.list_nodepool()
            mock_get_nodepool = mocker.patch(
                "k8s_autoscaler_plugins.providers.TestProvider.get_nodepool"
            )
            # Second loop onwards: side_effect mocks cloud provider min_node_count == target_min_node_count
            mock_get_nodepool.side_effect = [
                {
                    "name": test_input["name"],
                    "min_node_count": test_input["min_node_count"],
                    "max_node_count": test_input["max_node_count"],
                },
                {
                    "name": test_input["name"],
                    "min_node_count": test_input["target_min_node_count"],
                    "max_node_count": test_input["max_node_count"],
                },
                {
                    "name": test_input["name"],
                    "min_node_count": test_input["target_min_node_count"],
                    "max_node_count": test_input["max_node_count"],
                },
            ]
            # `test-pool-1` has 1 node online on first two loops
            node_index = fixture_node_index_1
            while retry < RETRY_LIMIT - 1:
                logger.info(f"{retry=} - raises loop")
                with pytest.raises(kopf.TemporaryError):
                    await reconciliation_loop(
                        spec=spec,
                        status=status,
                        name=self.npat_name,
                        k8s_nodes=node_index,
                        memo=fixture_memo,
                        patch=patch,
                        logger=logger,
                        retry=retry,
                    )
                retry += 1
                logger.debug(f"{status=}")
            assert status["nodepool_allocation"]["target_min_node_count"] == [
                test_input["target_min_node_count"]
            ]
            assert status["nodepool_allocation"]["min_node_count"] == [
                test_input["target_min_node_count"]
            ]
            assert (
                status["nodepool_allocation"]["target_min_node_count"]
                != status["nodepool_allocation"]["current_node_count"]
            )
            # `test-pool-1` has 2 nodes online
            node_index = fixture_node_index_2
            await reconciliation_loop(
                spec=spec,
                status=status,
                name=self.npat_name,
                k8s_nodes=node_index,
                memo=fixture_memo,
                patch=patch,
                logger=logger,
                retry=retry,
            )
            assert status["nodepool_allocation"]["status"] == test_output["status"]
            assert status["nodepool_allocation"]["current_node_count"] == [
                test_output["current_node_count"]
            ]
        else:
            # Mock API calls to cloud provider in base.Nodepool.list_nodepool()
            mock_get_nodepool = mocker.patch(
                "k8s_autoscaler_plugins.providers.TestProvider.get_nodepool"
            )
            # Second loop onwards: side_effect mocks cloud provider min_node_count == target_min_node_count
            mock_get_nodepool.side_effect = [
                {
                    "name": test_input["name"],
                    "min_node_count": test_input["target_min_node_count"],
                    "max_node_count": test_input["max_node_count"],
                },
            ]
            while retry < RETRY_LIMIT:
                logger.info(f"{retry=}")
                await reconciliation_loop(
                    spec=spec,
                    status=status,
                    name=self.npat_name,
                    k8s_nodes=fixture_node_index_1,
                    memo=fixture_memo,
                    patch=patch,
                    logger=logger,
                    retry=retry,
                )
                if (
                    status
                    and status.get("nodepool_allocation").get("status")
                    == NodepoolState.READY.name
                ):
                    break
                retry += 1
            assert status["nodepool_allocation"]["status"] == test_output["status"]
            assert status["nodepool_allocation"]["min_node_count"] == [
                test_input["target_min_node_count"]
            ]
            assert status["nodepool_allocation"]["target_min_node_count"] == [
                test_input["target_min_node_count"]
            ]
            assert status["nodepool_allocation"]["current_node_count"] == [
                test_output["current_node_count"]
            ]
