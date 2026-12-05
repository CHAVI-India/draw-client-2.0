"""
Settings override for the *live* integration suite's service subprocess.

The suite (dicom_server/tests/test_integration_live.py) boots the real
standalone DICOM service (`python -m dicom_server.dicom_service`) in a
subprocess. That process must use the same database the Django test runner
created (e.g. ``test_draw_client``) — not the production one — so it is
started with:

    DJANGO_SETTINGS_MODULE=dicom_server.integration_settings
    ITEST_DB_NAME=<test database name>

Without ``ITEST_DB_NAME`` the module is a hard error, so a misconfigured
run can never touch the production database.
"""

import os

from draw_client.settings import *  # noqa: F401,F403

_test_db = os.environ.get('ITEST_DB_NAME', '').strip()
if not _test_db:
    raise RuntimeError(
        'dicom_server.integration_settings refuses to run without the '
        'ITEST_DB_NAME environment variable (the live integration suite '
        'must never touch the production database).'
    )

DATABASES['default']['NAME'] = _test_db

# Redirect the file-based log handlers out of the repo's LOGS_DIR and into
# the suite's scratch directory (keeps the worktree clean on every run).
import copy  # noqa: E402

LOGGING = copy.deepcopy(LOGGING)  # noqa: F821
for _handler_cfg in LOGGING.get('handlers', {}).values():
    if 'FileHandler' in str(_handler_cfg.get('class', '')):
        _handler_cfg['filename'] = os.path.join(
            os.environ.get('ITEST_LOG_DIR', '/tmp'), 'dicom_service_itest.log'
        )
