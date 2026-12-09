"""Load autoscaler plugins from their entry points."""

from collections.abc import Iterable
from functools import cache
from importlib.metadata import EntryPoint, entry_points

import pluggy

from k8s_autoscaler_plugins.const import PROJECT_NAME
from k8s_autoscaler_plugins.hooks import PluginHookSpec


def _source(ep: EntryPoint) -> str:
    return ep.dist.name if ep.dist else ep.value


def build_plugin_manager(eps: Iterable[EntryPoint]) -> pluggy.PluginManager:
    """Load, instantiate and register a plugin for each entry point."""
    pm = pluggy.PluginManager(PROJECT_NAME)
    pm.add_hookspecs(PluginHookSpec)
    sources: dict[str, str] = {}
    for ep in eps:
        if ep.name in sources:
            raise ValueError(
                f"Plugin name '{ep.name}' is registered by both "
                f"'{sources[ep.name]}' and '{_source(ep)}'."
            )
        sources[ep.name] = _source(ep)
        try:
            plugin = ep.load()()
        except Exception as e:
            raise RuntimeError(
                f"Failed to load plugin '{ep.name}' from '{_source(ep)}': {e}"
            ) from e
        pm.register(plugin, name=ep.name)
    pm.check_pending()
    return pm


@cache
def get_plugin_manager() -> pluggy.PluginManager:
    """Return the plugin manager for all installed plugins."""
    return build_plugin_manager(entry_points(group=PROJECT_NAME))
