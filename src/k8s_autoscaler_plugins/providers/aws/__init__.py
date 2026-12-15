import kopf

from k8s_autoscaler_plugins.hooks import hookimpl
from k8s_autoscaler_plugins.providers.base import CloudProvider, ProviderInfo


def create(logger: kopf.Logger | None = None) -> CloudProvider:
    from k8s_autoscaler_plugins.providers.aws.provider import AWSProvider

    return AWSProvider(logger=logger)


def validate() -> None:
    from k8s_autoscaler_plugins.providers.aws.provider import check_config

    check_config()


class AWSPlugin:

    @hookimpl
    def register_providers(self) -> list[ProviderInfo]:
        return [
            ProviderInfo(
                name="AWS",
                nodepool_label="eks.amazonaws.com/nodegroup",
                factory=create,
                validate=validate,
            )
        ]
