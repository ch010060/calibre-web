"""Local household actions requiring a recent password or passkey check."""

# Child rows go first. Older databases may contain only some of these tables.
SESSION_TABLES = ("access_device", "access_pin", "passkey_challenge", "device_login", "user_session")
CREDENTIAL_TABLES = SESSION_TABLES + ("passkey_pause", "passkey")


def needs_verification(request):
    if request.method != "POST":
        return False
    if request.endpoint in ("web.profile", "admin.edit_user"):
        return bool(request.form.get("password"))
    if request.endpoint == "admin.snapshots_api":
        payload = request.get_json(silent=True)
        return isinstance(payload, dict) and payload.get("action") == "restore"
    return request.endpoint == "admin.reset_user_password"
