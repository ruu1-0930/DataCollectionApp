"""Runtime availability of optional export modes."""

import os

from sqlalchemy import JSON, type_coerce

from access import AccessError


def complete_backup_enabled():
    return os.getenv('SARCOGAIT_COMPLETE_BACKUP_ENABLED', '').strip().lower() == 'true'


def require_export_mode(mode):
    if mode == 'backup' and not complete_backup_enabled():
        raise AccessError(403, 'complete_backup_disabled')


def restrict_to_enabled_modes(query, request_json):
    if complete_backup_enabled():
        return query
    mode = type_coerce(request_json, JSON)['mode'].as_string()
    return query.filter(mode == 'export')
