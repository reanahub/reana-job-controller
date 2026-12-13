# -*- coding: utf-8 -*-
#
# This file is part of REANA.
# Copyright (C) 2018, 2019, 2021, 2026 CERN.
#
# REANA is free software; you can redistribute it and/or modify it
# under the terms of the MIT License; see LICENSE file for more details.

"""REANA-Job-Controller errors."""


class ComputingBackendSubmissionError(Exception):
    """Operation to compute backend could not be performed."""


class ComputingBackendSubmissionValueError(ValueError):
    """A job value cannot be submitted to the compute backend as given."""
