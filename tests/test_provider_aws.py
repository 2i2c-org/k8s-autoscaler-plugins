import boto3
import kopf
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from k8s_autoscaler_plugins.base import Node, Nodepool
from k8s_autoscaler_plugins.providers import create_provider
from k8s_autoscaler_plugins.providers.aws.provider import AWSProvider

CLUSTER = "test-cluster"
REGION = "us-west-2"


@pytest.fixture
def aws_env(monkeypatch):
    monkeypatch.setenv("AWS_EKS_CLUSTER", CLUSTER)
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        eks = boto3.client("eks")
        eks.create_cluster(
            name=CLUSTER,
            roleArn="arn:aws:iam::123456789012:role/eks",
            resourcesVpcConfig={},
        )
        for name, desired in [("nb-a", 0), ("nb-b", 2)]:
            eks.create_nodegroup(
                clusterName=CLUSTER,
                nodegroupName=name,
                nodeRole="arn:aws:iam::123456789012:role/node",
                subnets=["subnet-1"],
                scalingConfig={"minSize": 0, "maxSize": 3, "desiredSize": desired},
            )
        yield eks


def make_nodepool(name: str, target: int) -> Nodepool:
    nodepool = Nodepool(name=name, zone="", region=REGION, label_selector="")
    nodepool.target_min_node_count = target
    return nodepool


def client_error(code: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": code, "Message": code}}, "UpdateNodegroupConfig"
    )


class TestAWSProvider:

    def test_missing_cluster_name(self, monkeypatch):
        monkeypatch.delenv("AWS_EKS_CLUSTER", raising=False)
        with pytest.raises(ValueError, match="AWS_EKS_CLUSTER"):
            AWSProvider()

    def test_missing_region(self, monkeypatch):
        monkeypatch.setenv("AWS_EKS_CLUSTER", CLUSTER)
        monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent")
        for var in ("AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE"):
            monkeypatch.delenv(var, raising=False)
        with pytest.raises(ValueError, match="No AWS region"):
            AWSProvider()

    def test_aws_region_overrides_default_region(self, monkeypatch):
        monkeypatch.setenv("AWS_EKS_CLUSTER", CLUSTER)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv("AWS_REGION", REGION)
        assert AWSProvider().region == REGION

    def test_node_label(self, mocker):
        mocker.patch("k8s_autoscaler_plugins.base.PROVIDER_NAME", "AWS")
        node = Node.from_dict(
            {
                "kubernetes.io/hostname": "ip-10-0-0-1",
                "topology.kubernetes.io/region": REGION,
                "topology.kubernetes.io/zone": "us-west-2a",
                "eks.amazonaws.com/nodegroup": "nb-a",
            },
            label_selector="eks.amazonaws.com/nodegroup=nb-a",
        )
        assert node is not None
        assert node.nodepool_name == "nb-a"

    @pytest.mark.asyncio
    async def test_get_nodepool(self, aws_env):
        async with create_provider("AWS") as provider:
            data = await provider.get_nodepool("nb-a")
        assert data == {"name": "nb-a", "min_node_count": 0, "max_node_count": 3}

    @pytest.mark.asyncio
    async def test_list_nodepool(self, aws_env):
        async with create_provider("AWS") as provider:
            all_pools = await provider.list_nodepool()
            selected = await provider.list_nodepool("eks.amazonaws.com/nodegroup=nb-b")
        assert sorted(p["name"] for p in all_pools) == ["nb-a", "nb-b"]
        assert selected == [
            {
                "name": "nb-b",
                "zone": None,
                "region": REGION,
                "label_selector": "eks.amazonaws.com/nodegroup=nb-b",
            }
        ]

    @pytest.mark.asyncio
    async def test_increase_min_raises_desired(self, aws_env):
        async with create_provider("AWS") as provider:
            await provider.set_min_node_count(make_nodepool("nb-a", 2))
        scaling = aws_env.describe_nodegroup(clusterName=CLUSTER, nodegroupName="nb-a")[
            "nodegroup"
        ]["scalingConfig"]
        assert scaling == {"minSize": 2, "maxSize": 3, "desiredSize": 2}

    @pytest.mark.asyncio
    async def test_decrease_min_keeps_desired(self, aws_env):
        aws_env.update_nodegroup_config(
            clusterName=CLUSTER,
            nodegroupName="nb-b",
            scalingConfig={"minSize": 2, "maxSize": 3, "desiredSize": 2},
        )
        async with create_provider("AWS") as provider:
            await provider.set_min_node_count(make_nodepool("nb-b", 0))
        scaling = aws_env.describe_nodegroup(clusterName=CLUSTER, nodegroupName="nb-b")[
            "nodegroup"
        ]["scalingConfig"]
        assert scaling == {"minSize": 0, "maxSize": 3, "desiredSize": 2}

    @pytest.mark.asyncio
    async def test_target_above_max(self, aws_env, mocker):
        async with create_provider("AWS") as provider:
            update = mocker.spy(provider.client, "update_nodegroup_config")
            await provider.set_min_node_count(make_nodepool("nb-a", 4))
        update.assert_not_called()

    @pytest.mark.asyncio
    async def test_update_in_progress(self, aws_env, mocker):
        async with create_provider("AWS") as provider:
            mocker.patch.object(
                provider.client,
                "update_nodegroup_config",
                side_effect=client_error("ResourceInUseException"),
            )
            with pytest.raises(kopf.TemporaryError):
                await provider.set_min_node_count(make_nodepool("nb-a", 1))

    @pytest.mark.asyncio
    async def test_other_client_error_is_raised(self, aws_env, mocker):
        async with create_provider("AWS") as provider:
            mocker.patch.object(
                provider.client,
                "update_nodegroup_config",
                side_effect=client_error("InvalidParameterException"),
            )
            with pytest.raises(ClientError):
                await provider.set_min_node_count(make_nodepool("nb-a", 1))

    @pytest.mark.asyncio
    async def test_wait_update_polls_until_successful(self, aws_env, mocker):
        async with create_provider("AWS") as provider:
            provider.interval = 0
            describe = mocker.patch.object(
                provider.client,
                "describe_update",
                side_effect=[
                    {"update": {"id": "u1", "status": "InProgress"}},
                    {"update": {"id": "u1", "status": "Successful"}},
                ],
            )
            await provider.wait_update("nb-a", {"id": "u1", "status": "InProgress"})
        assert describe.call_count == 2
        describe.assert_called_with(name=CLUSTER, nodegroupName="nb-a", updateId="u1")

    @pytest.mark.asyncio
    async def test_wait_update_failed(self, aws_env, mocker):
        async with create_provider("AWS") as provider:
            provider.interval = 0
            mocker.patch.object(
                provider.client,
                "describe_update",
                return_value={"update": {"id": "u1", "status": "Failed", "errors": []}},
            )
            with pytest.raises(kopf.TemporaryError, match="is Failed"):
                await provider.wait_update("nb-a", {"id": "u1", "status": "InProgress"})

    @pytest.mark.asyncio
    async def test_wait_update_timeout(self, aws_env, mocker):
        async with create_provider("AWS") as provider:
            provider.interval = 0
            provider.timeout = -1
            with pytest.raises(kopf.TemporaryError, match="did not complete"):
                await provider.wait_update("nb-a", {"id": "u1", "status": "InProgress"})
