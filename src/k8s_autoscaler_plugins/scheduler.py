from datetime import datetime

import kopf

from k8s_autoscaler_plugins.base import Nodepool
from k8s_autoscaler_plugins.const import PROJECT_NAME
from k8s_autoscaler_plugins.manager import get_plugin_manager


class PluginScheduler:

    def __init__(self, logger: kopf.Logger):
        self.project_name = PROJECT_NAME
        self.last_run: datetime | None = None
        self.log = logger
        self.pm = get_plugin_manager()
        # Only plugins that implement evaluate_nodepool are scaling plugins
        self.plugins = {
            impl.plugin for impl in self.pm.hook.evaluate_nodepool.get_hookimpls()
        }
        if not self.plugins:
            raise kopf.PermanentError("No k8s autoscaler plugins registered.")
        else:
            self.log.info(
                f"Registered scaling plugins: {sorted(str(self.pm.get_name(p)) for p in self.plugins)}"
            )

    def get_hooks(self, plugins: set, spec: kopf.Spec) -> list:
        names = [self.pm.get_name(plugin) for plugin in plugins]
        specs = [
            {name: spec.get("plugins", {}).get(name, {})} for name in names
        ]  # NOTE: npat spec plugin name must match registered plugin name
        caller = (
            self.pm.hook.evaluate_nodepool
        )  # TODO: make hook function name flexible
        hooks = caller.get_hookimpls()
        # Remove hooks for plugins with an empty spec # TODO: write test for this
        for s in specs:
            for k, v in s.items():
                if not v:
                    for hook in hooks:
                        if k == hook.plugin_name:
                            hooks.remove(hook)
        return hooks

    def schedule_target_min_node_count(
        self, nodepool: Nodepool, spec: kopf.Spec, logger: kopf.Logger
    ) -> Nodepool:
        """Call plugin hooks and schedule target minimum node count to the maximum value
        over all plugins.
        """
        hooks = self.get_hooks(self.plugins, spec)
        results = []
        for hook in hooks:
            result = hook.function(nodepool=nodepool, spec=spec, logger=logger)
            if result >= 0:
                logger.info(
                    f"[plugin] [{hook.plugin_name}] target_min_node_count={result}"
                )
                results.append(result)
            else:
                logger.warning(
                    f"[plugin] [{hook.plugin_name}] No target minimum node count scheduled"
                )
        return max(results)
