"""Minimal PyTincture service for check.sh."""

from pytincture import PytinctureConfig, create_app

app = create_app(PytinctureConfig.from_env(modules_path="/app/apps"))
