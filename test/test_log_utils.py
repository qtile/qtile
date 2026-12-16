import logging
import warnings

import pytest

from libqtile.log_utils import init_log


@pytest.fixture
def restore_logging():
    qtile_logger = logging.getLogger("libqtile")
    warnings_logger = logging.getLogger("py.warnings")
    saved = (list(qtile_logger.handlers), list(warnings_logger.handlers), qtile_logger.level)
    with warnings.catch_warnings():
        # captureWarnings(True) is a no-op if an earlier test already enabled
        # it, even though pytest has since replaced warnings.showwarning.
        logging.captureWarnings(False)
        yield
        logging.captureWarnings(False)
    qtile_logger.handlers[:] = saved[0]
    warnings_logger.handlers[:] = saved[1]
    qtile_logger.setLevel(saved[2])


def test_log_warnings(tmp_path, restore_logging):
    log_path = tmp_path / "qtile.log"

    init_log(log_path=log_path)
    # re-initialising must replace the old handler, not log warnings twice
    init_log(log_path=log_path)
    warnings.warn("routed to log", DeprecationWarning)

    for h in logging.getLogger("libqtile").handlers:
        h.flush()
    assert log_path.read_text().count("DeprecationWarning: routed to log") == 1
