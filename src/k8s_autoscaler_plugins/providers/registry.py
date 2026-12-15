"""Find cloud providers that plugins register."""

from functools import cache
from typing import cast

import pluggy

from k8s_autoscaler_plugins.manager import get_plugin_manager
from k8s_autoscaler_plugins.providers.base import ProviderInfo


def collect_providers(pm: pluggy.PluginManager) -> dict[str, ProviderInfo]:
    """Return the providers registered with a plugin manager, keyed by upper case
    provider name.
    """
    providers: dict[str, ProviderInfo] = {}
    owners: dict[str, str] = {}
    for impl in pm.hook.register_providers.get_hookimpls():
        infos = cast(list[ProviderInfo], impl.function())
        for info in infos:
            name = info.name.upper()
            if name in providers:
                raise ValueError(
                    f"Provider name '{name}' is registered by both plugin "
                    f"'{owners[name]}' and plugin '{impl.plugin_name}'."
                )
            providers[name] = info
            owners[name] = impl.plugin_name
    return providers


@cache
def load_providers() -> dict[str, ProviderInfo]:
    """Return the providers registered by all installed plugins."""
    return collect_providers(get_plugin_manager())


def get_provider_info(name: str) -> ProviderInfo:
    """Return the registered provider with this name, ignoring case."""
    providers = load_providers()
    try:
        return providers[name.upper()]
    except KeyError:
        raise ValueError(
            f"K8S_AUTOSCALER_PLUGINS_CLOUD_PROVIDER='{name}' is not a registered "
            f"provider. Available providers: {', '.join(sorted(providers))}."
        ) from None


def nodepool_label(name: str) -> str:
    """Return the node label that identifies the nodepool of a node."""
    return get_provider_info(name).nodepool_label
