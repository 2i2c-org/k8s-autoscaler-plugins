import kopf

from k8s_autoscaler_plugins.providers.base import CloudProvider, ProviderInfo
from k8s_autoscaler_plugins.providers.registry import get_provider_info
from k8s_autoscaler_plugins.providers.test_provider import TestProvider

__all__ = ["CloudProvider", "ProviderInfo", "TestProvider", "create_provider"]


def create_provider(name: str, logger: kopf.Logger | None = None) -> CloudProvider:
    return get_provider_info(name).factory(logger)
