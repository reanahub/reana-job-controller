# This file is part of REANA.
# Copyright (C) 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""REANA-Job-Controller configuration tests."""

import pytest

from reana_job_controller.config import _get_positive_integer


@pytest.mark.parametrize("value, expected", [(None, 3), ("1", 1), ("300", 300)])
def test_get_positive_integer(monkeypatch, value, expected):
    """Read a positive integer or use the default value."""
    if value is None:
        monkeypatch.delenv("REANA_TEST_INTEGER", raising=False)
    else:
        monkeypatch.setenv("REANA_TEST_INTEGER", value)
    assert _get_positive_integer("REANA_TEST_INTEGER", "3") == expected


@pytest.mark.parametrize("value", ["0", "-1", "", "1.5", "three"])
def test_get_positive_integer_rejects_other_values(monkeypatch, value):
    """Name the wrong setting in the error message."""
    monkeypatch.setenv("REANA_TEST_INTEGER", value)
    with pytest.raises(ValueError, match="REANA_TEST_INTEGER must be a positive"):
        _get_positive_integer("REANA_TEST_INTEGER", "3")
