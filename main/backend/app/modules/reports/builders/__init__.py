"""Importing this package registers all 12 report builders in ``base.REGISTRY``."""
from app.modules.reports.builders import ai_assets, energy, grid, quality  # noqa: F401
