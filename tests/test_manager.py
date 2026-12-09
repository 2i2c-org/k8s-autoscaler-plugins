import logging
from importlib.metadata import EntryPoint

import pluggy
import pytest

from k8s_autoscaler_plugins.const import PROJECT_NAME
from k8s_autoscaler_plugins.hooks import hookimpl
from k8s_autoscaler_plugins.manager import build_plugin_manager
from k8s_autoscaler_plugins.scheduler import PluginScheduler


class TypoPlugin:

    @hookimpl
    def evaluate_nodepol(self):
        return 0


def entry_point(name: str, value: str) -> EntryPoint:
    return EntryPoint(name=name, value=value, group=PROJECT_NAME)


class TestBuildPluginManager:

    def test_duplicate_plugin_name(self):
        eps = [
            entry_point("dup", "tests.test_manager:TypoPlugin"),
            entry_point("dup", "tests.other:OtherPlugin"),
        ]
        with pytest.raises(ValueError, match="'dup' is registered by both"):
            build_plugin_manager(eps)

    def test_load_failure_names_plugin(self):
        eps = [entry_point("broken", "tests.does_not_exist:Plugin")]
        with pytest.raises(RuntimeError, match="Failed to load plugin 'broken'"):
            build_plugin_manager(eps)

    def test_unknown_hook_name(self):
        eps = [entry_point("typo", "tests.test_manager:TypoPlugin")]
        with pytest.raises(pluggy.PluginValidationError, match="evaluate_nodepol"):
            build_plugin_manager(eps)

    def test_provider_plugins_are_not_scaling_plugins(self):
        scheduler = PluginScheduler(logger=logging.getLogger(__name__))
        names = {scheduler.pm.get_name(plugin) for plugin in scheduler.plugins}
        assert names == {"always_on", "cron"}
