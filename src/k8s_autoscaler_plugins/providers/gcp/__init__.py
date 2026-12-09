import kopf

from k8s_autoscaler_plugins.hooks import hookimpl
from k8s_autoscaler_plugins.providers.base import CloudProvider, ProviderInfo


def create(logger: kopf.Logger | None = None) -> CloudProvider:
    from k8s_autoscaler_plugins.providers.gcp.provider import GCPProvider

    return GCPProvider(logger=logger)


class GCPPlugin:

    @hookimpl
    def register_providers(self) -> list[ProviderInfo]:
        return [
            ProviderInfo(
                name="GCP",
                nodepool_label="cloud.google.com/gke-nodepool",
                factory=create,
            )
        ]
