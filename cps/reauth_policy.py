"""Local household actions requiring a recent password or passkey check."""

# Child rows go first. Older databases may contain only some of these tables.
SESSION_TABLES = ("access_pin_grant", "access_pin_delay", "access_device", "access_pin", "passkey_challenge",
                  "device_login", "user_session")
CREDENTIAL_TABLES = SESSION_TABLES + ("passkey_pause", "passkey")


_PROTECTED_WRITES = frozenset((
    # The admin edit form replaces the entire role mask, even with no roles checked.
    "admin.new_user", "admin.edit_user", "admin.edit_list_user", "admin.delete_user",
    "admin.reset_user_password", "admin.import_ldap_users",
    "admin.add_domain", "admin.edit_domain", "admin.delete_domain",
    "admin.add_user_0_restriction", "admin.add_restriction", "admin.edit_restriction",
    "admin.delete_user_0_restriction", "admin.delete_restriction",
    "admin.shutdown", "admin.get_updater_status", "admin.db_configuration", "admin.ajax_config",
    "admin.ajax_db_config", "admin.update_view_configuration", "admin.update_mailsettings",
    "admin.update_scheduledtasks", "kobo_auth.delete_auth_token",
    "edit-book.delete_book_from_details", "edit-book.delete_book_ajax", "edit-book.merge_list_book",
))

_PROTECTED_ACTIONS = {
    "admin.snapshots_api": ("restore",),
    "admin.database_maintenance": ("cleanup",),
    "admin.thumbnail_maintenance": ("cleanup", "migrate"),
    "admin.search_maintenance": ("sync", "repair", "rebuild"),
    "admin.orphan_review": ("quarantine",),
}


def needs_verification(request, user=None):
    endpoint = request.endpoint
    # These legacy GET handlers can also issue access to a different client.
    if endpoint in ("kobo_auth.generate_auth_token", "remotelogin.verify_token"):
        return request.method in ("GET", "HEAD")
    if request.method != "POST":
        return False
    if endpoint == "web.profile":
        return bool(request.form.get("password")) or any(
            field in request.form and request.form[field] != getattr(user, field, None)
            for field in ("email", "name")
        )
    if endpoint in _PROTECTED_ACTIONS:
        payload = request.get_json(silent=True)
        return isinstance(payload, dict) and payload.get("action") in _PROTECTED_ACTIONS[endpoint]
    return endpoint in _PROTECTED_WRITES
