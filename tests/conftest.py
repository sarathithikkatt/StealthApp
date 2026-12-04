"""Shared pytest fixtures for StealthApp tests."""

import os
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication


@pytest.fixture(scope="session")
def qapp():
    """Keep a single QApplication alive for the entire test session."""
    app = QApplication.instance() or QApplication([])
    yield app
