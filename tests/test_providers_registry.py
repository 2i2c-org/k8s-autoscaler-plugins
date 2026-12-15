import os
import subprocess
import sys
from importlib.metadata import EntryPoint

import pytest

from k8s_autoscaler_plugins import providers as providers_module
from k8s_autoscaler_plugins.const import PROJECT_NAME
from k8s_autoscaler_plugins.hooks import hookimpl
from k8s_autoscaler_plugins.manager import build_plugin_manager
from k8s_autoscaler_plugins.providers import ProviderInfo, create_provider
from k8s_autoscaler_plugins.providers.registry import (
    collect_providers,
    get_provider_info,
    nodepool_label,
)


class OtherGCPPlugin:

    @hookimpl
    def register_providers(self) -> list[ProviderInfo]:
        return [ProviderInfo(name="gcp", nodepool_label="x", factory=lambda _: None)]


class TestProviderRegistry:

    def test_provider_name_ignores_case(self):
        assert get_provider_info("test") is get_provider_info("TEST")
        assert isinstance(create_provider("test"), providers_module.TestProvider)
        assert nodepool_label("test") == "cloud.google.com/gke-nodepool"

    def test_unknown_provider_lists_available(self):
        with pytest.raises(
            ValueError,
            match="K8S_AUTOSCALER_PLUGINS_CLOUD_PROVIDER='FOO'.*GCP, TEST",
        ):
            get_provider_info("FOO")

    def test_duplicate_provider_name(self):
        eps = [
            EntryPoint(
                name="gcp",
                value="k8s_autoscaler_plugins.providers.gcp:GCPPlugin",
                group=PROJECT_NAME,
            ),
            EntryPoint(
                name="other",
                value="tests.test_providers_registry:OtherGCPPlugin",
                group=PROJECT_NAME,
            ),
        ]
        pm = build_plugin_manager(eps)
        with pytest.raises(ValueError, match="'GCP' is registered by both plugin"):
            collect_providers(pm)

    def test_providers_load_outside_repository(self, tmp_path):
        """Test that provider entry points load when the repository root is not on
        ``sys.path``.
        """
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        code = (
            "from k8s_autoscaler_plugins.providers.registry import load_providers\n"
            'print(",".join(sorted(load_providers())))\n'
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "AWS,GCP,TEST"
