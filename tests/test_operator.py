import kopf
import pytest

from k8s_autoscaler_plugins.base import NodepoolState
from k8s_autoscaler_plugins.const import RETRY_LIMIT
from k8s_autoscaler_plugins.operator import (
    delete_nodepool_allocation,
    k8s_nodes,
    nodepool_allocation,
    reconcile_kubernetes,
    reconcile_provider,
    startup_fn,
)

from .conftest import logger


class TestOperator:

    npat_name = "test-npat"

    def test_startup_unknown_provider(self, mocker):
        mocker.patch("k8s_autoscaler_plugins.operator.PROVIDER_NAME", "FOO")
        with pytest.raises(kopf.PermanentError, match="CLOUD_PROVIDER='FOO'"):
            startup_fn(memo=kopf.Memo(), logger=logger)

    def test_startup_invalid_provider_config(self, mocker, monkeypatch):
        mocker.patch("k8s_autoscaler_plugins.operator.PROVIDER_NAME", "AWS")
        monkeypatch.delenv("AWS_EKS_CLUSTER", raising=False)
        with pytest.raises(kopf.PermanentError, match="AWS_EKS_CLUSTER"):
            startup_fn(memo=kopf.Memo(), logger=logger)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "test_input, test_output",
        [
            ([0, "topology.kubernetes.io/zone=us-central1-b"], "test-pool-1"),
            ([1, "topology.kubernetes.io/zone=us-central1-c"], "test-pool-2"),
        ],
    )
    async def test_nodepool_allocation(
        self, fixture_node_index, test_input, test_output
    ):
        """Test parametrized input returns parametrized output."""
        spec = {
            "nodepoolSelector": test_input[1],
            "plugins": {"always_on": {"minimum": test_input[0]}},
        }  # TODO: spec.plugins subject to change
        status = await nodepool_allocation(
            spec=spec, k8s_nodes=fixture_node_index, logger=logger
        )
        assert status["name"][0] == test_output

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "test_input, test_output",
        [
            (
                {
                    "min_node_count": 0,
                    "nodepoolSelector": "topology.kubernetes.io/zone=us-central1-b",
                    "name": "test-pool-1",
                },
                {"status": NodepoolState.READY.name, "raises": False},
            ),
            (
                {
                    "min_node_count": 1,
                    "nodepoolSelector": "topology.kubernetes.io/zone=us-central1-c",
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
                    "nodepoolSelector": "topology.kubernetes.io/zone=us-central1-c",
                    "name": "test-pool-2",
                },
                {"status": NodepoolState.ERROR.name, "raises": True, "timeout": True},
            ),
        ],
    )
    async def test_delete_nodepool_allocation(
        self, fixture_node_index, test_input, test_output, mocker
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
                    spec=spec, k8s_nodes=fixture_node_index, logger=logger
                )
        else:
            status = await delete_nodepool_allocation(
                spec=spec, k8s_nodes=fixture_node_index, logger=logger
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
                    "max_node_count": 2,
                    "target_min_node_count": 1,
                    "nodepoolSelector": "topology.kubernetes.io/zone=us-central1-b",
                    "name": "test-pool-1",
                },
                {"status": NodepoolState.READY.name, "raises": False, "timeout": False},
            ),
            (
                {
                    "min_node_count": 0,
                    "max_node_count": 2,
                    "target_min_node_count": 1,
                    "nodepoolSelector": "topology.kubernetes.io/zone=us-central1-b",
                    "name": "test-pool-1",
                },
                {
                    "status": NodepoolState.UPDATING.name,
                    "raises": True,
                    "timeout": False,
                },
            ),
            (
                {
                    "min_node_count": 0,
                    "max_node_count": 2,
                    "target_min_node_count": 1,
                    "nodepoolSelector": "topology.kubernetes.io/zone=us-central1-b",
                    "name": "test-pool-1",
                },
                {"status": NodepoolState.ERROR.name, "raises": True, "timeout": True},
            ),
        ],
    )
    async def test_reconcile_provider(
        self, fixture_memo, fixture_node_index, test_input, test_output, mocker
    ):
        """Test reconciliation target minimum node count state == current cloud provider
        minimum node count state.

        Parameter tests:
          0. Reconciliation succeeds, no need to retry
          1. Reconciliation does not succeed and is below RETRY_LIMIT then raises kopf.TemporaryError
          3. Reconciliation does not succeed and is above RETRY_LIMIT then raises kopf.PermanentError
        """
        # global plugin_scheduler
        # plugin_scheduler = PluginScheduler(logger=logger)
        current_node_count = 0  # We're not parametrizing current node count here.
        # Set kopf handler inputs
        spec = {
            "nodepoolSelector": test_input["nodepoolSelector"],
            "plugins": {
                "always_on": {
                    "priority": 1,
                    "minimum": test_input["target_min_node_count"],
                }
            },
        }
        status = {
            "nodepool_allocation": {
                "name": [test_input["name"]],
                "status": NodepoolState.UPDATING.name,
                "min_node_count": [test_input["min_node_count"]],
                "max_node_count": [test_input["max_node_count"]],
                "current_node_count": [current_node_count],
                "target_min_node_count": [test_input["target_min_node_count"]],
            }
        }
        patch = kopf.Patch
        patch.status = status
        # Mock API calls to cloud provider in base.Nodepool.list_nodepool()
        mock_get_nodepool = mocker.patch(
            "k8s_autoscaler_plugins.providers.TestProvider.get_nodepool"
        )
        mock_get_nodepool.return_value = {
            "name": test_input["name"],
            "min_node_count": test_input["min_node_count"],
            "max_node_count": test_input["max_node_count"],
        }
        retry = 0
        while retry < RETRY_LIMIT:
            logger.info(f"{retry=}")
            if test_output["raises"]:
                with pytest.raises(kopf.TemporaryError):
                    await reconcile_provider(
                        spec=spec,
                        status=status,
                        name=self.npat_name,
                        k8s_nodes=fixture_node_index,
                        memo=fixture_memo,
                        patch=patch,
                        logger=logger,
                        retry=retry,
                    )
                    assert (
                        status["nodepool_allocation"]["status"] == test_output["status"]
                    )
            else:
                await reconcile_provider(
                    spec=spec,
                    status=status,
                    name=self.npat_name,
                    k8s_nodes=fixture_node_index,
                    memo=fixture_memo,
                    patch=patch,
                    logger=logger,
                    retry=retry,
                )
                assert status["nodepool_allocation"]["status"] == test_output["status"]
            retry += 1
        if test_output["timeout"]:
            with pytest.raises(kopf.PermanentError):
                logger.info(f"{retry=}")
                await reconcile_provider(
                    spec=spec,
                    status=status,
                    name=self.npat_name,
                    k8s_nodes=fixture_node_index,
                    memo=fixture_memo,
                    patch=patch,
                    logger=logger,
                    retry=retry,
                )
                assert status["nodepool_allocation"]["status"] == test_output["status"]
            # PermanentError if npat in ERROR status
            with pytest.raises(kopf.PermanentError):
                retry += 1
                logger.info(f"{retry=}")
                await reconcile_kubernetes(
                    spec=spec,
                    status=status,
                    name=self.npat_name,
                    k8s_nodes=fixture_node_index,
                    patch=patch,
                    logger=logger,
                    retry=retry,
                )
                assert status["nodepool_allocation"]["status"] == test_output["status"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "test_input, test_output",
        [
            (
                {
                    "current_node_count": 1,
                    "target_min_node_count": 1,
                    "nodepoolSelector": "topology.kubernetes.io/zone=us-central1-b",
                    "name": "test-pool-1",
                },
                {"status": NodepoolState.READY.name, "raises": False, "timeout": False},
            ),
            (
                {
                    "current_node_count": 0,
                    "target_min_node_count": 1,
                    "nodepoolSelector": "topology.kubernetes.io/zone=us-central1-c",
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
                    "current_node_count": 0,
                    "target_min_node_count": 1,
                    "nodepoolSelector": "topology.kubernetes.io/zone=us-central1-c",
                    "name": "test-pool-2",
                },
                {"status": NodepoolState.ERROR.name, "raises": True, "timeout": True},
            ),
        ],
    )
    async def test_reconcile_kubernetes(
        self, fixture_node_index, test_input, test_output, mocker
    ):
        """Test reconciliation target minimum node count state <= current Kubernetes
        node count state.

        Parameter tests:
          0. Reconciliation succeeds, no need to retry
          1. Reconciliation does not succeed and is below RETRY_LIMIT then raises kopf.TemporaryError
          2. Reconciliation does not succeed and is above RETRY_LIMIT then raises kopf.PermanentError
        """
        # Set cloud provider values (we're not testing for these values here).
        min_node_count = 1
        max_node_count = 2
        # Set kopf handler inputs
        spec = {
            "nodepoolSelector": test_input["nodepoolSelector"],
            "plugins": {
                "always_on": {
                    "priority": 1,
                    "minimum": test_input["target_min_node_count"],
                }
            },
        }
        status = {
            "nodepool_allocation": {
                "name": [test_input["name"]],
                "status": NodepoolState.UPDATING.name,
                "min_node_count": [min_node_count],
                "max_node_count": [max_node_count],
                "current_node_count": [test_input["current_node_count"]],
                "target_min_node_count": [test_input["target_min_node_count"]],
            }
        }
        patch = kopf.Patch
        patch.status = status
        # Mock API calls to cloud provider
        mock_get_nodepool = mocker.patch(
            "k8s_autoscaler_plugins.providers.TestProvider.get_nodepool"
        )
        mock_get_nodepool.return_value = {
            "name": test_input["name"],
            "min_node_count": min_node_count,
            "max_node_count": max_node_count,
        }
        mock_get_current_node_count = mocker.patch(
            "k8s_autoscaler_plugins.base.Nodepool.get_current_node_count"
        )
        mock_get_current_node_count.return_value = test_input["current_node_count"]
        retry = 0
        while retry < RETRY_LIMIT:
            logger.info(f"{retry=}")
            if test_output["raises"]:
                with pytest.raises(kopf.TemporaryError):
                    await reconcile_kubernetes(
                        spec=spec,
                        status=status,
                        name=self.npat_name,
                        k8s_nodes=fixture_node_index,
                        patch=patch,
                        logger=logger,
                        retry=retry,
                    )
                    assert (
                        status["nodepool_allocation"]["status"] == test_output["status"]
                    )
            else:
                await reconcile_kubernetes(
                    spec=spec,
                    status=status,
                    name=self.npat_name,
                    k8s_nodes=fixture_node_index,
                    patch=patch,
                    logger=logger,
                    retry=retry,
                )
                assert status["nodepool_allocation"]["name"] == [test_input["name"]]
                assert status["nodepool_allocation"]["status"] == test_output["status"]
            retry += 1
        if test_output["timeout"]:
            with pytest.raises(kopf.PermanentError):
                logger.info(f"{retry=}")
                await reconcile_kubernetes(
                    spec=spec,
                    status=status,
                    name=self.npat_name,
                    k8s_nodes=fixture_node_index,
                    patch=patch,
                    logger=logger,
                    retry=retry,
                )
                assert status["nodepool_allocation"]["status"] == test_output["status"]
            # PermanentError if npat in ERROR status
            with pytest.raises(kopf.PermanentError):
                retry += 1
                logger.info(f"{retry=}")
                await reconcile_kubernetes(
                    spec=spec,
                    status=status,
                    name=self.npat_name,
                    k8s_nodes=fixture_node_index,
                    patch=patch,
                    logger=logger,
                    retry=retry,
                )
                assert status["nodepool_allocation"]["status"] == test_output["status"]
