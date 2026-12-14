"""Tests of the case-generator service.

Every generator test lives in this folder so that `scripts/check_generator.sh`
and `scripts/check_report.sh` can run independent suites. A test here must not
import `app.report`; the boundary check enforces it.
"""
