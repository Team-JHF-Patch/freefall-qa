"""Reusable Freefall + Frida background test and localization QA pipeline."""

from __future__ import annotations

from .profile import (
    CaptureConfig,
    CrawlerConfig,
    FreefallConfig,
    FridaConfig,
    LintConfig,
    TargetConfig,
    TargetProfile,
    TextConfig,
    default_generic_profile,
    load_profile,
    validate_profile,
)
from .scaffold import PRESET_SPECS, inspect_target, scaffold_target
from .upstream import (
    DEFAULT_FREEFALL_QA_REPO,
    UPSTREAM_FREEFALL_COMMIT,
    UPSTREAM_FREEFALL_REPO,
    UPSTREAM_FREEFALL_TAG,
    check_upstream_compat,
    run_doctor,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "DEFAULT_FREEFALL_QA_REPO",
    "PRESET_SPECS",
    "UPSTREAM_FREEFALL_COMMIT",
    "UPSTREAM_FREEFALL_REPO",
    "UPSTREAM_FREEFALL_TAG",
    "CaptureConfig",
    "CrawlerConfig",
    "FreefallConfig",
    "FridaConfig",
    "LintConfig",
    "TargetConfig",
    "TargetProfile",
    "TextConfig",
    "check_upstream_compat",
    "default_generic_profile",
    "inspect_target",
    "load_profile",
    "run_doctor",
    "scaffold_target",
    "validate_profile",
]
